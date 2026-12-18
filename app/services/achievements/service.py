"""Sincronização incremental com confirmação atômica por perfil."""
import logging
from datetime import datetime, timedelta, timezone

from filelock import Timeout
from sqlalchemy import select, func
from sqlalchemy.orm import Session

from ... import extensions
from ...locks import trava_por_chave
from ...models import (AchievementPlay as Play, AchievementState as State, ExclusaoDePerfil,
                       UserProfile, XPEvent, XPSeason, agora_utc)
from ...utils.identity import normalize_user_id
from ..xp import seasons
from ..xp.history import pages, prepare_pages, select_source
from ..xp.intervals import epoch
from ..xp.ledger import transaction
from .definitions import definitions, windows
from .evaluator import metrics, normalize
from .progress import award, snapshot

log = logging.getLogger(__name__)
DAY = timedelta(days=1)


def fetch(api, uid, since, now, config):
    api, source, native, plex = select_source(api, config)
    after, activity = prepare_pages(api, uid, source, epoch(since))
    events = {}
    lower, upper = epoch(since), epoch(now)
    for batch in pages(api, uid, after, source, activity):
        details = {}
        current_page = set()
        if source == 'tautulli' and plex:
            keys = [str(row['rating_key']) for row in batch if str(row.get('rating_key')).isdigit()
                    and row.get('media_type') in ('movie', 'episode')]
            if keys:
                details = native._detalhes(keys, strict=True)
        for item in batch:
            if item.get('user_id') is not None and normalize_user_id(item['user_id']) != uid:
                raise ValueError('Usuário incorreto')
            meta = details.get(str(item.get('rating_key')))
            if meta:
                item = dict(item, runtime=meta.get('duracao') or item.get('runtime'),
                            year=meta.get('ano') or item.get('year'),
                            directors=meta.get('realizadores') or item.get('directors'),
                            added_at=meta.get('adicionado') or item.get('added_at'))
            row = normalize(item, source)
            if not row or row['start'] + row['seconds'] <= lower:
                continue
            if row['start'] + row['seconds'] > upper:
                activity.observe(dict(started=row['start']))
                continue
            # Uma linha deslocada para a próxima página pode ter escondido
            # outra. Nesse caso repetimos a janela inteira com o mesmo marcador.
            if row['id'] in events and row['id'] not in current_page:
                raise ValueError('Páginas de histórico sobrepostas')
            current_page.add(row['id'])
            previous = events.setdefault(row['id'], row)
            if previous != row:
                raise ValueError('Identificador de reprodução conflitante')
    through = now
    if activity.earliest:
        through = min(now, datetime.fromtimestamp(activity.earliest, timezone.utc).replace(tzinfo=None))
    return source, events, through


def evaluate(rows, catalog, config, cycles, at, zone):
    periods = windows(config, at, cycles)
    results, progress = {}, {}
    for key, definition in catalog.items():
        period = definition['period']
        if period == 'permanent' or period not in periods:
            continue
        start, end = periods[period]
        if period not in results:
            results[period] = metrics(rows, start, min(end or at, at), config, zone)
        values = results[period]
        progress[key] = dict(snapshot(key, definition, (start, end), config, zone),
                             value=values[key], goals=definition['levels'], active_days=values['active_days'])
    return progress


def store(session, uid, events):
    changed = []
    ids = list(events)
    for i in range(0, len(ids), 400):
        block = ids[i:i+400]
        known = {p.event_id: p for p in session.scalars(select(Play).where(
            Play.media_user_id == uid, Play.event_id.in_(block)))}
        for eid in block:
            row = events[eid]
            play = known.get(eid)
            if play and play.evidence == row:
                continue
            if not play:
                play = Play(media_user_id=uid, event_id=eid)
                session.add(play)
            play.started, play.evidence = row['start'], row
            changed.append(row['start'])
    session.flush()
    return changed


def sync(api, uid, name, config, now=None):
    uid = normalize_user_id(uid)
    if not uid or not name:
        return
    with trava_por_chave('achievements', uid, timeout=0):
        changed = _sync(api, uid, name, config, now or agora_utc())
    extensions.db.session.expire_all()
    if not changed:
        return
    try:
        extensions.cache.delete_memoized(extensions.stats_manager.get_user_watch_details)
    except Exception:
        log.warning('Falha ao invalidar o cache de detalhes das conquistas.')


def _sync(api, uid, name, config, now):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    catalog = definitions(config)
    zone = seasons.zone()
    server = config.get('MEDIA_SERVER_TYPE', 'plex').lower()
    with Session(extensions.db.engine, expire_on_commit=False) as read:
        profile = read.get(UserProfile, uid)
        if profile and profile.media_server_type and profile.media_server_type.lower() != server:
            return
        if not profile and read.get(ExclusaoDePerfil, uid):
            return
        state = read.get(State, uid)
        checkpoint = state.through if state else None
        cycles = []
        periods = {d['period'] for d in catalog.values()} - {'permanent'}
        if 'season' in periods:
            cycles = read.scalars(select(XPSeason).where(XPSeason.status != 'paused',
                (XPSeason.end_date.is_(None)) | (XPSeason.end_date > (checkpoint or now) - 2*DAY))
                .order_by(XPSeason.start_date.desc())).all()
        current = windows(config, now, cycles)
        first = min((current[k][0] for k in periods & current.keys()), default=now)
        review = not state or now - state.reviewed_at >= DAY
        since = checkpoint - 2*DAY if checkpoint else first
        if review and checkpoint:
            # Após uma parada longa a primeira janela perdida começa ANTES
            # do marcador, inclusive para registros que chegaram com atraso.
            previous = windows(config, checkpoint, cycles)
            since = min(since, first, *(previous[k][0] for k in periods & previous.keys()))
        if checkpoint:
            # Uma sincronização de XP pode ter encontrado uma sessão mais antiga.
            late = read.scalar(select(func.min(XPEvent.occurred_at)).where(
                XPEvent.media_user_id == uid, XPEvent.created_at >= checkpoint,
                XPEvent.occurred_at >= first, XPEvent.event_type == 'play'))
            if late:
                since = min(since, late)

    # Nenhum acesso externo dentro da reserva de escrita do SQLite.
    source, events, through = fetch(api, uid, since, now, config)
    with transaction() as session:
        owner = session.get(UserProfile, uid)
        if not owner:
            if profile or session.get(ExclusaoDePerfil, uid) or not events:
                return
            owner = UserProfile(media_user_id=uid, username=name, media_server_type=server)
            session.add(owner)
            session.flush()
        state = session.get(State, uid)
        if not state:
            state = State(media_user_id=uid)
            session.add(state)
        state.source, state.through = source, through
        if review:
            state.reviewed_at = now
        previous = state.progress
        if previous is None:
            state.progress = {}
        changed = store(session, uid, events)
        # Reconstitui as janelas que fecharam enquanto o servidor ficou fora.
        # Um registro atrasado também pode completar uma janela já encerrada.
        times = {now}
        if checkpoint:
            # O dia de uma sessão atrasada e os dias seguintes que já têm
            # atividade podem ser os primeiros a atingir uma meta.
            if changed:
                days = {datetime.fromtimestamp(ts, zone).date() for ts in session.scalars(
                    select(Play.started).where(Play.media_user_id == uid, Play.started >= min(changed)))}
                for day in days:
                    midnight = seasons.midnight(day + DAY)
                    if midnight <= now:
                        times.add(midnight - timedelta(microseconds=1))
            for cycle in cycles:
                if cycle.end_date and checkpoint <= cycle.end_date <= now:
                    times.add(cycle.end_date - timedelta(microseconds=1))
        earliest = windows(config, min(times), cycles)
        lower = min([first] + [earliest[k][0] for k in periods & earliest.keys()]
                    + [cycle.start_date for cycle in cycles])
        rows = session.scalars(select(Play.evidence).where(Play.media_user_id == uid,
            Play.started >= epoch(lower - DAY), Play.started < epoch(now))
            .order_by(Play.started, Play.event_id)).all()
        evaluations = [evaluate(rows, catalog, config, cycles, at, zone) for at in sorted(times)]
        progress = evaluations[-1]
        if config.get('XP_ENABLED', True):
            level = get_level_info(owner.lifetime_xp, normalize_level_table(config.get('XP_LEVEL_TABLE')))
            progress['permanent'] = dict(period='permanent', value=level['level_number'],
                                         goals=catalog['permanent']['levels'])
        awarded = award(session, owner, catalog, evaluations, now)
        state.progress = progress
    return awarded or previous != progress


def run_batch(api, config, users=()):
    """Prioriza novas reproduções já detectadas pelo XP, mesmo com saldo limitado."""
    with Session(extensions.db.engine) as read:
        recent = select(XPEvent.id).where(
            XPEvent.media_user_id == UserProfile.media_user_id,
            XPEvent.occurred_at >= agora_utc() - 2*DAY, XPEvent.event_type == 'play',
            (State.through.is_(None)) | (XPEvent.created_at >= State.through)).exists()
        profiles = dict(read.execute(select(UserProfile.media_user_id, UserProfile.username)
            .outerjoin(State, State.media_user_id == UserProfile.media_user_id)
            .order_by(recent.desc(), State.through, UserProfile.media_user_id)).all())
    for user in users:
        if not isinstance(user, dict):
            continue
        uid = normalize_user_id(user.get('id'))
        if uid and user.get('username'):
            profiles.setdefault(uid, user['username'])
    admin = normalize_user_id(config.get('ADMIN_USER_ID'))
    if admin and config.get('ADMIN_USER'):
        profiles.setdefault(admin, config['ADMIN_USER'])
    retry = []
    for uid, name in profiles.items():
        try:
            sync(api, uid, name, config)
        except Timeout:
            continue
        except Exception as exc:
            log.warning('Falha ao avaliar conquistas (%s). Nova tentativa ao fim do lote.', type(exc).__name__)
            retry.append((uid, name))
    for uid, name in retry:
        try:
            sync(api, uid, name, config)
        except Exception as exc:
            log.warning('Conquistas adiadas até o próximo ciclo (%s).', type(exc).__name__)
