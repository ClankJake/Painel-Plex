"""Extrato pessoal e administração de XP."""
import json
import uuid
from flask import Blueprint, request, jsonify, abort
from flask_login import current_user, login_required
from flask_babel import gettext as _
from sqlalchemy import select, func, case

from ..auth import admin_required
from ... import extensions
from ...extensions import db
from ...config import load_or_create_config
from ...models import Task, UserProfile as P, XPAccount, XPSeason, XPEvent as E, XPResult, agora_utc
from ...services import audit
from ...services.xp import UNIT, maintenance, seasons
from ...services.tautulli.stats_handler import get_level_info, normalize_level_table
from ...xp_settings import levels, clean

xp_bp = Blueprint('xp', __name__)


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
    return jsonify(success=True, users=[dict(id=p.media_user_id, username=p.username,
        synced=iso(a.synced_at) if a else None, failure=a.failure if a else None,
        xp=p.lifetime_xp) for p,a in rows[:25]], more=len(rows)>25,
        active=active.id if active else 0, task=dict(status=task.status, done=task.progress_current,
        total=task.progress_total, result=json.loads(task.result or '{}')) if task else None)


@xp_bp.post('/impact')
@login_required
@admin_required
def impact():
    data = request.get_json()
    try:
        table = levels(data['levels'])
        if not table:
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
        if action in ('sync', 'preview', 'recalculate', 'close'):
            expected = data.get('expected')
            if action == 'close' and type(expected) is not int:
                raise ValueError
            task = extensions.data_manager.create_task('xp', dict(action=action, user=uid, expected=expected))
            audit.registar('xp.' + action, 'task', task['id'], {'user': uid})
            return jsonify(success=True, task=task['id'], message=_('Tarefa agendada.')), 202
    except (ValueError, TypeError):
        pass
    return jsonify(success=False, message=_('Confira o usuário, o saldo e a justificativa.')), 400
