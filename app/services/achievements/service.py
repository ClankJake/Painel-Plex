"""Sincronização incremental com confirmação atômica por perfil."""
import json
import logging
import sqlite3
from bisect import bisect_left
from contextlib import closing
from functools import partial
from operator import itemgetter
from datetime import datetime, timedelta, timezone

from filelock import Timeout
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from sqlalchemy.dialects.sqlite import insert

from ... import extensions
from ...locks import trava_por_chave
from ...models import (AchievementPlay as Play, AchievementState as State, ExclusaoDePerfil,
                       UserProfile, XPEvent, XPSeason, Task, agora_utc)
from ...utils.identity import normalize_user_id
from ..media_server.jellyfin.stats_api import JellyfinStatsApi
from ..xp import seasons
from ..xp.history import digest, pages, prepare_pages, select_source
from ..xp.intervals import epoch
from ..xp.ledger import transaction
from .definitions import definitions, server_key, windows
from . import metadata
from .rarity import SYSTEM_IDS
from .evaluator import metrics, normalize
from .progress import award, snapshot

log = logging.getLogger(__name__)
DAY = timedelta(days=1)


def lookback(config):
    # Mantém o contexto de retomadas inclusive na troca de dia ou temporada.
    from .definitions import number
    return DAY * max(2, number(config, 'PERIOD_DAYS', 30, high=3650))



def fetch(api, uid, since, now, config, stage):
    api, source, native, plex = select_source(api, config)
    after, activity = prepare_pages(api, uid, source, epoch(since))
    lookup = partial(metadata.lookup, config, now)
    resolver = lookup if source == 'reporting' and isinstance(api, JellyfinStatsApi) else None
    stage.execute('CREATE TABLE events (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
    lower, upper = epoch(since), epoch(now)
    for batch in pages(api, uid, after, source, activity, metadata=resolver):
        details = {}
        current_page = {}
        if source == 'tautulli' and plex:
            keys = [str(row['rating_key']) for row in batch
                    if str(row.get('rating_key')).isascii() and str(row.get('rating_key')).isdigit()
                    and row.get('media_type') in ('movie', 'episode')]
            if keys:
                details = lookup(keys, native._detalhes)
        for item in batch:
            if item.get('user_id') is not None and normalize_user_id(item['user_id']) != uid:
                raise ValueError('Usuário incorreto')
            meta = details.get(str(item.get('rating_key')))
            if meta:
                item = dict(item, is_extra=item.get('is_extra') or meta.get('extra'),
                            runtime=meta.get('duracao') or item.get('runtime'),
                            year=meta.get('ano') or item.get('year'),
                            directors=meta.get('realizadores') or item.get('directors'),
                            added_at=meta.get('adicionado') or item.get('added_at'))
            row = normalize(item, source)
            if not row or row['stop'] <= lower:
                continue
            if row['stop'] > upper:
                activity.observe(dict(started=row['start']))
                continue
            previous = current_page.setdefault(row['id'], row)
            if previous != row:
                raise ValueError('Identificador de reprodução conflitante')
        try:
            stage.executemany('INSERT INTO events VALUES (?, ?)',
                              ((key, json.dumps(row)) for key, row in current_page.items()))
        except sqlite3.IntegrityError as exc:
            # Uma página deslocada pode ocultar registros. Não avance o marcador.
            raise ValueError('Páginas de histórico sobrepostas') from exc
    through = now
    if activity.earliest:
        through = min(now, datetime.fromtimestamp(activity.earliest, timezone.utc).replace(tzinfo=None))
    return source, through


def evaluate(rows, catalog, config, cycles, at, zone):
    periods = windows(config, at, cycles)
    results, progress = {}, {}
    for key, definition in catalog.items():
        period = definition['period']
        if period == 'permanent' or period not in periods:
            continue
        start, end = periods[period]
        if period not in results:
            stop = min(end or at, at)
            first = bisect_left(rows, epoch(start - lookback(config)), key=itemgetter('start'))
            last = bisect_left(rows, epoch(stop) + bool(stop.microsecond), key=itemgetter('start'))
            results[period] = metrics(rows[first:last], start, stop, config, zone)
        values = results[period]
        progress[key] = dict(snapshot(key, definition, (start, end), config, zone),
                             value=values[key], goals=definition['levels'], active_days=values['active_days'])
        if key == 'weekend_warrior':
            progress[key].update(weekend_seconds=values['weekend_seconds'], hours=definition['hours'])
        if period == 'season':
            progress[key]['season_id'] = next(c.id for c in cycles if c.start_date == start)
    return progress


def store(session, uid, stage):
    earliest = None
    cursor = stage.execute('SELECT id, data FROM events')
    while block := cursor.fetchmany(400):
        events = {eid: json.loads(raw) for eid, raw in block}
        known = dict(session.execute(select(Play.event_id, Play.evidence).where(
            Play.media_user_id == uid, Play.event_id.in_(list(events)))).all())
        changes = []
        for eid, row in events.items():
            if known.get(eid) == row:
                continue
            earliest = min(earliest or row['start'], row['start'])
            changes.append(dict(media_user_id=uid, event_id=eid, started=row['start'], evidence=row))
        if changes:
            stmt = insert(Play.__table__)
            session.execute(stmt.on_conflict_do_update(index_elements=['media_user_id', 'event_id'],
                set_=dict(started=stmt.excluded.started, evidence=stmt.excluded.evidence)), changes)
    return earliest


def sync(api, uid, name, config, now=None):
    uid = normalize_user_id(uid)
    if not uid or not name or uid in SYSTEM_IDS:
        return
    with trava_por_chave('achievements', uid, timeout=0), closing(sqlite3.connect('')) as stage:
        changed = _sync(api, uid, name, config, now or agora_utc(), stage)
    extensions.db.session.expire_all()
    if not changed:
        return
    from ..xp.ledger import invalidate
    invalidate()


def _sync(api, uid, name, config, now, stage):
    catalog = definitions(config)
    if not catalog:
        return
    zone = seasons.zone()
    server = config.get('MEDIA_SERVER_TYPE', 'plex').lower()
    with Session(extensions.db.engine, expire_on_commit=False) as read:
        profile = read.get(UserProfile, uid)
        if profile and profile.media_server_type and profile.media_server_type.lower() != server:
            return
        if not profile and read.get(ExclusaoDePerfil, uid):
            return
        state = read.get(State, uid)
        if state and state.server_key and state.server_key != server_key(config):
            return
        if profile and profile.status != 'active':
            return
        checkpoint = state.through if state and state.source != 'manual' else None
        cycles = []
        periods = {d['period'] for d in catalog.values()} - {'permanent'}
        if 'season' in periods:
            cycles = read.scalars(select(XPSeason).where(XPSeason.status != 'paused',
                (XPSeason.end_date.is_(None)) | (XPSeason.end_date > (checkpoint or now) - 2*DAY))
                .order_by(XPSeason.start_date.desc())).all()
        current = windows(config, now, cycles)
        first = min((current[k][0] for k in periods & current.keys()), default=now)
        review = not checkpoint or now - state.reviewed_at >= DAY
        since = checkpoint - 2*DAY if checkpoint else first - lookback(config)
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
    source, through = fetch(api, uid, since, now, config, stage)
    with transaction() as session:
        owner = session.get(UserProfile, uid)
        if not owner:
            if profile or session.get(ExclusaoDePerfil, uid) or not stage.execute('SELECT 1 FROM events LIMIT 1').fetchone():
                return
            owner = UserProfile(media_user_id=uid, username=name, media_server_type=server)
            session.add(owner)
            session.flush()
        state = session.get(State, uid)
        if owner.status != 'active' or (owner.media_server_type and owner.media_server_type.lower() != server):
            return
        if (state.through if state and state.source != 'manual' else None) != checkpoint:
            return
        if not state:
            state = State(media_user_id=uid)
            session.add(state)
        elif state.server_key and state.server_key != server_key(config):
            return
        if not state.server_key:
            session.info['achievement_changed'] = True
        state.server_key = server_key(config)
        state.source, state.through = source, through
        if review:
            state.reviewed_at = now
        previous = state.progress
        if previous is None:
            state.progress = {}
        changed = store(session, uid, stage)
        # Reconstitui as janelas que fecharam enquanto o servidor ficou fora.
        # Um registro atrasado também pode completar uma janela já encerrada.
        times = {now}
        if checkpoint:
            # O dia de uma sessão atrasada e os dias seguintes que já têm
            # atividade podem ser os primeiros a atingir uma meta.
            if changed:
                days = set()
                for data in session.scalars(select(Play.evidence).where(
                        Play.media_user_id == uid, Play.started >= changed)):
                    if not data.get('invalid'):
                        for ts in (data['start'], data.get('stop', data['start'] + data['seconds'])-1):
                            days.add(datetime.fromtimestamp(ts, zone).date())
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
            Play.started >= epoch(lower - lookback(config)), Play.started < epoch(now))
            .order_by(Play.started, Play.event_id)).all()
        evaluations = [evaluate(rows, catalog, config, cycles, at, zone) for at in sorted(times)]
        progress = evaluations[-1]
        awarded = award(session, owner, catalog, evaluations, now, config, source)
        state.progress = progress
    return awarded or previous != progress


def run_batch(api, config, users=()):
    """Prioriza novas reproduções já detectadas pelo XP, mesmo com saldo limitado."""
    if not definitions(config):
        return
    now = agora_utc()
    with transaction() as session:
        task = Task(name='achievement_auto', status='running', started_at=now, payload=server_key(config))
        session.add(task)
    if not api or not api.is_configured:
        with transaction() as session:
            row = session.get(Task, task.id)
            row.status, row.completed_at = 'failed', agora_utc()
            row.result = json.dumps(dict(offline=True))
        return
    failures = []
    try:
        done = _process_profiles(api, config, users, failures)
    except Exception:
        with transaction() as session:
            row = session.get(Task, task.id)
            row.status, row.completed_at = 'failed', agora_utc()
        raise
    with transaction() as session:
        row = session.get(Task, task.id)
        row.progress_total = row.progress_current = done
        row.result = json.dumps(dict(failures=failures, failed=len(failures)))
        row.status = 'failed' if failures else 'completed'
        row.completed_at = agora_utc()


def _process_profiles(api, config, users, failures):
    metadata.expire(agora_utc())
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
            failures.append(digest(uid))
            log.warning('Conquistas adiadas até o próximo ciclo (%s).', type(exc).__name__)
    return len(profiles)
