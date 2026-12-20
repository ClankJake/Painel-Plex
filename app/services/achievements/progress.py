"""Projeção de leitura e registro cumulativo das medalhas."""
from flask_babel import gettext
from sqlalchemy import select, bindparam, func
from sqlalchemy.dialects.sqlite import insert

from ...extensions import db
from ...models import AchievementBlock, AchievementState, UnlockedAchievement, UserProfile
from .definitions import TIERS, definitions, description, number, tier_name, server_key


def iso(at):
    return at.isoformat() + 'Z' if at else None


def snapshot(key, definition, bounds, config, zone):
    start, end = bounds
    data = dict(period=definition['period'], start=iso(start), end=iso(end),
                days=definition['days'], timezone=str(zone))
    if key == 'permanent':
        return data
    if key in ('night_owl', 'weekend_warrior'):
        data['session_minutes'] = number(config, 'SESSION_MINUTES', 15, high=1440)
    else:
        data['strict_completion'] = config.get('ACHIEVEMENT_STRICT_COMPLETION') is True
        data['unknown_seconds'] = number(config, 'UNKNOWN_SECONDS', 900, low=60, high=86400)
        data['completion_percent'] = number(config, 'COMPLETION_PERCENT', 85, high=100)
    if key == 'night_owl':
        data.update(owl_start=number(config, 'OWL_START', 2, low=0, high=23),
                    owl_end=number(config, 'OWL_END', 5, low=0, high=24))
    if key == 'pioneer':
        data['hours'] = number(config, 'PIONEER_WINDOW_HOURS', 48)
    return data


def _scoped(rule, definition):
    if not definition['recurring']:
        return 'once'
    return rule['period'] + ':' + str(rule.get('season_id') or rule['start'])


def _overlaps(medal, rule):
    previous = medal.criteria or {}
    if previous.get('season_id') and rule.get('season_id'):
        return previous['season_id'] == rule['season_id']
    start = previous.get('start') or iso(medal.unlocked_at)
    end = previous.get('end')
    if not start:
        return True
    if rule['end'] and start >= rule['end']:
        return False
    # Datas em UTC. O fim da janela é exclusivo. Para medalhas antigas
    # sem período conhecido usamos apenas o instante de desbloqueio.
    return end > rule['start'] if end else (iso(medal.unlocked_at) or start) >= rule['start']


def _candidate(rule, definition, tier, goal):
    if rule['value'] < goal:
        return None
    hours = definition.get('hours', {}).get(tier)
    if hours and rule['weekend_seconds'] < hours * 3600:
        return None
    data = {k: v for k, v in rule.items() if k not in ('goals', 'active_days')}
    if hours:
        data['minimum_hours'] = hours
    return dict(data, goal=goal, version='2', tier=tier)


def award(session, profile, catalog, evaluations, now, config, source, *, preview=False, report=None):
    """Só a inserção vencedora pode gerar um crédito ou aviso."""
    from ..xp import ledger
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    from .notifications import notify

    uid = profile.media_user_id
    table = UnlockedAchievement.__table__
    known = {}
    for medal in session.scalars(select(UnlockedAchievement).where(
            UnlockedAchievement.media_user_id == uid).order_by(UnlockedAchievement.id)):
        known.setdefault(medal.achievement_id, {})[medal.scope] = medal

    blocked = set(session.scalars(select(AchievementBlock.achievement_id).where(
        AchievementBlock.media_user_id == uid)))

    if report is not None:
        report['existing'] += sum(1 for key, scopes in known.items()
                                  if key.rpartition('_')[0] in catalog
                                  for medal in scopes.values() if not medal.revoked_at)

    def save(identifier, scope, at, origin, criteria):
        if identifier in blocked:
            return
        if report is not None:
            report['added'] += 1
            if origin == 'reconciliation':
                report['issues'] += 1
        if preview:
            return -1
        statement = insert(table).values(media_user_id=uid, username=profile.username,
            achievement_id=identifier, scope=scope, origin=origin, unlocked_at=at,
            criteria=criteria).on_conflict_do_nothing(index_elements=['media_user_id', 'achievement_id', 'scope'])
        result = session.execute(statement)
        if result.rowcount:
            session.info['achievement_changed'] = True
            if 'achievement_metrics' in session.info:
                session.info['achievement_metrics']['medals'] += 1
            return result.lastrowid

    def collect(key, definition, windows):
        # Reconciliação inclusive para importações realizadas após a migração.
        tiers = list(definition['levels'])
        for i, tier in enumerate(tiers[1:], 1):
            for scope, old in known.get(f'{key}_{tier}', {}).items():
                if old.revoked_at or scope.startswith('legacy:'):
                    continue
                for lower in tiers[:i]:
                    identifier = f'{key}_{lower}'
                    if scope not in known.get(identifier, {}):
                        if save(identifier, scope, old.unlocked_at, 'reconciliation', None):
                            known.setdefault(identifier, {})[scope] = old
        seen = set()
        for data in windows:
            rule = data.get(key)
            if not rule:
                continue
            scope = _scoped(rule, definition)
            for tier, goal in definition['levels'].items():
                identifier = f'{key}_{tier}'
                criteria = _candidate(rule, definition, tier, goal)
                if not criteria:
                    continue
                previous = known.get(identifier, {})
                if report is not None:
                    report['eligible'] += 1
                    if identifier in blocked:
                        report['issues'] += 1
                if (identifier, scope) in seen or scope in previous or (scope == 'once' and previous):
                    continue
                # Ligar a recorrência ou trocar o calendário no meio de uma
                # janela já paga não dá direito a uma segunda recompensa.
                if any(_overlaps(m, rule) for m in previous.values()):
                    continue
                seen.add((identifier, scope))
                criteria['category'] = key
                if key != 'permanent' and not ledger.achievement_rewards_allowed(profile, config):
                    criteria['reward_state'] = ('unpaid' if source == 'recalculation' else 'disabled')
                row_id = save(identifier, scope, now, 'level' if key == 'permanent' else source, criteria)
                if row_id:
                    yield dict(id=identifier, row_id=row_id, scope=scope, criteria=criteria,
                               title=definition['title'] + ' · ' + tier_name(tier),
                               reward=number(config, 'XP_' + tier.upper(),
                                             dict(bronze=25, silver=75, gold=150)[tier], low=0))

    grants = [g for key, definition in catalog.items() if key != 'permanent'
              for g in collect(key, definition, evaluations)]
    projected_level_xp = profile.lifetime_xp
    if preview:
        if ledger.achievement_rewards_allowed(profile, config):
            potential = sum(g['reward'] for g in grants)*ledger.UNIT
            units = ledger.achievement_budget(session, profile, config, now, potential)
            report['units'] += units
            account = session.get(ledger.XPAccount, uid)
            projected_level_xp += (units + (account.lifetime_remainder if account else 0)) // ledger.UNIT
    else:
        ledger.reward_achievements(session, profile, grants, config, now)
        if report is not None:
            report['units'] += sum(g.get('paid', 0) for g in grants)
    if 'achievement_metrics' in session.info:
        session.info['achievement_metrics']['units'] += sum(g.get('paid', 0) for g in grants)
    links = [dict(row=g['row_id'], ref=g['event_id']) for g in grants if g.get('event_id')]
    if links:
        session.execute(table.update().where(table.c.id == bindparam('row')).values(
            xp_event_id=bindparam('ref')), links)

    # Avalia uma só vez, após o crédito. Nível nunca entra na lista de prêmios.
    if 'permanent' in catalog and config.get('XP_ENABLED', True):
        level = get_level_info(projected_level_xp if preview else profile.lifetime_xp, normalize_level_table(config.get('XP_LEVEL_TABLE')))
        progress = evaluations[-1]
        progress['permanent'] = dict(period='permanent', value=level['level_number'],
                                     goals=catalog['permanent']['levels'])
        list(collect('permanent', catalog['permanent'], [progress]))
    if not preview and source != 'recalculation':
        notify(session, profile, grants, catalog, config)
    return bool(session.info.get('achievement_changed'))


def public_medals(medals):
    """Projeta apenas o melhor resultado válido de cada categoria."""
    best = {}
    for medal in medals:
        category, _, tier = medal.get('id', '').rpartition('_')
        if not category or tier not in TIERS:
            continue
        if category not in best or TIERS.index(tier) > TIERS.index(best[category]['level']):
            best[category] = {k: medal[k] for k in ('id', 'title', 'level', 'tier_name', 'description')}
    return list(best.values())


def read(uid, config, manager):
    if not manager:
        return dict(achievements=[], achievement_progress={})
    catalog = definitions(config)
    from ..data_manager import DataManager
    if isinstance(manager, DataManager):
        owner = db.session.get(UserProfile, uid)
        if owner and owner.media_server_type and owner.media_server_type.lower() != config.get('MEDIA_SERVER_TYPE', 'plex').lower():
            return dict(achievements=[], achievement_progress={})
        # O histórico de ciclos não aumenta o tamanho da resposta de perfil.
        latest = select(func.max(UnlockedAchievement.id)).where(
            UnlockedAchievement.media_user_id == uid, UnlockedAchievement.revoked_at.is_(None)).group_by(UnlockedAchievement.achievement_id)
        rows = db.session.scalars(select(UnlockedAchievement).where(
            UnlockedAchievement.id.in_(latest)).order_by(UnlockedAchievement.id))
        medals = [(r.achievement_id, r.unlocked_at, r.criteria) for r in rows]
        state = db.session.get(AchievementState, uid)
        if state and state.server_key and state.server_key != server_key(config):
            return dict(achievements=[], achievement_progress={})
    else:
        medals = [(key, None, None) for key in manager.get_unlocked_achievements(uid)]
        state = None
    result = []
    for identifier, at, criteria in medals:
        key, _, tier = identifier.rpartition('_')
        if key in catalog and tier in catalog[key]['levels']:
            item = catalog[key]
            text = (description(key, criteria) if criteria and criteria.get('goal') is not None
                    else gettext('Critérios originais indisponíveis.'))
            result.append(dict(id=identifier, title=item['title'], description=text,
                               icon=item['icon'], level=tier, tier_name=tier_name(tier), unlocked_at=iso(at), criteria=criteria))
    progress = state.progress if state and config.get('ACHIEVEMENT_SHOW_PROGRESS', True) else {}
    return dict(achievements=result, achievement_progress={k: v for k, v in progress.items() if k in catalog})
