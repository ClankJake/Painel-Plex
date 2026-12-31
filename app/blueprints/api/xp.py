"""Extrato pessoal e administração de XP."""
import hmac
import json
import uuid
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from babel.numbers import format_decimal
from flask_babel import get_locale
from flask import Blueprint, request, jsonify, abort, current_app, url_for, make_response
from flask_login import current_user, login_required
from flask_babel import gettext as _
from sqlalchemy import select, func, case

from ..auth import admin_required
from ...utils.identity import normalize_user_id
from ... import extensions
from ...extensions import db
from ...config import load_or_create_config
from ...models import Task, UserProfile as P, XPAccount, XPSeason, XPClosingSync as Pending, XPEvent as E, XPResult, agora_utc
from ...services import audit
from ...services.xp import UNIT, maintenance, missions, seasons
from ...services.tautulli.stats_handler import get_level_info, normalize_level_table
from ...xp_settings import levels, clean

xp_bp = Blueprint('xp', __name__)


@xp_bp.before_request
def same_origin():
    if request.method == 'POST' and (not request.is_json or request.headers.get('Sec-Fetch-Site') == 'cross-site'):
        abort(403)


@xp_bp.after_request
def private(response):
    response.headers['Cache-Control'] = 'private, no-store'
    return response


def target():
    uid = request.args.get('user') or str(current_user.id)
    if uid != str(current_user.id) and not current_user.is_admin():
        abort(403)
    return uid


def iso(value):
    return value.isoformat() + 'Z' if value else None


def page():
    n = request.args.get('page', 1, type=int)
    if not 1 <= n <= 1000000:
        abort(400)
    return (n-1)*25


@xp_bp.get('/maintenance')
@login_required
@admin_required
def status():
    task = db.session.scalar(select(Task).where(Task.name == 'xp').order_by(Task.created_at.desc()).limit(1))
    active = seasons.current()
    rows = db.session.execute(select(P, XPAccount).outerjoin(XPAccount)
                              .order_by(P.username).offset(page()).limit(26)).all()
    pending = select(Pending.season_id, func.count().label('amount'),
                     func.count(Pending.failure).label('errors')).group_by(Pending.season_id).subquery()
    checks = db.session.execute(select(XPSeason, pending.c.amount, pending.c.errors)
        .outerjoin(pending, pending.c.season_id == XPSeason.id)
        .where(XPSeason.status == 'closing').order_by(XPSeason.end_date))
    closing = [dict(id=x.id, name=x.name, end=iso(x.end_date), due=iso(x.final_sync_at),
                    pending=n or 0, failed=errors or 0) for x, n, errors in checks]
    return jsonify(success=True, closing=closing, users=[dict(id=p.media_user_id, username=p.username,
        synced=iso(a.synced_at) if a else None, failure=a.failure if a else None,
        xp=p.lifetime_xp) for p,a in rows[:25]], more=len(rows)>25,
        active=active.id if active else 0, task=dict(status=task.status, done=task.progress_current,
        total=task.progress_total, result=json.loads(task.result or '{}')) if task else None)


@xp_bp.get('/libraries')
@login_required
@admin_required
def list_libraries():
    from ...services.xp.libraries import available
    try:
        rows = available()
    except Exception:
        rows = []
    return jsonify(success=True, rows=rows)


def season_filter():
    if not request.args.get('season'):
        return None
    sid = request.args.get('season', type=int)
    if sid is None or not 1 <= sid < 2**63:
        abort(400)
    return sid


@xp_bp.get('/closing/<int:sid>')
@login_required
@admin_required
def pending_sync(sid):
    if not 1 <= sid < 2**63:
        abort(400)
    rows = db.session.execute(select(Pending, P.username).join(P).where(Pending.season_id == sid)
                              .order_by(Pending.next_attempt, P.media_user_id).offset(page()).limit(26)).all()
    return jsonify(success=True, more=len(rows) > 25, rows=[
        dict(name=name, attempts=x.attempts, retry=iso(x.next_attempt), failure=x.failure)
        for x, name in rows[:25]])


@xp_bp.post('/impact')
@login_required
@admin_required
def impact():
    data = request.get_json()
    try:
        table = levels(data['levels'])
        if not table or type(data.get('seasonal',False)) is not bool or not str(data.get('xp')).isdigit():
            raise ValueError
        c = load_or_create_config()
        seasonal = data.get('seasonal') is True
        xp = P.xp if seasonal else P.lifetime_xp
        old = normalize_level_table((c.get('XP_SEASON_LEVEL_TABLE') if seasonal else None) or c.get('XP_LEVEL_TABLE'))
        def number(rows):
            return case(*[(xp >= l['threshold'], i+1) for i,l in reversed(list(enumerate(rows)))], else_=0)
        changed = db.session.scalar(select(func.count()).select_from(P).where(number(table) != number(old)))
        return jsonify(success=True, changed=changed, level=get_level_info(int(data['xp']), table))
    except (TypeError, KeyError, ValueError, OverflowError):
        return jsonify(success=False, message=_('Confira os níveis e o XP.')), 400


@xp_bp.post('/maintenance')
@login_required
@admin_required
def maintain():
    data = request.get_json()
    if not isinstance(data, dict) or data.get('confirm') is not True:
        return jsonify(success=False, message=_('Confirme a operação.')), 400
    action = data.get('action')
    uid = data.get('user') or None
    if not isinstance(data.get('user', ''), str) and data.get('user') is not None:
        abort(400)
    if uid and (not isinstance(uid, str) or not db.session.get(P, uid)):
        abort(404)
    try:
        if action == 'adjust':
            amount = data.get('amount')
            reason = clean(data.get('reason'), 300)
            if not uid or not reason or type(amount) is not int or not 0 < abs(amount) <= 1000000:
                raise ValueError
            token = uuid.UUID(str(data.get('token'))).hex
            if maintenance.adjust(uid, amount, reason, token, load_or_create_config()):
                audit.registar('xp.adjust', 'user', uid, {'amount': amount, 'event': token})
            return jsonify(success=True, message=_('Ajuste registrado.'))
        if action == 'finalize':
            sid, count = data.get('season'), data.get('pending')
            if (type(sid) is not int or sid < 1 or sid > 2**63-1 or type(count) is not int
                    or count < 0 or data.get('force') is not True):
                raise ValueError
            season = db.session.get(XPSeason, sid)
            if (not season or season.status != 'closing' or count != db.session.scalar(
                    select(func.count()).select_from(Pending).where(Pending.season_id == sid))):
                return jsonify(success=False, message=_('Atualize as pendências e confirme novamente.')), 409
            task = extensions.data_manager.create_task('xp', dict(action=action, season=sid, pending=count))
            audit.registar('xp.finalize', 'season', sid, {'pending': count, 'task': task['id']})
            return jsonify(success=True, task=task['id'], message=_('Tarefa agendada.')), 202
        if action in ('sync', 'preview', 'recalculate', 'close'):
            expected = data.get('expected') if action == 'close' else None
            if action == 'close' and (type(expected) is not int or expected < 0):
                raise ValueError
            task = extensions.data_manager.create_task('xp', dict(action=action, user=uid, expected=expected))
            audit.registar(f'xp.{action}', 'task', task['id'], {'user': uid})
            return jsonify(success=True, task=task['id'], message=_('Tarefa agendada.')), 202
    except (ValueError, TypeError):
        pass
    return jsonify(success=False, message=_('Confira o usuário, o saldo e a justificativa.')), 400


def integer(units):
    return int(units or 0) // UNIT


def exact(units):
    return format_decimal(Decimal(units or 0) / UNIT, '#,##0.00########', locale=str(get_locale()))


def balance(xp, rest):
    return dict(integer=xp, fraction=exact(rest), exact=exact(xp*UNIT+rest),
                missing=exact(UNIT-rest), units=str(xp*UNIT+rest))


def summary(uid):
    ranges = seasons.periods(agora_utc())
    sums = [func.sum(case(((E.occurred_at >= start) & (E.occurred_at < end), E.total_units), else_=0))
            for start, end in ranges.values()]
    totals = db.session.execute(select(*sums).where(
        E.media_user_id == uid, E.event_type != 'opening',
        E.occurred_at >= min(a for a, b in ranges.values()))).one()
    return dict(zip(ranges, map(integer, totals)))


def table(c, seasonal=False):
    return normalize_level_table((c.get('XP_SEASON_LEVEL_TABLE') if seasonal else None) or c.get('XP_LEVEL_TABLE'))


def board(period, historic=None):
    uid = P.media_user_id
    if historic:
        position = func.row_number().over(order_by=XPResult.position).label('position')
        return select(uid, P.username, position, XPResult.units, XPResult.level).join(
            XPResult, XPResult.media_user_id == uid).where(XPResult.season_id == historic,
                                                          seasons.public()).subquery()
    if period in ('season', 'lifetime'):
        xp, rest = (P.xp, XPAccount.remainder) if period == 'season' else (P.lifetime_xp, XPAccount.lifetime_remainder)
        units = xp * UNIT + func.coalesce(rest, 0)
        q = select(uid, P.username, P.lifetime_xp, units.label('units')).outerjoin(XPAccount).where(units > 0)
    else:
        ranges = seasons.periods(agora_utc())
        if period not in ranges:
            abort(400)
        start, end = ranges[period]
        totals = select(E.media_user_id, func.sum(E.total_units).label('total')).where(
            E.occurred_at >= start, E.occurred_at < end, E.event_type != 'opening'
        ).group_by(E.media_user_id).subquery()
        units = totals.c.total
        q = select(uid, P.username, P.lifetime_xp, units.label('units')).join(
            totals, totals.c.media_user_id == uid).where(units > 0)
    return q.add_columns(func.row_number().over(order_by=(units.desc(), uid)).label('position')).where(
        seasons.public()).subquery()


@xp_bp.get('/progress')
@login_required
def progress():
    c = load_or_create_config()
    uid = target()
    profile = db.session.get(P, uid)
    if not c.get('XP_ENABLED', True) or not profile:
        return jsonify(success=True, enabled=False)
    state = db.session.get(XPAccount, uid)
    active = seasons.info(c, seasons.current())
    if active:
        b = board('season')
        active.update(balance=balance(profile.xp, state.remainder if state else 0), level=get_level_info(profile.xp, table(c, True)), levels=table(c, True),
                      position=db.session.scalar(select(b.c.position).where(b.c.media_user_id == uid)))
    from ...models import RewardRedemption
    store_available = uid == str(current_user.id) and (c.get('XP_STORE_ENABLED', False) or
        db.session.scalar(select(RewardRedemption.id).where(RewardRedemption.user_id == uid).limit(1)) is not None)
    return jsonify(success=True, enabled=True, store_available=store_available,
                   balance=balance(profile.lifetime_xp, state.lifetime_remainder if state else 0), level=get_level_info(profile.lifetime_xp, table(c)),
                   missions=missions.current(db.session, uid, c, agora_utc()),
                   levels=table(c), season=active, summary=summary(uid),
                   synced=iso(state.synced_at) if state else None,
                   estimated=bool(state and state.source in ('plex', 'jellyfin')))


def _ranking_avatars(rows, config):
    """Uma consulta ao catálogo em cache por página, sem publicar URLs ou IDs."""
    ids = {r.media_user_id for r in rows if '@' not in r.username and r.username != r.media_user_id}
    if not ids or not extensions.media_server:
        return {}
    server = extensions.media_server
    try:
        thumbs = {uid: u.get('thumb') for u in server.get_all_users() or []
                  if (uid := normalize_user_id(u.get('id'))) in ids}
    except Exception:
        current_app.logger.debug('Catálogo de avatares indisponível no ranking de XP.')
        return {}

    owner = normalize_user_id(config.get('ADMIN_USER_ID'))
    if owner in ids and not thumbs.get(owner):
        try:
            thumbs[owner] = getattr(server.get_owner_account(), 'thumb', None)
        except Exception:
            current_app.logger.debug('Avatar do administrador indisponível.')

    # O parâmetro source do proxy é base64 reversível. Guardamos as fontes
    # apenas no servidor, em uma entrada compartilhada pelos workers.
    sources = []
    for uid, thumb in sorted(thumbs.items()):
        if not thumb:
            continue
        try:
            url = urlsplit(server.thumb_para_interface(thumb) or '')
            if url.path != url_for('image.proxy_image') or (url.netloc and url.netloc != request.host):
                continue
            source = parse_qs(url.query).get('source', [None])[0]
            if source:
                sources.append((uid, source))
        except (TypeError, ValueError, AttributeError):
            continue
    if not sources:
        return {}
    secret = current_app.secret_key
    key = hmac.digest(secret.encode() if isinstance(secret, str) else secret,
                      b'xp:avatars:' + json.dumps(sources).encode(), 'sha256').hex()
    extensions.cache.set('xp:avatars:' + key, sources, timeout=900)
    return {uid: url_for('xp.avatar', key=key, slot=n) for n, (uid, _) in enumerate(sources)}


@xp_bp.get('/avatar/<key>/<int:slot>')
@extensions.limiter.exempt
@login_required
def avatar(key, slot):
    from ..image import serve_image
    sources = extensions.cache.get('xp:avatars:' + key) if len(key) == 64 else None
    if not sources or slot >= len(sources) or not load_or_create_config().get('XP_ENABLED', True):
        abort(404)
    uid, source = sources[slot]
    # O participante pode ter ativado o modo fantasma depois de abrir o ranking.
    if not db.session.scalar(select(P.media_user_id).where(P.media_user_id == uid, seasons.public())):
        abort(404)
    response = make_response(serve_image(source))
    # O proxy comum usa redirecionamentos para imagens de erro. Aqui o
    # navegador deve manter a inicial em caso de falha.
    if response.status_code != 200 or response.mimetype not in (
            'image/jpeg', 'image/png', 'image/webp', 'image/gif', 'image/avif'):
        response.close()
        abort(404)
    return response


@xp_bp.get('/ranking')
@login_required
def ranking():
    c = load_or_create_config()
    period = request.args.get('period', 'lifetime')
    historic = season_filter()
    if not c.get('XP_ENABLED', True) or (period == 'season' and not historic and not seasons.bounds(c, agora_utc())):
        abort(404)
    b = board(period, historic)
    rows = db.session.execute(select(b).order_by(b.c.position).offset(page()).limit(26)).all()
    avatars = _ranking_avatars(rows[:25], c)
    levels = table(c, period == 'season')
    results = []
    for row in rows[:25]:
        xp = integer(row.units)
        level = row.level if historic else get_level_info(xp if period == 'season' else row.lifetime_xp, levels)
        name = row.username if '@' not in row.username and row.username != row.media_user_id else _('Participante')
        results.append(dict(name=name, avatar=name[:1].upper(), thumb=avatars.get(row.media_user_id),
                            position=row.position, xp=xp,
                            level=level['level_number'], icon=level['level_icon'], level_name=level['level_name'],
                            mine=row.media_user_id == str(current_user.id)))
    return jsonify(success=True, rows=results, more=len(rows)>25)


@xp_bp.get('/seasons')
@login_required
def archive():
    # O resultado de auditoria fica congelado. A lista pública acompanha
    # mudanças de privacidade sem redistribuir recompensas.
    visible = select(func.count()).select_from(XPResult).join(
        P, P.media_user_id == XPResult.media_user_id).where(
        XPResult.season_id == XPSeason.id, seasons.public()).correlate(XPSeason).scalar_subquery()
    rows = db.session.execute(select(XPSeason, visible).where(XPSeason.status == 'closed')
                              .order_by(XPSeason.end_date.desc()).offset(page()).limit(26)).all()
    return jsonify(success=True, more=len(rows)>25, rows=[
        dict(id=x.id, name=x.name, start=iso(x.start_date), end=iso(x.end_date),
             closed=iso(x.closed_at), participants=n, forced_pending=x.forced_pending) for x, n in rows[:25]])


def statement(uid):
    from datetime import date, timedelta
    q = select(E, XPSeason.name).outerjoin(XPSeason, XPSeason.id == E.season_id).where(E.media_user_id == uid)
    args = request.args
    if args.get('type'):
        q = q.where(E.event_type == args['type'])
    if args.get('source'):
        q = q.where(E.source == args['source'])
    if args.get('limited') == '1':
        q = q.where(E.details['limit'].as_boolean().is_(True))
    if args.get('bonus') == '1':
        q = q.where(E.bonus_units > 0)
    if sid := season_filter():
        q = q.where(E.season_id == sid)
    try:
        if args.get('start'):
            q = q.where(E.occurred_at >= seasons.midnight(date.fromisoformat(args['start'])))
        if args.get('end'):
            q = q.where(E.occurred_at < seasons.midnight(date.fromisoformat(args['end']) + timedelta(days=1)))
    except (ValueError, OverflowError):
        abort(400)
    return q.order_by(E.occurred_at.desc(), E.id.desc())


def labels():
    return dict(completion_bonus=_('Conclusão'), first_play_bonus=_('Primeira reprodução'),
                  season_completion_bonus=_('Temporada completa'), series_completion_bonus=_('Série completa'),
                  achievement_bonus=_('Conquista'), mission_bonus=_('Missão'), streak_bonus=_('Sequência'), administrative_adjustment=_('Ajuste'))


def composition(e):
    parts = (e.details or {}).get('components')
    if parts is None:
        return _('Bônus antigo sem detalhamento') if e.bonus_units else ''
    return ' · '.join(f'{name} {integer(parts[key])} XP' for key, name in labels().items() if parts.get(key))


def breakdown(e):
    # Só os campos de apresentação podem sair do servidor.
    d = e.details or {}
    media = {'movie': _('Filme'), 'episode': _('Episódio')}
    yield _('Fonte'), e.source
    if e.media_type:
        yield _('Tipo de mídia'), media.get(e.media_type, e.media_type)
    library = (d.get('library') or {}).get('name')
    if library:
        yield _('Biblioteca'), library
    if e.event_type in ('play', 'ignored'):
        def duration(t):
            h, rest = divmod(t, 3600)
            m, sec = divmod(rest, 60)
            return f'{h:02}:{m:02}:{sec:02}'
        original = d.get('original_seconds')
        if original is not None:
            yield _('Duração original'), duration(original)
        yield _('Tempo estimado') if e.estimated else _('Tempo contabilizado'), duration(e.watch_seconds)
        if original and original > e.watch_seconds:
            yield _('Tempo desconsiderado'), duration(original - e.watch_seconds)
        if d.get('overlap_seconds'):
            yield _('Sobreposição tolerada') if d.get('tolerated') else _('Sobreposição'), duration(d['overlap_seconds'])
            if 'deducted_seconds' in d:
                yield _('Desconto por sobreposição'), duration(d['deducted_seconds'])
        if e.event_type == 'play':
            yield _('XP base'), exact(e.base_units)
    parts = d.get('components')
    if parts is None and e.bonus_units:
        yield _('Bônus antigo sem detalhamento'), exact(e.bonus_units)
    for key, label in labels().items():
        if (parts or {}).get(key):
            yield label, exact(parts[key]) + ' XP'
    if d.get('limit'):
        yield _('XP limitado pelas proteções'), exact(d['limited_units']) if 'limited_units' in d else '—'
    if e.reason and e.event_type != 'ignored':
        yield _('Motivo'), e.reason
    yield _('XP detalhado'), exact(e.total_units)
    yield _('Unidades internas'), str(e.total_units)


def event(row):
    e, name = row
    reasons = dict(removed=_('Conteúdo removido do Plex'), library_unknown=_('Biblioteca não identificada'), library=_('Biblioteca excluída'), user=_('Usuário excluído'), trial=_('Conta de teste'),
                   admin=_('Administrador'), minimum=_('Abaixo do mínimo'), empty=_('Sem tempo assistido'),
                   rewatch=_('Reprodução repetida'), overlap=_('Sessão sobreposta'))
    reason = reasons.get(e.reason, e.reason) if e.event_type == 'ignored' else e.reason
    return dict(date=iso(e.occurred_at), type=e.event_type, title=e.title or '', seconds=e.watch_seconds,
                base=integer(e.base_units), bonus=integer(e.bonus_units), total=integer(e.total_units),
                season=name, reason=reason or '', estimated=e.estimated,
                flag=(e.details or {}).get('flag') if current_user.is_admin() else None,
                composition=composition(e), exact=exact(e.total_units), units=str(e.total_units),
                base_exact=exact(e.base_units), bonus_exact=exact(e.bonus_units), source=e.source,
                breakdown=list(breakdown(e)))


@xp_bp.get('/events')
@login_required
def events():
    uid = target()
    rows = db.session.execute(statement(uid).offset(page()).limit(26)).all()
    items = []
    for row in rows[:25]:
        item = event(row)
        if item['type'] == 'achievement':
            item['category'] = (row[0].details or {}).get('achievement', '').rpartition('_')[0]
        items.append(item)
    return jsonify(success=True, rows=items, summary=summary(uid), more=len(rows)>25)


@xp_bp.get('/events.csv')
@login_required
@admin_required
def export():
    import csv
    import io
    from flask import Response, stream_with_context

    uid = target()
    q = statement(uid)
    audit.registar('xp.export', 'user', uid)

    def stream():
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(['UTC', _('Atividade'), _('Conteúdo'), _('Segundos'), 'XP', _('Bônus'), _('Total'),
                         _('Temporada'), _('Motivo'), _('Estimativa'), _('Sinalização'), _('Composição'),
                         _('XP detalhado'), _('Unidades internas'), _('XP base detalhado'),
                         _('Bônus detalhado'), _('Fonte'), _('Detalhes')])
        yield '\ufeff' + buf.getvalue()
        for row in db.session.execute(q.execution_options(yield_per=250)):
            buf.seek(0)
            buf.truncate()
            values = event(row)
            values['breakdown'] = ' · '.join(f'{k} {v}' for k, v in values['breakdown'])
            writer.writerow(["'" + v if isinstance(v, str) and v.lstrip().startswith(('=', '+', '-', '@')) else v
                             for v in values.values()])
            yield buf.getvalue()
    return Response(stream_with_context(stream()), mimetype='text/csv',
                    headers={'Content-Disposition': 'attachment; filename=extrato-xp.csv'})


@xp_bp.get('/deliveries')
@login_required
@admin_required
def deliveries():
    from ...models import XPDelivery as D
    q = select(D, P.username).join(P).where(D.status != 'sent')
    records = db.session.execute(q.order_by(
        case((D.status.in_(['failed','uncertain']), 0), else_=1), D.last_attempt.desc(), D.id
    ).offset(page()).limit(26)).all()
    return jsonify(success=True, more=len(records)>25, rows=[
        dict(id=d.id, username=name, kind=d.kind, channel=d.channel, state=d.status,
             attempts=d.attempts, last=iso(d.last_attempt), next=iso(d.next_attempt))
        for d, name in records[:25]])


@xp_bp.post('/deliveries')
@login_required
@admin_required
def review_delivery():
    from ...models import XPDelivery as D
    from ...services.xp import ledger, notices
    data = request.get_json()
    if (not isinstance(data, dict) or data.get('confirm') is not True or
            not isinstance(data.get('id'), str) or len(data['id']) != 64 or
            data.get('action') not in ('retry', 'cancel')):
        abort(400)
    action = data['action']
    with ledger.transaction() as s:
        d = s.get(D, data['id'])
        if not d:
            abort(404)
        if action == 'retry' and d.status == 'failed' and d.message and load_or_create_config().get('XP_ENABLED', True):
            d.status, d.next_attempt = 'manual', agora_utc()
        elif action == 'cancel' and d.status in ('pending', 'manual', 'failed', 'retry'):
            d.status, d.message, d.next_attempt = 'cancelled', None, None
        else:
            abort(409)
        notices.summarize(s, d.task_id)
    audit.registar('xp.retry' if action == 'retry' else 'xp.cancel', 'delivery', d.id, dict(channel=d.channel))
    return jsonify(success=True)


@xp_bp.get('/monitor')
@login_required
@admin_required
def monitor():
    from ...services.xp.monitor import overview
    c = load_or_create_config()
    result = overview(c, request.args, page(), agora_utc(), table(c), table(c, True))
    for row in result['rows']:
        if row['counters']:
            row['counters']['xp'] = exact(row['counters'].pop('units', 0))
    return jsonify(result)
