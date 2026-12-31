"""Catálogo, extrato e administração da loja."""
import json
import re
from decimal import Decimal
from datetime import date, timedelta

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import case, func, select

from ...extensions import db
from ...xp_settings import DEFAULTS
from ...models import AuditLog, Coupon, RewardRedemption as R, StoreEntry, UserProfile, agora_utc
from ...services.xp import seasons, store, store_jobs, store_evidence
from ...utils.identity import normalize_user_id
from ..auth import admin_required
from .decorators import validate_json
from .schemas import RedeemSchema, RewardItemSchema, StoreOpeningSchema, StoreActionSchema
from .xp import exact, iso, page, private

store_bp = Blueprint('xp_store', __name__)
store_bp.after_request(private)


@store_bp.before_request
def origin():
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and (
            request.headers.get('Sec-Fetch-Site') == 'cross-site' or not request.is_json):
        abort(403)


@store_bp.errorhandler(store.StoreError)
def rejected(error):
    return jsonify(success=False, message=str(error), business=True), error.status


def uid():
    return normalize_user_id(current_user.id)


@store_bp.get('/xp/store')
@login_required
def catalog():
    data = store.catalog(uid())
    return jsonify(success=True, exact_balance=exact(int(data['balance_units'])), **data)


@store_bp.post('/xp/store/<int:item_id>/redeem')
@login_required
@validate_json(RedeemSchema)
def redeem(item_id, validated_data):
    key = request.headers.get('Idempotency-Key', '')
    if not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', key) or not 0 < item_id < 2**31:
        raise store.StoreError('Informe um item e uma Idempotency-Key válida.', 400)
    result = store.redeem_reward(uid(), item_id, key, validated_data.version)
    if result['status'] == 'refunded':
        return jsonify(success=False, message='Falha na entrega. Seu saldo foi devolvido.', **result), 422
    return jsonify(success=True, **result), 202 if result['status'] == 'processing' else 200


@store_bp.get('/xp/store/entries')
@login_required
def entries():
    rows = db.session.scalars(select(StoreEntry).where(StoreEntry.user_id == uid())
                              .order_by(StoreEntry.id.desc()).offset(page()).limit(26)).all()
    return jsonify(success=True, more=len(rows) > 25, totals=store.expenditure(db.session, uid()), rows=[
        dict(source=r.source, units=str(r.units), hundredths=r.hundredths, rate=r.rate,
             amount=exact(Decimal(r.units) + Decimal(r.hundredths) / 100),
             date=iso(r.created_at), event_id=r.event_id) for r in rows[:25]])


@store_bp.get('/admin/xp/store')
@login_required
@admin_required
def admin_items():
    return jsonify(success=True, items=[dict(store.snapshot(i), stock_used=i.stock_used)
                                        for i in db.session.scalars(store.items())])


@store_bp.post('/admin/xp/store')
@store_bp.put('/admin/xp/store/<int:item_id>')
@login_required
@admin_required
@validate_json(RewardItemSchema)
def edit(validated_data, item_id=None):
    if item_id is not None and not 0 < item_id < 2**31:
        abort(400)
    return jsonify(success=True, item=store.manage_item(item_id, validated_data.model_dump()))


@store_bp.delete('/admin/xp/store/<int:item_id>')
@login_required
@admin_required
def archive(item_id):
    if not 0 < item_id < 2**31:
        abort(400)
    store.manage_item(item_id, None)
    return jsonify(success=True)


def search_term():
    term = request.args.get('q', '').strip()
    if len(term) > 100:
        raise store.StoreError('Informe até 100 caracteres na busca.', 400)
    return term


def matching_users(term):
    return ((UserProfile.media_user_id == term) |
            UserProfile.username.icontains(term, autoescape=True) |
            UserProfile.name.icontains(term, autoescape=True))


@store_bp.get('/admin/xp/store/users')
@login_required
@admin_required
def suggest_users():
    term = search_term()
    if not term:
        return jsonify(success=True, users=[])
    uid, username = UserProfile.media_user_id, UserProfile.username
    priority = case((uid == term, 0), (func.lower(username) == term.lower(), 1),
                    (username.istartswith(term, autoescape=True), 2), else_=3)
    query = (select(uid, username, UserProfile.name).where(matching_users(term))
             .order_by(priority, func.lower(username), uid).limit(10))
    return jsonify(success=True, users=[dict(id=user_id, username=login, name=name)
                                        for user_id, login, name in db.session.execute(query)])


@store_bp.post('/admin/xp/store/credit')
@login_required
@admin_required
@validate_json(StoreOpeningSchema)
def opening(validated_data):
    store.initial_credit(**validated_data.model_dump())
    return jsonify(success=True)


def needs_attention():
    old = func.coalesce(R.recovery_started, R.created_at) < agora_utc() - timedelta(hours=1)
    return (R.review_reason.is_not(None) | R.status.in_(['failed', 'manual_review']) |
            (R.next_attempt.is_not(None) & old))


@store_bp.get('/admin/xp/store/attention')
@login_required
@admin_required
def attention():
    return jsonify(success=True, count=db.session.scalar(select(func.count(R.id)).where(needs_attention())))


def filters():
    conditions = []
    if user := request.args.get('user'):
        conditions.append(R.user_id == user)
    elif term := search_term():
        conditions.append(R.user_id.in_(select(UserProfile.media_user_id).where(matching_users(term))))
    if kind := request.args.get('type'):
        conditions.append(R.reward_type == kind)
    if request.args.get('attention') == '1':
        conditions.append(needs_attention())
    if status := request.args.get('status'):
        conditions.append(R.status == status)
    try:
        if item := request.args.get('item'):
            if not 0 < int(item) < 2**31:
                raise ValueError
            conditions.append(R.reward_item_id == int(item))
        if start := request.args.get('start'):
            conditions.append(R.created_at >= seasons.midnight(date.fromisoformat(start)))
        if end := request.args.get('end'):
            conditions.append(R.created_at < seasons.midnight(date.fromisoformat(end) + timedelta(days=1)))
    except (ValueError, OverflowError):
        raise store.StoreError('Filtro inválido.', 400)
    return conditions


def metrics(conditions):
    def total(predicate, amount=1):
        return func.coalesce(func.sum(case((predicate, amount), else_=0)), 0)

    delivered = R.status.in_(['completed', 'expired'])
    expired = (R.status == 'expired') | ((R.status == 'completed') & (R.expires_at <= agora_utc()) &
                                         (func.coalesce(Coupon.use_count, 0) == 0))
    query = select(func.count().label('total'), total(delivered, R.cost_xp).label('spent'),
                   total(R.status == 'refunded', R.cost_xp).label('refunded'),
                   func.coalesce(func.sum(R.cost_xp), 0).label('debited'),
                   total(R.status.in_((*store.WAITING, 'failed')), R.cost_xp).label('reserved'),
                   total(R.status == 'closed').label('closed'),
                   total(delivered).label('delivered'), total(expired).label('expired'),
                   total(delivered, R.days).label('days'),
                   total((R.reward_type == 'extra_screen_temp') & (R.expires_at > agora_utc()) &
                         (R.status == 'completed')).label('screens'),
                   func.count(R.coupon_id).label('coupons'), total(Coupon.use_count > 0).label('used'),
                   total(R.status.in_(['pending', 'processing'])).label('pending'),
                   total(delivered & R.next_attempt.is_not(None)).label('sync'),
                   total(R.review_reason.is_not(None) | (R.status == 'manual_review')).label('review'),
                   total((R.status == 'failed') | ((R.status == 'refunded') &
                         R.delivered_at.is_(None))).label('failed')
                   ).outerjoin(Coupon, Coupon.id == R.coupon_id).where(*conditions)
    result = dict(db.session.execute(query).mappings().one())
    result['net'] = result['debited'] - result['refunded'] - result['reserved']
    top = select(func.max(R.id).label('rid'), func.count().label('amount')).where(*conditions, delivered).group_by(
        R.reward_item_id).order_by(func.count().desc(), R.reward_item_id).limit(5).subquery()
    result['popular'] = [dict(name=(snapshot or {}).get('name') or 'Recompensa anterior', count=n) for snapshot, n in db.session.execute(
        select(R.snapshot, top.c.amount).join(top, top.c.rid == R.id).order_by(top.c.amount.desc(), R.id))]
    return result


def describe(row, coupon, name, admin):
    snapshot = row.snapshot or {}
    payload = {key: value for key, value in (snapshot.get('payload') or {}).items()
               if key in ('percent', 'validity_days', 'days', 'hours') and type(value) is int}
    data = dict(id=row.id, name=snapshot.get('name') or 'Recompensa anterior', cost_xp=row.cost_xp, type=row.reward_type,
                payload=payload, status=row.status, date=iso(row.created_at),
                expires_at=iso(row.expires_at), used=bool(coupon and coupon.use_count),
                delivered_at=iso(row.delivered_at), refunded_at=iso(row.reverted_at) if row.status == 'refunded' else None,
                pending=row.next_attempt is not None, review=bool(row.review_reason))
    data['partial'] = bool(row.status == 'manual_review' and
                           row.redemption_details.get('change', {}).get('result') == 'partial')
    if not admin and row.status == 'completed' and not data['used'] and row.expires_at and row.expires_at <= agora_utc():
        data['status'] = 'expired'
    if admin:
        data['stale'] = bool((row.next_attempt or row.review_reason)
                             and (row.recovery_started or row.created_at) < agora_utc()-timedelta(days=1))
        data['snapshot'] = {key: snapshot.get(key) for key in store.FIELDS}
        data['snapshot']['payload'] = payload
        data['snapshot']['conditions'] = {k: v for k, v in (snapshot.get('conditions') or {}).items()
                                          if k in DEFAULTS and k.startswith('XP_STORE_') and type(v) in (int, bool)}
        data.update(user_id=row.user_id, username=name, attempts=row.attempts, revision=row.revision,
                    last_attempt=iso(row.last_attempt), next_attempt=iso(row.next_attempt),
                    last_error=row.last_error, review_reason=row.review_reason, resolved_by=row.resolved_by,
                    old=bool((row.next_attempt or row.review_reason) and
                             (row.recovery_started or row.created_at) < agora_utc()-timedelta(hours=1)))
    elif coupon and coupon.owner_id == uid() and row.status != 'refunded':
        data.update(code=coupon.code)
    return data


def records():
    return select(R, Coupon, UserProfile.username).outerjoin(Coupon, Coupon.id == R.coupon_id).outerjoin(
        UserProfile, UserProfile.media_user_id == R.user_id)


def history(admin=False):
    conditions = filters() if admin else [R.user_id == uid()]
    if not admin and (state := request.args.get('status')):
        expired = (R.status == 'completed') & R.expires_at.is_not(None) & (R.expires_at <= agora_utc()) & (
            func.coalesce(Coupon.use_count, 0) == 0)
        if state == 'expired':
            conditions.append((R.status == state) | expired)
        elif state == 'completed':
            conditions.append((R.status == state) & ~expired)
        else:
            conditions.append(R.status == state)
    query = records().where(*conditions).order_by(R.id.desc())
    rows = db.session.execute(query.offset(page()).limit(26)).all()
    return jsonify(success=True, rows=[describe(*record, admin) for record in rows[:25]],
                   more=len(rows) > 25, metrics=metrics(conditions) if admin else None)


@store_bp.get('/xp/store/pending')
@login_required
def pending():
    return jsonify(success=True, rows=store.pending_operations(db.session, uid()))


@store_bp.get('/xp/store/status')
@login_required
def status():
    key = request.headers.get('Idempotency-Key', '')
    if not re.fullmatch(r'[A-Za-z0-9._:-]{1,128}', key):
        raise store.StoreError('Informe uma Idempotency-Key válida.', 400)
    record = db.session.execute(records().where(R.user_id == uid(), R.idempotency_key == key)).one_or_none()
    if not record:
        return jsonify(success=True, found=False)
    return jsonify(success=True, found=True, row=describe(*record, False))


@store_bp.get('/xp/store/redemptions/<int:rid>')
@login_required
def own_status(rid):
    if not 0 < rid < 2**31:
        abort(404)
    record = db.session.execute(records().where(R.user_id == uid(), R.id == rid)).one_or_none()
    if not record:
        abort(404)
    return jsonify(success=True, found=True, row=describe(*record, False))


SENSITIVE = re.compile(r'(?i)://|www\.|XP[0-9a-f]{32}|token|senha|password|bearer|secret|api.key|[a-z0-9_-]{40,}')


def timeline_event(a):
    event = dict(action=a.acao, date=iso(a.timestamp), actor=a.ator_id)
    if a.acao == 'loja.intervencao':
        try:
            fields = json.loads(a.detalhes or '{}')
        except ValueError:
            return event
        if isinstance(fields, dict):
            reason = fields.get('justificativa')
            if isinstance(reason, str) and not SENSITIVE.search(reason):
                event.update(operation=fields.get('operacao'), reason=reason[:240])
    return event


@store_bp.get('/admin/xp/store/redemptions/<int:rid>')
@login_required
@admin_required
def details(rid):
    if not 0 < rid < 2**31:
        abort(404)
    record = db.session.execute(records().where(R.id == rid)).one_or_none()
    if not record:
        abort(404)
    row, coupon, name = record
    data = describe(row, coupon, name, True)
    data['evidence'] = store_evidence.report(db.session, row)
    data['actions'] = store_jobs.actions(row)
    facts = data['evidence']
    if row.status == 'manual_review':
        facts['has_delivery'] = store_evidence.has_delivery(row.redemption_details)
        facts['can_investigate'] = store_jobs.exceptional(row.redemption_details)
        if not store.valid_reservation(db.session, row, lock=False):
            data['actions'] = [a for a in data['actions'] if a not in store_jobs.CLOSING]
        if facts.get('renewal') == 'partial':
            data['partial'] = True
            data['actions'] = [a for a in data['actions'] if a in ('record', 'exception')]
        # Mostre somente decisões aplicáveis. O serviço repete as verificações sob trava.
        if row.reward_type == 'extra_screen_temp':
            if not facts.get('base') or not data['payload'].get('hours') or facts.get('blocked'):
                data['actions'] = [a for a in data['actions'] if a != 'apply']
            if not facts['records'] and facts['uncertain']:
                data['actions'] = [a for a in data['actions'] if a != 'refund']
                if facts.get('original') and facts.get('base') != facts['original'].get('base'):
                    data['actions'] = [a for a in data['actions'] if a not in ('retry', 'resolve')]
        if row.reward_type == 'extra_days' and (
                facts.get('renewal') in ('included', 'partial') or facts.get('unblocked_at') or facts.get('reactivated')):
            data['actions'] = [a for a in data['actions'] if a != 'refund']
    if row.reward_type == 'discount_coupon':
        coupon_info = store.coupon_state(db.session, row, coupon)
        data.update(coupon_info)
        if not coupon_info['refundable'] and 'refund' in data['actions']:
            data['actions'].remove('refund')
    data['reason'] = store_evidence.MESSAGES.get(data['evidence']['reason_code'], data.get('review_reason'))
    data['timeline'] = [timeline_event(a)
                        for a in db.session.scalars(select(AuditLog).where(
                            AuditLog.alvo_tipo == 'resgate', AuditLog.alvo_id == str(rid),
                            AuditLog.acao.startswith('loja.')).order_by(AuditLog.id))]
    data['entries'] = [dict(id=e.id, date=iso(e.created_at), amount=exact(e.units), source=e.source)
                       for e in db.session.scalars(select(StoreEntry).where(
                           StoreEntry.user_id == row.user_id, StoreEntry.event_id.in_(
                               [f'redeem:{rid}', f'refund:{rid}'])).order_by(StoreEntry.id))]
    return jsonify(success=True, row=data)


@store_bp.post('/admin/xp/store/redemptions/<int:rid>/actions')
@login_required
@admin_required
@validate_json(StoreActionSchema)
def intervene(rid, validated_data):
    if not 0 < rid < 2**31:
        abort(404)
    if SENSITIVE.search(validated_data.reason + ' ' + validated_data.reference):
        raise store.StoreError('Remova códigos, endereços e credenciais da justificativa.', 400)
    store_jobs.intervene(rid, uid(), **validated_data.model_dump())
    return jsonify(success=True)


@store_bp.get('/xp/store/redemptions')
@login_required
def personal_history():
    return history()


@store_bp.get('/admin/xp/store/redemptions')
@login_required
@admin_required
def all_history():
    return history(admin=True)
