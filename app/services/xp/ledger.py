"""Escrita serializada. Chamadas externas ficam fora da transação."""
import json
import logging
from decimal import Decimal
from contextlib import contextmanager
from datetime import datetime, timezone
from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from ... import extensions
from ...models import XPAccount, XPEvent, UserProfile, ExclusaoDePerfil, agora_utc
from ..data_manager import tipo_de_servidor_configurado
from . import UNIT, seasons, closing
from ...models import XPSeason
from .diagnostics import Attempt, CACHE
from .history import history, digest
from .mission_rules import Policies
from .rules import Rules

log = logging.getLogger(__name__)


@contextmanager
def transaction():
    with Session(extensions.db.engine, expire_on_commit=False) as session, session.begin():
        # SQLite não implementa SELECT FOR UPDATE. Reserve a escrita ANTES
        # de ler o saldo, inclusive em outro processo do Gunicorn.
        if session.bind.dialect.name == 'sqlite':
            session.connection().exec_driver_sql('BEGIN IMMEDIATE')
        else:
            session.execute(select(UserProfile.media_user_id).order_by(
                UserProfile.media_user_id).limit(1).with_for_update())
        yield session


def account(session, profile, now):
    uid = profile.media_user_id
    state = session.get(XPAccount, uid)
    if state is None:
        state = XPAccount(media_user_id=uid, remainder=0, lifetime_remainder=0,
                          cutoff=profile.xp_last_sync_at)
        session.add(state)
        if profile.xp or profile.lifetime_xp:
            state.cutoff = state.cutoff or now.replace(tzinfo=timezone.utc).timestamp()
            session.add(XPEvent(media_user_id=uid, source='migration', event_id='opening',
                                event_type='opening', total_units=profile.lifetime_xp * UNIT,
                                season_id=session.scalar(select(XPSeason.id).where(XPSeason.active == 1)),
                                season_units=profile.xp * UNIT, occurred_at=now, rule_version='legacy'))
        session.flush()
    return state


def credit(profile, state, total, seasonal):
    lifetime = profile.lifetime_xp * UNIT + state.lifetime_remainder + total
    current = profile.xp * UNIT + state.remainder + seasonal
    if min(current, lifetime) < 0 or max(current, lifetime) >= 2**63:
        raise ValueError('Saldo fora do intervalo')
    profile.lifetime_xp, state.lifetime_remainder = divmod(lifetime, UNIT)
    profile.xp, state.remainder = divmod(current, UNIT)


def invalidate():
    extensions.db.session.expire_all()
    try:
        extensions.cache.delete(CACHE)
        if extensions.stats_manager:
            cache = extensions.cache
            cache.delete_memoized(extensions.stats_manager.get_user_watch_details)
            cache.delete_memoized(extensions.stats_manager.get_watch_stats)
    except Exception:
        log.warning('Não foi possível invalidar o cache de XP.')


def without_legacy_duplicates(session, uid, batch, report):
    # As chaves antigas eram hashes que incluíam o nome editável do aparelho.
    # Na ausência de historyKey, reconheça coincidências antigas sem reescrever
    # o extrato. O índice por usuário e data restringe a consulta a este lote.
    times = {at for at, key, _ in batch if key.startswith('plex-')}
    if not times:
        return batch
    e = XPEvent
    old = set(session.execute(select(e.occurred_at, e.rating_key, e.media_type).where(
        e.media_user_id == uid, e.source == 'plex', e.occurred_at.in_(times),
        ~e.event_id.startswith('plex-'))))
    kept = [row for row in batch if not (row[1].startswith('plex-') and
            (row[0], row[2]['rating_key'], row[2]['media_type']) in old)]
    report.counts['duplicates'] += len(batch) - len(kept)
    return kept


def apply(session, profile, state, source, cursor, config, now, manifests, report):
    uid = profile.media_user_id
    active, _closed = seasons.reconcile(session, config, max(agora_utc(), now, state.synced_at or now))
    custom = config.get('XP_RESET_ENABLED') and config.get('XP_SEASON_MODE') in ('manual', 'custom')
    past = session.scalars(select(XPSeason).where(XPSeason.status.in_(['closing', 'closed']))).all()
    last = profile.xp_last_sync_at or 0
    if state.source and state.source != source:
        previous = state.synced_at.replace(tzinfo=timezone.utc).timestamp() if state.synced_at else 0
        state.cutoff = max(last, previous, state.cutoff or 0)
    state.source = source
    version = digest({k: v for k, v in config.items() if k.startswith('XP_')})
    from .collections import Collections
    rules = Rules(session, profile, config)
    before = (profile.lifetime_xp, profile.xp)
    policies = Policies(config)
    touched = None
    while batch := cursor.fetchmany(400):
        known = set(session.scalars(select(XPEvent.event_id).where(
            XPEvent.media_user_id == uid, XPEvent.event_id.in_([r[1] for r in batch]))))
        report.counts['duplicates'] += len(known)
        events = []
        batch = [(datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None), key, json.loads(raw))
                 for ts, key, raw in batch if key not in known and ts > (state.cutoff or 0)]
        if source == "plex" and batch:
            batch = without_legacy_duplicates(session, uid, batch, report)
        if not batch:
            continue
        rules.prepare(batch)
        rules.collections = Collections(session, uid, manifests)
        for at, key, item in batch:
            ts = float(item['date'])
            if ts > now.replace(tzinfo=timezone.utc).timestamp():
                raise ValueError('Data futura')
            last = max(last, ts)
            seconds, completed, base, bonus, reason, details = rules.evaluate(item, at)
            report.counts['new'] += 1
            report.counts['ignored'] += int(bool(reason))
            if reason == 'removed' or not (item.get('title') and item.get('media_type')):
                report.counts['missing'] += 1
                report.warning = 'metadata'
                details['missing'] = True
            if reason == 'library_unknown':
                report.warning = 'library'
            policy = policies.at(ts)
            if policy and not reason and not item.get('estimated'):
                details['missions'] = True
                # Mudanças futuras do percentual não reclassificam a missão.
                eligible = max(1, details['original_seconds'], details['eligible_seconds'])
                details['mission_completed'] = (Decimal(str(item.get('percent_complete') or 0)) * seconds
                                                >= policy['XP_COMPLETION_THRESHOLD_PERCENT'] * eligible)
                touched = min(touched or at, at)
            total = base + bonus
            season = seasons.season_at(at, active, past)
            current = season is active and (active is not None or not custom)
            credit(profile, state, total, total if current else 0)
            if not reason:
                store_earn(session, uid, config, 'play', key, total, at, active)
            events.append(dict(media_user_id=uid, event_id=key, source=source,
                               event_type='ignored' if reason else 'play', reason=reason, details=details,
                               occurred_at=at, created_at=now,
                               rating_key=str(item.get('rating_key') or '')[:128],
                               title=str(item.get('title') or '')[:240],
                               media_type=str(item.get('media_type') or '')[:24],
                               estimated=bool(item.get('estimated')), completed=completed,
                               watch_seconds=seconds, base_units=base, bonus_units=bonus,
                               total_units=total, season_units=total if current or (season and season.status == "closing") else 0,
                               season_id=season.id if season else None, rule_version=version))
        if events:
            session.execute(insert(XPEvent.__table__), events)
    if config.get('XP_MISSIONS') or config.get('XP_MISSION_HISTORY'):
        from .missions import award
        award(session, profile, state, config, now, active, touched, policies, past)
    if state.synced_at or profile.xp_last_sync_at:
        from .notices import levels
        levels(session, config, profile, before, active)
    state.synced_at, state.failure = max(state.synced_at or now, now), None
    profile.xp_last_sync_at = max(last, now.replace(tzinfo=timezone.utc).timestamp())


def sync(api, manager, uid, username, config):
    uid = str(uid)
    now = agora_utc()
    report = Attempt(uid, now, config)
    try:
        with transaction() as s:
            report.begin(s)
        return _sync(api, uid, username, config, now, report)
    except Exception as exc:
        try:
            with transaction() as s:
                report.finish(s, exc)
        except Exception:
            log.warning('Não foi possível registrar a falha de XP.')
        raise
    finally:
        extensions.db.session.expire_all()
        try:
            extensions.cache.delete(CACHE)
        except Exception:
            log.warning('Falha ao invalidar o monitor de XP.')


def _sync(api, uid, username, config, now, report):
    with Session(extensions.db.engine) as read:
        profile = read.get(UserProfile, uid)
        if profile and profile.media_server_type and config.get('MEDIA_SERVER_TYPE') and (
                profile.media_server_type.lower() != config['MEDIA_SERVER_TYPE'].lower()):
            with transaction() as s:
                report.finish(s, ValueError('Usuário de outro servidor'))
            return None
        if not profile and (not username or read.get(ExclusaoDePerfil, uid)):
            return None
        last = profile.xp_last_sync_at if profile else None
        if profile and not last and (profile.xp or profile.lifetime_xp):
            # Um saldo sem marcador pode ser anterior à migração ou
            # um ajuste feito antes de a pessoa assistir pela primeira vez.
            existing = read.get(XPAccount, uid)
            last = existing.cutoff if existing else now.replace(tzinfo=timezone.utc).timestamp()
        checks = closing.due(read, uid, now)
        existed = bool(profile)
    since = max(0, (last or 0) - config.get('XP_LOOKBACK_HOURS', 48) * 3600)
    if checks:
        since = min(since, min(start.replace(tzinfo=timezone.utc).timestamp() for _, start, _ in checks))
    with history(api, uid, since, config, report) as (source, cursor, manifests, activity), transaction() as session:
        profile = session.get(UserProfile, uid)
        if not profile:
            if existed or session.get(ExclusaoDePerfil, uid):
                return None
            profile = UserProfile(media_user_id=uid, username=username,
                                  media_server_type=tipo_de_servidor_configurado())
            session.add(profile)
            session.flush()
        state = account(session, profile, now)
        if state.synced_at and state.synced_at > now and state.source != source:
            report.finish(session)
            return profile.xp
        previous = profile.xp, profile.lifetime_xp
        before = profile.lifetime_xp * UNIT + state.lifetime_remainder
        checkpoint = profile.xp_last_sync_at
        apply(session, profile, state, source, cursor, config, now, manifests, report)
        report.counts['units'] = profile.lifetime_xp * UNIT + state.lifetime_remainder - before
        report.finish(session)
        closing.confirm(session, uid, checks, activity.earliest, unknown_start=bool(activity.unknown_start))
        if state.synced_at == now:
            if activity.incomplete:
                profile.xp_last_sync_at = checkpoint
            if activity.earliest and profile.xp_last_sync_at:
                profile.xp_last_sync_at = min(profile.xp_last_sync_at, activity.earliest)
    if not existed or previous != (profile.xp, profile.lifetime_xp):
        invalidate()
    else:
        extensions.db.session.expire_all()
    return profile.xp


def achievement_rewards_allowed(profile, config):
    from .rules import choices
    uid = profile.media_user_id
    if (not config.get('XP_ENABLED', True) or not config.get('ACHIEVEMENT_REWARDS_ENABLED', True)
            or {uid, profile.username} & choices(config, 'XP_SKIP_USERS')):
        return False
    return not (config.get('XP_PROTECT') and (
        (config.get('XP_SKIP_ADMIN') and uid == str(config.get('ADMIN_USER_ID')))
        or (config.get('XP_SKIP_TESTS') and profile.trial_end_date and not profile.expiration_date)))


def achievement_budget(session, profile, config, now, units, limits=None):
    from .rules import cap
    if not config.get('XP_PROTECT'):
        return units
    rules = Rules(session, profile, config)
    rules.start_day(now)
    daily = cap(units, config.get('XP_DAILY', 600), rules.used)
    bonus = cap(units, config.get('XP_DAILY_BONUS'), rules.bonus)
    if limits is not None:
        limits.extend(name for name, value in [('daily', daily), ('bonus', bonus)]
                      if value == min(daily, bonus) and value < units)
    return min(daily, bonus)


def reward_achievements(session, profile, grants, config, now):
    """Credita só inserções novas, na mesma transação das medalhas e do marcador."""
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert
    from . import notices

    uid = profile.media_user_id
    if not grants or not achievement_rewards_allowed(profile, config):
        return
    state = account(session, profile, now)
    active = None
    store_season = None
    seasonal = config.get('ACHIEVEMENT_XP_SEASONAL') is True
    if config.get('XP_RESET_ENABLED') and (seasonal or (
            config.get('XP_STORE_ENABLED') and not config.get('XP_STORE_CARRY', True))):
        store_season, _ = seasons.reconcile(session, config, now)
        active = store_season if seasonal else None
        if active and (active.status != 'active' or active.start_date > now or
                       (active.end_date and now >= active.end_date)):
            active = None
    before = profile.lifetime_xp, profile.xp
    limits = []
    available = achievement_budget(session, profile, config, now, sum(g['reward'] for g in grants)*UNIT, limits)
    for grant in grants:
        rule = grant['criteria']
        requested = grant['reward'] * UNIT
        units = min(available, requested)
        # Um período antigo recuperado não transfere pontos para uma nova temporada.
        competitive = active and rule.get('season_id', active.id) == active.id and (
            not rule.get('end') or datetime.fromisoformat(rule['end'].removesuffix('Z')) > active.start_date)
        event_id = 'achievement-' + digest([uid, grant['id'], grant['scope']])
        data = dict(media_user_id=uid, event_id=event_id, event_type='achievement', source='xp',
                    title=grant['title'], occurred_at=now, created_at=now,
                    rule_version=rule['version'], bonus_units=units, total_units=units,
                    season_id=active.id if competitive else None, season_units=units if competitive else 0,
                    details=dict(achievement=grant['id'], scope=grant['scope'], goal=rule['goal'],
                                 limit=units < requested, limited_units=requested-units,
                                 limits=limits if units < requested else [],
                                 components=dict(achievement_bonus=units)))
        result = session.execute(sqlite_insert(XPEvent.__table__).values(**data).on_conflict_do_nothing(
            index_elements=['media_user_id', 'event_id']))
        grant['event_id'] = event_id
        if not result.rowcount:
            continue
        credit(profile, state, units, units if competitive else 0)
        store_earn(session, uid, config, 'achievement', event_id, units, now, store_season)
        available -= units
        grant['paid'] = units
        grant['limited'] = requested-units
        grant['limits'] = limits
    notices.levels(session, config, profile, before, active)


# O saldo da loja é a soma dos lançamentos, nunca uma coluna de progressão.
# Uma unidade pode ainda ter centésimos após a conversão por porcentagem.
def store_balance(session, uid):
    from sqlalchemy import func
    from ...models import StoreEntry as Entry
    units, fraction = session.execute(select(func.sum(Entry.units), func.sum(Entry.hundredths))
                                      .where(Entry.user_id == uid)).one()
    return (int(units or 0) * 100 + int(fraction or 0)) // 100


def store_post(session, uid, event, source, units, *, hundredths=0, rate=None, reason=None):
    """Dentro de transaction(). A restrição única também protege reprocessamentos."""
    from ...models import StoreEntry
    if units < 0 and store_balance(session, uid) + units < 0:
        raise ValueError('Saldo insuficiente.')
    if not -(2**63) < units < 2**63:
        raise ValueError('Valor fora do intervalo.')
    session.add(StoreEntry(user_id=uid, event_id=event, source=source, units=units,
                           hundredths=hundredths, rate=rate, reason=reason))


def store_earn(session, uid, config, kind, key, total, at, active):
    if not config.get('XP_STORE_ENABLED') or not config.get('XP_ENABLED', True) or total <= 0:
        return
    switch = {'mission': 'MISSIONS', 'streak': 'MISSIONS', 'achievement': 'ACHIEVEMENTS',
              'adjustment': 'ADJUSTMENTS'}.get(kind)
    if switch and not config.get('XP_STORE_' + switch, False):
        return
    since = config.get('XP_STORE_SINCE')
    if since and at < datetime.fromisoformat(since):
        return
    if not config.get('XP_STORE_CARRY', True) and config.get('XP_RESET_ENABLED') and (
            not active or at < active.start_date):
        return
    rate = config.get('XP_STORE_RATE', 100)
    if rate:
        units, rest = divmod(total * rate, 100)
        store_post(session, uid, 'xp:' + key, kind, units, hundredths=rest, rate=rate)


def close_store_season(session, season_id):
    from ...models import StoreEntry as Entry
    from sqlalchemy import func
    totals = select(Entry.user_id, func.sum(Entry.units), func.sum(Entry.hundredths)).where(
        Entry.user_id.is_not(None)).group_by(Entry.user_id)
    for uid, units, rest in session.execute(totals).all():
        if units or rest:
            session.add(Entry(user_id=uid, event_id=f'season:{season_id}', source='season_reset',
                              units=-units, hundredths=-rest))
