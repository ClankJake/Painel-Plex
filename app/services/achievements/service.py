"""Sincronização incremental com confirmação atômica por perfil."""
import json
import sqlite3
from bisect import bisect_left
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from operator import itemgetter
from uuid import uuid4

from sqlalchemy import select, func
from sqlalchemy.orm import Session
from sqlalchemy.dialects.sqlite import insert

from ... import extensions
from ...locks import trava_por_chave
from ...models import (AchievementPlay as Play, AchievementState as State, ExclusaoDePerfil,
                       UserProfile, XPEvent, XPSeason, Task, agora_utc)
from ...utils.identity import normalize_user_id
from ..media_server.jellyfin.stats_api import JellyfinStatsApi
from ..media_server.plex.stats_api import PlexStatsApi
from ..tautulli.api_client import batch_requests
from ..xp import seasons
from ..xp.history import (Activity, HistoryError, digest, event_key, index_activity, pages,
                          prepare_pages, select_source, session_start)
from ..xp.intervals import epoch
from ..xp.ledger import transaction
from .definitions import definitions, server_key, windows
from . import metadata
from .diagnostics import Attempt, Batch, Recovery, classify
from .rarity import SYSTEM_IDS
from .evaluator import merge_evidence, metrics, normalize
from .progress import award, snapshot

DAY = timedelta(days=1)


def lookback(config):
    # Mantém o contexto de retomadas inclusive na troca de dia ou temporada.
    from .definitions import number
    return DAY * max(2, number(config, 'PERIOD_DAYS', 30, high=3650))


def invalidation(item, source):
    # A ausência numa página nunca equivale a exclusão. Só a própria
    # fonte pode corrigir a identidade previamente observada.
    start = session_start(item) if source == 'tautulli' else item.get('started') or item.get('date')
    if item.get('removed'):
        reason = 'removed'
    elif any(item.get(k) for k in ('is_extra', 'extra_type', 'extraType', 'is_trailer', 'trailer')):
        reason = 'extra'
    elif item.get('media_type') and item['media_type'] not in ('movie', 'episode'):
        reason = 'type'
    elif item.get('estimated'):
        reason = 'estimated'
    elif (item.get('media_type') and item.get('rating_key') is not None
          and start and item.get('duration') is not None):
        reason = 'invalid'
    else:
        return None
    return dict(id=event_key(source, item), source=source, invalid=reason,
                original_start=int(start) if source == 'tautulli' and start else start)


def recover_pending(uid, source, first, stage, lookup, provider):
    """Recupera em lotes mesmo se a página remota já não contiver o evento."""
    # Só evidências locais do servidor e da fonte atuais. A página recém-lida
    # tem precedência, inclusive nas invalidações. A leitura termina antes da rede.
    last = ''
    while True:
        query = select(Play.event_id, Play.evidence).where(
            Play.media_user_id == uid, Play.event_id > last, Play.archived.is_(False),
            Play.started >= epoch(first), Play.evidence['source'].as_string() == source,
            Play.evidence['runtime'].as_integer() == 0).order_by(Play.event_id).limit(400)
        with extensions.db.engine.connect() as conn:
            block = dict(conn.execute(query).all())
        if not block:
            break
        last = next(reversed(block))
        final = len(block) < 400
        marks = ','.join('?' for _ in block)
        for eid, in stage.execute(f'SELECT id FROM events WHERE id IN ({marks})', tuple(block)):
            del block[eid]
        rows = [r for r in block.values() if source == 'reporting' or
                (r['media'].isascii() and r['media'].isdigit())]
        details = lookup([r['media'] for r in rows], provider._detalhes, retry=True)
        changes = []
        for row in rows:
            item = details.get(row['media'], {})
            if item.get('extra') or item.get('ExtraType') or item.get('Type') in ('Trailer', 'Clip'):
                row = dict(id=row['id'], source=source, invalid='extra')
            else:
                if source == 'reporting':
                    runtime = provider._inteiro(item.get('RunTimeTicks')) // 10_000_000
                    if 'People' in item:
                        row['directors'] = provider._realizadores(item)
                    row['year'] = provider._inteiro(item.get('ProductionYear')) or row['year']
                    added = provider._data_iso(item.get('DateCreated'))
                    if added:
                        row['added'] = int(added.timestamp())
                else:
                    runtime = item.get('duracao')
                    for target, key in [('added','adicionado'), ('year','ano'), ('directors','realizadores')]:
                        if key in item:
                            row[target] = item[key]
                if type(runtime) is not int or not 0 < runtime <= 86400:
                    continue
                row['runtime'] = runtime
            changes.append((row['id'], json.dumps(row)))
        stage.executemany('INSERT INTO events VALUES (?, ?)', changes)
        if final:
            break


def fetch(api, uid, since, now, config, stage, stats, shared, pending_since=None, checked_at=None):
    attempt = shared['attempt']
    attempt.stage = 'configuration'
    attempt.provider = config.get('XP_SOURCE') if config.get('XP_SOURCE') in ('plex', 'tautulli') else 'auto'
    api, source, native, plex = select_source(api, config)
    attempt.provider = source
    attempt.stage = 'activity'
    by_owner = None
    if source == 'tautulli' and hasattr(type(api), 'xp_activity'):
        # A lista é global e o limite de tempo é único para todo o lote.
        by_owner = shared.get('activity')
        if by_owner is None:
            stats['queries'] += 1
            shared['activity'] = by_owner = index_activity(api.xp_activity())
    after, activity = prepare_pages(api, uid, source, epoch(since), by_owner=by_owner)

    attempt.activity = activity

    def lookup(keys, load, *, retry=False):
        attempt.stage = 'metadata'
        attempt.provider = 'plex' if source == 'tautulli' else source

        def count_query():
            stats['queries'] += 1

        def measured(missing, **kwargs):
            # Um 404 no Plex subdivide o bloco até isolar o item ausente.
            if source == 'tautulli' and isinstance(native, PlexStatsApi):
                return load(missing, on_query=count_query, **kwargs)
            items = {}
            size = 200 if source == 'reporting' else 100
            for offset in range(0, len(missing), size):
                count_query()
                items.update(load(missing[offset:offset+size], **kwargs))
            return items

        result = metadata.lookup(config, now, keys, measured, retry=retry)
        attempt.stage, attempt.provider = 'history', source
        return result
    resolver = lookup if source == 'reporting' and isinstance(api, JellyfinStatsApi) else None
    stage.execute('CREATE TABLE events (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
    lower, upper = epoch(since), epoch(now)
    batches = pages(api, uid, after, source, activity, metadata=resolver)
    while True:
        attempt.stage = 'history'
        attempt.page += 1
        stats['queries'] += 1
        try:
            batch = next(batches)
        except StopIteration:
            stats['queries'] -= 1
            attempt.page -= 1
            break
        stats['received'] += len(batch)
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
                raise HistoryError('user_mismatch')
            meta = details.get(str(item.get('rating_key')))
            fallback = []
            if meta:
                item = dict(item, is_extra=item.get('is_extra') or meta.get('extra'))
                # Um acerto no cache anterior à última sincronização não
                # constitui uma correção nova do histórico do usuário.
                cached = checked_at and meta.get('_at', '') <= checked_at.isoformat()
                for target, key, field in [('year', 'ano', 'year'),
                                           ('directors', 'realizadores', 'directors'),
                                           ('added_at', 'adicionado', 'added')]:
                    if key in meta and (item.get(target) is None or
                                        (target != 'directors' and not item[target])):
                        if cached or key in meta.get('_until', {}):
                            fallback.append(field)
                        item[target] = meta[key]
            row = normalize(item, source)
            if not row:
                bad = invalidation(item, source)
                if bad:
                    current_page.setdefault(bad['id'], bad)
                continue
            if meta and not row['runtime']:
                # A posição será validada contra a duração escolhida na mesclagem.
                row['runtime'] = meta.get('duracao', 0)
                if cached or 'duracao' in meta.get('_until', {}):
                    fallback.append('runtime')
            if fallback:
                row['_fallback'] = fallback
            if item.get('removed') is False:
                row['_present'] = True
            if not row['runtime'] and config.get('ACHIEVEMENT_STRICT_COMPLETION') is True:
                row['requires_runtime'] = True
            if row['stop'] <= lower:
                row['existing_only'] = True
            if row['stop'] > upper:
                activity.observe(dict(started=row['start'], user_id=uid, id=row['id']), recovering=True)
                continue
            previous = current_page.setdefault(row['id'], row)
            if previous.get('invalid'):
                current_page[row['id']] = row
                continue
            if previous != row:
                raise HistoryError('conflicting_event')
        try:
            # Um registro malformado sem data utilizável não deve impedir
            # a versão íntegra desse mesmo ID de entrar na página seguinte.
            stage.executemany("DELETE FROM events WHERE id=? AND json_extract(data,'$.invalid')='invalid'",
                              ((eid,) for eid, row in current_page.items() if not row.get('invalid')))
            stage.executemany('INSERT INTO events VALUES (?, ?)',
                              ((key, json.dumps(row)) for key, row in current_page.items()))
        except sqlite3.IntegrityError as exc:
            # Uma página deslocada pode ocultar registros. Não avance o marcador.
            raise HistoryError('overlapping_pages', 'Páginas de histórico sobrepostas') from exc
    if pending_since is not None and (resolver or (source == 'tautulli' and plex)):
        recover_pending(uid, source, pending_since, stage, lookup, api if resolver else native)
    through = now
    if activity.earliest:
        through = min(now, datetime.fromtimestamp(activity.earliest, timezone.utc).replace(tzinfo=None))
    return source, through, activity.incomplete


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


def recover(session, uid, times, catalog, config, cycles, zone):
    """Limita os dados em memória às janelas de um bloco de até 31 dias."""
    periods = {d['period'] for d in catalog.values()} - {'permanent'}
    pending = sorted(times)
    offset = 0
    while offset < len(pending):
        limit = bisect_left(pending, pending[offset] + 31*DAY, lo=offset)
        block = pending[offset:limit]
        ranges = [windows(config, at, cycles) for at in block]
        first = min((bounds[k][0] for bounds in ranges for k in periods & bounds.keys()),
                    default=block[0])
        query = select(Play.evidence).where(Play.media_user_id == uid, Play.archived.is_(False),
            Play.started >= epoch(first - lookback(config)),
            Play.started < epoch(block[-1]) + bool(block[-1].microsecond)).order_by(Play.started, Play.event_id)
        rows = [row for row in session.scalars(query.execution_options(yield_per=400))
                if not row.get('invalid')]
        for at in block:
            yield evaluate(rows, catalog, config, cycles, at, zone)
        offset = limit


def store(session, uid, stage, stats):
    earliest = None
    cursor = stage.execute('SELECT id, data FROM events')
    while block := cursor.fetchmany(400):
        events = {eid: json.loads(raw) for eid, raw in block}
        # A chave composta separa as contas. _sync confere o servidor do
        # marcador antes e depois da rede, na mesma transação desta gravação.
        known = {eid: (data, archived) for eid, data, archived in session.execute(
            select(Play.event_id, Play.evidence, Play.archived).where(
                Play.media_user_id == uid, Play.event_id.in_(list(events))))}
        changes = []
        for eid, row in events.items():
            old, archived = known.get(eid, (None, False))
            if row.pop('existing_only', False) and not old:
                continue
            if archived or (old and old.get('archived')):
                continue
            present = row.pop('_present', False)
            if old and old.get('invalid') == 'removed' and not present:
                continue
            if row.get('invalid'):
                if not old:
                    continue
                start = row.pop('original_start', None)
                if row['invalid'] == 'invalid' and start is not None and str(start) != str(old['start']):
                    # Dado malformado e início contraditório não confirmam remoção.
                    continue
                row['start'] = old['start']
                if old.get('runtime') or old.get('requires_runtime'):
                    row['requires_runtime'] = True
            if old and not old.get('invalid'):
                old.setdefault('stop', old['start'] + old['seconds'])
            elif (old and old.get('requires_runtime') and not row.get('invalid')
                  and (not row['runtime'] or 'runtime' in row.get('_fallback', ()))):
                # Uma página parcial não desfaz uma invalidação confirmada.
                continue
            row = merge_evidence(old, row)
            stats['events'] += 1
            if old == row:
                continue
            stats['invalidated' if row.get('invalid') else 'corrected' if old else 'new'] += 1
            earliest = min(earliest or row['start'], row['start'], old['start'] if old else row['start'])
            changes.append(dict(media_user_id=uid, event_id=eid, started=row['start'], evidence=row))
        if changes:
            stmt = insert(Play.__table__)
            session.execute(stmt.on_conflict_do_update(index_elements=['media_user_id', 'event_id'],
                set_=dict(started=stmt.excluded.started, evidence=stmt.excluded.evidence)), changes)
    return earliest


def sync(api, uid, name, config, now=None, *, stats=None, local=False, shared=None):
    uid = normalize_user_id(uid)
    if not uid or not name or uid in SYSTEM_IDS:
        return
    if shared is None:
        shared = {}
    if 'attempt' not in shared:
        shared['attempt'] = Attempt('-', uid)
    with trava_por_chave('achievements', uid, timeout=0), closing(sqlite3.connect('')) as stage:
        counts = stats if stats is not None else Counter()
        changed = _sync(api, uid, name, config, now or agora_utc(), stage, counts, local, shared)
    extensions.db.session.expire_all()
    if changed:
        from ..xp.ledger import invalidate
        invalidate()
    return changed


def _sync(api, uid, name, config, now, stage, counts, local, shared):
    attempt = shared['attempt']
    attempt.stage = 'profile'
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
        review = not checkpoint or now - state.reviewed_at >= DAY or state.policy_hash != policy(config)
        since = checkpoint - 2*DAY if checkpoint else first - lookback(config)
        pending_since = None
        if checkpoint:
            # A primeira janela perdida pode começar antes do marcador.
            # Inclui suas retomadas mesmo quando a fonte já expirou o histórico.
            previous = windows(config, checkpoint, cycles)
            earliest = min([first] + [previous[k][0] for k in periods & previous.keys()])
            pending_since = earliest - lookback(config)
            if review:
                since = min(since, earliest)
            # Uma sincronização de XP pode ter encontrado uma sessão mais antiga.
            late = read.scalar(select(func.min(XPEvent.occurred_at)).where(
                XPEvent.media_user_id == uid, XPEvent.created_at >= checkpoint,
                XPEvent.occurred_at >= first-lookback(config), XPEvent.event_type == 'play'))
            if late:
                since = min(since, late)

    # Nenhum acesso externo dentro da reserva de escrita do SQLite.
    if local:
        if not checkpoint:
            return
        source, through = state.source, checkpoint
    else:
        source, through, incomplete = fetch(api, uid, since, now, config, stage, counts, shared,
                                            pending_since, state.checked_at if state else None)
        if incomplete:
            # Na primeira leitura o limite inferior real da consulta é o
            # único marcador conservador. Nunca fabricar um início de sessão.
            through = min(through, checkpoint or since)
    attempt.stage, attempt.provider, attempt.page = 'commit', 'sqlite', 0
    delta = Counter()
    with transaction() as session:
        owner = session.get(UserProfile, uid)
        if not owner:
            if profile or session.get(ExclusaoDePerfil, uid) or not stage.execute(
                    "SELECT 1 FROM events WHERE json_extract(data,'$.invalid') IS NULL AND json_extract(data,'$.existing_only') IS NULL LIMIT 1").fetchone():
                return
            owner = UserProfile(media_user_id=uid, username=name, media_server_type=server)
            session.add(owner)
            session.flush()
        state = session.get(State, uid)
        if owner.status != 'active' or (owner.media_server_type and owner.media_server_type.lower() != server):
            return
        if (state.through if state and state.source != 'manual' else None) != checkpoint:
            raise HistoryError('concurrent_update')
        if not state:
            state = State(media_user_id=uid)
            session.add(state)
        elif state.server_key and state.server_key != server_key(config):
            return
        if not state.server_key:
            session.info['achievement_changed'] = True
        state.server_key = server_key(config)
        state.source, state.through = source, through
        if review and not local:
            state.reviewed_at = now
        if not local:
            state.checked_at = now
            state.policy_hash = policy(config)
        previous = state.progress
        if previous is None:
            state.progress = {}
        changed = None if local else store(session, uid, stage, delta)
        # Reconstitui as janelas que fecharam enquanto o servidor ficou fora.
        # Um registro atrasado também pode completar uma janela já encerrada.
        times = {now}
        if checkpoint:
            # O dia de uma sessão atrasada e os dias seguintes que já têm
            # atividade podem ser os primeiros a atingir uma meta.
            if changed:
                days = set()
                for data in session.scalars(select(Play.evidence).where(
                        Play.media_user_id == uid, Play.started >= changed).execution_options(yield_per=400)):
                    if not data.get('invalid') and not data.get('archived'):
                        for ts in (data['start'], data.get('stop', data['start'] + data['seconds'])-1):
                            days.add(datetime.fromtimestamp(ts, zone).date())
                for day in days:
                    midnight = seasons.midnight(day + DAY)
                    if midnight <= now:
                        times.add(midnight - timedelta(microseconds=1))
            for cycle in cycles:
                if cycle.end_date and checkpoint <= cycle.end_date <= now:
                    times.add(cycle.end_date - timedelta(microseconds=1))
        attempt.stage = 'evaluation'
        evaluations = list(recover(session, uid, times, catalog, config, cycles, zone))
        progress = evaluations[-1]
        session.info['achievement_metrics'] = delta
        awarded = award(session, owner, catalog, evaluations, now, config, source)
        state.progress = progress
        attempt.stage = 'commit'
    counts.update(delta)
    return bool(awarded or changed or previous != progress)


def policy(config):
    return digest([{k: v for k, v in config.items() if k.startswith('ACHIEVEMENT_')
                    or k in ('XP_ENABLED', 'XP_SOURCE', 'XP_LEVEL_TABLE')}, str(seasons.zone())])


def run_batch(api, config, users=()):
    """Os totais de sucesso só avançam depois do commit da conta."""
    from . import retention
    if not definitions(config):
        return
    now = agora_utc()
    task = Task(id=str(uuid4()), name='achievement_auto', status='running', started_at=now,
                payload=server_key(config))
    report = Batch(task.id)
    attempt = Attempt(task.id, '', provider='sqlite', stage='start')
    recovery = None
    try:
        with transaction() as session:
            previous = session.scalar(select(Task).where(Task.name == task.name,
                Task.payload == task.payload).order_by(Task.created_at.desc()).limit(1))
            last = json.loads(previous.result or '{}') if previous else {}
            retry = set(last.get('failures', []) + last.get('postponed', []))
            resume = bool(previous and (previous.status == 'running' or last.get('offline')))
            recovery = Recovery(last)
            session.add(task)
        attempt.stage = 'profiles'
        if not api or not api.is_configured:
            report.offline = True
            report.causes['configuration_error'] += 1
            Attempt(task.id, '', stage='configuration').record('configuration_error', result='failed')
        else:
            with batch_requests():
                _process_profiles(api, config, users, report, retry, resume, now, recovery)
            report.offline = recovery.blocked and not report.counts['changed'] and not report.counts['unchanged']
            if report.retention_users and not recovery.blocked and not report.retention_blocked:
                attempt.stage = 'retention'
                report.counts['archived'] = retention.maintain(config, now, users=report.retention_users)
    except Exception as exc:
        report.fatal = True
        reason = classify(exc, attempt.stage, None)
        report.causes[reason] += 1
        attempt.record(reason, exc, result='failed')
        # O executor também registra a exceção. Não propagar SQL, parâmetros ou credenciais.
        raise RuntimeError('achievement_auto: ' + reason) from None
    finally:
        result = report.finish(recovery.until if recovery else 0)
        if attempt.stage != 'start':
            try:
                with transaction() as session:
                    row = session.get(Task, task.id)
                    row.progress_total, row.progress_current = result['found'], result['processed']
                    row.result = json.dumps(result)
                    failed = report.fatal or report.offline or report.failures or report.postponed
                    row.status = 'failed' if failed else 'completed'
                    row.completed_at = agora_utc()
            except Exception as exc:
                attempt.stage = 'report'
                reason = classify(exc, attempt.stage, None)
                attempt.record(reason, exc, result='failed')
                raise RuntimeError('achievement_auto: ' + reason) from None
    return report.counts


def _process_profiles(api, config, users, report, retry, resume, now, recovery):
    counts = report.counts
    from .definitions import number
    metadata.expire(now)
    with Session(extensions.db.engine) as read:
        uid = UserProfile.media_user_id
        recent = select(XPEvent.id).where(
            XPEvent.media_user_id == uid, XPEvent.event_type == 'play',
            (State.through.is_(None)) | (XPEvent.created_at >= State.through)).exists()
        last = select(func.max(Play.started)).where(Play.media_user_id == uid).scalar_subquery()
        rows = read.execute(select(uid, UserProfile.username, recent, last, State.checked_at,
            State.reviewed_at, State.through, State.policy_hash, UserProfile.status, State.server_key,
            UserProfile.media_server_type).outerjoin(State, State.media_user_id == uid)
            .order_by(recent.desc(), State.through, uid))
        profiles = {row[0]: (row[1], row) for row in rows}
    for user in users:
        if isinstance(user, dict):
            uid = normalize_user_id(user.get('id'))
            if uid and user.get('username'):
                profiles.setdefault(uid, (user['username'], None))
    admin = normalize_user_id(config.get('ADMIN_USER_ID'))
    if admin and config.get('ADMIN_USER'):
        profiles.setdefault(admin, (config['ADMIN_USER'], None))
    counts['found'] = len(profiles)
    delay = timedelta(minutes=number(config, 'IDLE_MINUTES', 360, low=30, high=1440))
    signature = policy(config)
    server = config.get('MEDIA_SERVER_TYPE', 'plex').lower()
    queue = []
    shared = {}
    idle = set()

    def process(uid, name, local, previous=None):
        if recovery.blocked and not local:
            report.failure(uid, 'deferred')
            return
        shared['attempt'] = attempt = Attempt(report.job, uid, 2 if previous else 1)
        if previous:
            counts['retries'] += 1
        try:
            result = sync(api, uid, name, config, now, stats=counts, local=local, shared=shared)
        except Exception as exc:
            category, repeat = recovery.decide(exc, attempt, report.causes)
            if repeat:
                # Uma sessão sem conta continua relevante mesmo que a segunda
                # leitura não a traga mais.
                report.pending(attempt)
                if attempt.stage == 'activity':
                    # Uma única renovação global antes de consultar as demais contas.
                    shared.pop('activity', None)
                    process(uid, name, local, repeat)
                else:
                    queue.append((uid, name, local, repeat))
                return
            report.failure(uid, category)
        else:
            if not local:
                recovery.streak = 0
                if result is not None and attempt.activity:
                    report.remote_success = True
                    if not attempt.activity.pending:
                        report.retention_users.add(uid)
            elif result is not None:
                idle.add(uid)
            counts['excluded' if result is None else 'changed' if result else 'unchanged'] += 1
            if previous and result is not None:
                counts['recovered'] += 1
                reason, attempt.provider, attempt.stage, attempt.page = previous
                attempt.record(reason, result='recovered')
        report.pending(attempt)

    for uid, (name, info) in profiles.items():
        if uid in SYSTEM_IDS or not name:
            counts['excluded'] += 1
            continue
        local = False
        if info:
            _, _, recent, latest, checked, reviewed, through, fingerprint, status, key, kind = info
            if status != 'active' or key and key != server_key(config) or kind and kind.lower() != server:
                counts['excluded'] += 1
                continue
            if (not resume and not recent and digest(uid) not in retry and signature == fingerprint
                    and checked and through == checked and timedelta() < now-checked < delay
                    and now-reviewed < DAY and (not latest or latest < epoch(now-2*DAY))):
                # Uma virada de dia ainda exige atualizar a projeção local.
                if seasons.local(checked).date() == seasons.local(now).date():
                    idle.add(uid)
                    counts['inactive'] += 1
                    continue
                local = True
        process(uid, name, local)
    for item in queue:
        process(*item)

    # Contas em frequência reduzida podem ter sessões no snapshot atual.
    if not idle or recovery.blocked:
        return
    by_owner = shared.get('activity', {})
    if not report.remote_success:
        if (report.failures or report.postponed or
                not number(config, 'RETENTION_DAYS', 0, low=0, high=36500)):
            return
        # Sem histórico a consultar, ainda é possível compactar o próximo
        # bloco de 200 registros se a atividade global puder ser conferida.
        by_owner = _idle_activity(api, config, report, recovery)
        if by_owner is None:
            return
    for uid in (idle | {None}).intersection(by_owner):
        activity = Activity()
        for item in by_owner[uid]:
            activity.observe(item, anonymous=uid is None)
        report.pending(Attempt(report.job, uid or '', activity=activity))
    report.retention_users.update(idle.difference(by_owner))


def _idle_activity(api, config, report, recovery):
    for number in (1, 2):
        attempt = Attempt(report.job, '', number, stage='activity', provider='tautulli')
        try:
            provider, source, _, _ = select_source(api, config)
            if source != 'tautulli' or not hasattr(type(provider), 'xp_activity'):
                return {}
            report.counts['queries'] += 1
            grouped = index_activity(provider.xp_activity())
        except Exception as exc:
            _, repeat = recovery.decide(exc, attempt, report.causes)
            if not repeat:
                return None
            report.counts['retries'] += 1
            reason = repeat[0]
        else:
            if number == 2:
                report.counts['recovered'] += 1
                attempt.record(reason, result='recovered')
            return grouped
