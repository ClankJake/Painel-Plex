"""Catálogo, extrato e administração da loja."""
import re
from decimal import Decimal
from datetime import date, timedelta

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import case, func, select

from ...extensions import db
from ...models import Coupon, RewardRedemption as R, StoreEntry, UserProfile, agora_utc
from ...services.xp import seasons, store
from ...utils.identity import normalize_user_id
from ..auth import admin_required
from .decorators import validate_json
from .schemas import RedeemSchema, RewardItemSchema, StoreOpeningSchema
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
    return jsonify(success=False, message=str(error)), error.status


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
    return jsonify(success=True, more=len(rows) > 25, rows=[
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


def filters():
    conditions = []
    if user := request.args.get('user'):
        conditions.append(R.user_id == user)
    elif term := search_term():
        conditions.append(R.user_id.in_(select(UserProfile.media_user_id).where(matching_users(term))))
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
    query = select(func.count().label('total'), total(R.status.in_(store.COUNTED), R.cost_xp).label('spent'),
                   total(delivered, R.days).label('days'),
                   total((R.reward_type == 'extra_screen_temp') & (R.expires_at > agora_utc()) &
                         R.status.in_(['completed', 'processing'])).label('screens'),
                   func.count(R.coupon_id).label('coupons'), total(Coupon.use_count > 0).label('used'),
                   total(R.status.in_(['pending', 'processing']) | R.next_attempt.is_not(None)).label('pending'),
                   total(R.status.in_(['failed', 'refunded'])).label('failed')
                   ).outerjoin(Coupon, Coupon.id == R.coupon_id).where(*conditions)
    result = dict(db.session.execute(query).mappings().one())
    top = select(func.max(R.id), func.count()).where(*conditions, delivered).group_by(
        R.reward_item_id).order_by(func.count().desc(), R.reward_item_id).limit(5)
    result['popular'] = [dict(name=db.session.get(R, rid).snapshot['name'], count=n)
                         for rid, n in db.session.execute(top)]
    return result


def history(admin=False):
    conditions = filters() if admin else [R.user_id == uid()]
    query = select(R, Coupon, UserProfile.username).outerjoin(Coupon, Coupon.id == R.coupon_id).outerjoin(
        UserProfile, UserProfile.media_user_id == R.user_id).where(*conditions).order_by(R.id.desc())
    rows = db.session.execute(query.offset(page()).limit(26)).all()
    result = []
    for row, coupon, name in rows[:25]:
        data = dict(id=row.id, name=row.snapshot['name'], cost_xp=row.cost_xp, type=row.reward_type,
                    payload=row.snapshot['payload'], status=row.status, date=iso(row.created_at),
                    expires_at=iso(row.expires_at), used=bool(coupon and coupon.use_count),
                    pending=row.next_attempt is not None)
        if admin:
            data.update(user_id=row.user_id, username=name, snapshot=row.snapshot)
        elif coupon and coupon.owner_id == uid():
            data.update(code=coupon.code)
        result.append(data)
    return jsonify(success=True, rows=result, more=len(rows) > 25, metrics=metrics(conditions) if admin else None)


@store_bp.get('/xp/store/redemptions')
@login_required
def personal_history():
    return history()


@store_bp.get('/admin/xp/store/redemptions')
@login_required
@admin_required
def all_history():
    return history(admin=True)
