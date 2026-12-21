"""Central pessoal e operações administrativas de conquistas."""
import json
import re
import time
from datetime import datetime, timezone

from flask import Blueprint, abort, jsonify, render_template, request
from flask_babel import gettext as _
from flask_limiter.util import get_remote_address
from flask_login import current_user, login_required
from sqlalchemy import func, select

from ..auth import admin_required
from ...config import load_or_create_config
from ...extensions import db, limiter
from ...models import AchievementBlock, Task, XPEvent, UnlockedAchievement as Medal, UserProfile
from ...services.achievements import admin, hub
from ...services.achievements.definitions import definitions, server_key, tier_name, TIERS
from ...services.xp import ledger

achievements_bp = Blueprint('achievements', __name__)


@achievements_bp.app_template_filter('format_achievement')
def format_achievement(value):
    return hub.format_decimal(value)


@achievements_bp.after_request
def private(response):
    if response.status_code == 429 and limiter.current_limit:
        response.headers['Retry-After'] = str(max(1, limiter.current_limit.reset_at - int(time.time())))
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@achievements_bp.get('/mine')
@login_required
def mine():
    config = load_or_create_config()
    if not config.get('ACHIEVEMENT_ENABLED', True):
        abort(404)
    data = hub.summary(str(current_user.id), config)
    if data is None:
        abort(404)
    return jsonify(html=render_template('partials/achievement_cards.html', **data,
        channels=[ch for ch in ('internal', 'whatsapp', 'webhook')
                  if config.get('ACHIEVEMENT_NOTIFY_'+ch.upper(), ch == 'internal')]))


def user_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', value):
        abort(400)
    return value


def job_data(task, key):
    if not task:
        return None
    auto = task.name == admin.AUTO
    data = {} if auto else json.loads(task.payload)
    if not auto and data['server'] != key:
        return None
    result = json.loads(task.result or '{}')
    return dict(status=task.status, total=task.progress_total, done=task.progress_current,
                at=hub.date_text(task.completed_at or task.started_at or task.created_at),
                action=data.get('action'), xp=hub.xp_text(result.get('units')), result=result)


def monitor_key():
    if current_user.is_authenticated and current_user.is_admin():
        return 'admin:' + str(current_user.get_id())
    return get_remote_address()


def account_options(config):
    query = admin.accounts(config)
    search = request.args.get('search', '').strip()[:80]
    if search:
        query = query.where(UserProfile.username.contains(search, autoescape=True))
    options = db.session.execute(query.with_only_columns(UserProfile.media_user_id, UserProfile.username)
                                 .order_by(UserProfile.username).limit(51)).all()
    return dict(users=[dict(id=uid, name=name) for uid, name in options[:50]], more=len(options)>50)


@achievements_bp.get('/admin')
@login_required
@admin_required
@limiter.limit('30 per minute; 900 per hour', key_func=monitor_key, override_defaults=True)
def monitor():
    config = load_or_create_config()
    view = request.args.get('view', 'full')
    if view == 'users':
        return jsonify(account_options(config))
    key = server_key(config)
    jobs = select(Task).order_by(Task.created_at.desc(), Task.id.desc()).limit(1)
    if view == 'progress':
        jobs = jobs.with_only_columns(Task.id, Task.status, Task.progress_current, Task.progress_total)
    auto = db.session.execute(jobs.where(Task.name == admin.AUTO, Task.payload == key)).first()
    job = db.session.execute(jobs.where(Task.name == admin.JOB,
        func.json_extract(Task.payload, '$.server') == key)).first()
    if view != 'progress':
        auto, job = auto and auto[0], job and job[0]
    active = [item for item in (job, auto) if item and item.status in ('pending', 'running')]
    result = dict(running=bool(active), done=job.progress_current if job else 0,
                  total=job.progress_total if job else 0,
                  version=[(item.id, item.status) if item else None for item in (auto, job)])
    if view != 'progress':
        result['html'] = render_template('partials/achievement_jobs.html', auto=job_data(auto, key),
            task=job_data(job, key), enabled=config.get('ACHIEVEMENT_ENABLED', True),
            interval=config.get('ACHIEVEMENT_SYNC_MINUTES', 30))
        if view != 'report':
            result.update(account_options(config))
    return jsonify(result)


@achievements_bp.get('/retention')
@login_required
@admin_required
def retention_preview():
    from ...services.achievements import retention
    from ...models import agora_utc
    days = request.args.get('days', type=int)
    if days is None or not 0 <= days <= 36500:
        abort(400)
    config = dict(load_or_create_config(), ACHIEVEMENT_RETENTION_DAYS=days)
    data = retention.inspect(config, agora_utc())
    oldest = datetime.fromtimestamp(data['oldest'], timezone.utc).replace(tzinfo=None) if data['oldest'] else None
    return jsonify(html=render_template('partials/achievement_storage.html', **data,
        since=hub.date_text(oldest), maintained=hub.date_text(data['last']), days=days))


@achievements_bp.get('/mine/history')
@login_required
def my_history():
    from .stats import _check_server
    uid = str(current_user.id)
    owner = db.session.get(UserProfile, uid)
    if not owner:
        abort(404)
    config = _check_server(uid, dict(media_server_type=owner.media_server_type))
    catalog = definitions(config)
    key = request.args.get('category')
    if key not in catalog:
        abort(404)
    page = max(0, min(100000, request.args.get('page', 0, type=int)))
    query = select(Medal, XPEvent).outerjoin(XPEvent, hub.event_join()).where(
        Medal.media_user_id == uid, Medal.achievement_id.in_([key+'_'+t for t in TIERS])
    ).order_by(Medal.unlocked_at.desc(), Medal.id.desc()).offset(page*10).limit(11)
    rows = [dict(name=tier_name(m.achievement_id.rpartition('_')[2]), at=hub.date_text(m.unlocked_at),
                 revoked=bool(m.revoked_at), details=hub.details(m, event, catalog))
            for m, event in db.session.execute(query)]
    return jsonify(html=render_template('partials/achievement_history.html', category=key, rows=rows[:10]), more=len(rows)>10)


@achievements_bp.get('/history')
@login_required
@admin_required
def history():
    config = load_or_create_config()
    users = admin.accounts(config).with_only_columns(UserProfile.media_user_id, UserProfile.username).subquery()
    query = select(Medal, users.c.username, AchievementBlock.achievement_id, XPEvent).join(
        users, users.c.media_user_id == Medal.media_user_id).outerjoin(AchievementBlock,
        (AchievementBlock.media_user_id == Medal.media_user_id) &
        (AchievementBlock.achievement_id == Medal.achievement_id)).outerjoin(XPEvent, hub.event_join())
    if uid := request.args.get('uid'):
        query = query.where(Medal.media_user_id == user_id(uid))
    page = max(0, min(100000, request.args.get('page', 0, type=int)))
    catalog = definitions(config, include_disabled=True)
    rows = []
    for medal, name, blocked, event in db.session.execute(query.order_by(Medal.unlocked_at.desc(), Medal.id.desc())
                                         .offset(page*20).limit(21)):
        category, separator, tier = medal.achievement_id.rpartition('_')
        rows.append(dict(details=hub.details(medal, event, catalog), uid=medal.media_user_id, occurrence=medal.id, scope=medal.scope,
                         medal=medal.achievement_id, blocked=bool(blocked), name=name, date=hub.date_text(medal.unlocked_at), manual=medal.origin == 'manual',
                         title=catalog[category]['title']+' · '+tier_name(tier)
                         if category in catalog and tier in TIERS else _('Medalha anterior'),
                         revoked=bool(medal.revoked_at), reason=medal.revocation_reason if medal.revoked_at else None))
    return jsonify(rows=rows[:20], more=len(rows)>20)


@achievements_bp.post('/admin')
@login_required
@admin_required
def change():
    if not request.is_json or request.headers.get('Sec-Fetch-Site') == 'cross-site':
        abort(403)
    data = request.get_json()
    if not isinstance(data, dict):
        abort(400)
    config = load_or_create_config()
    action = data.get('action')
    bulk = data.get('all') is True
    uid = None if bulk else user_id(data.get('uid'))
    if bulk and (data.get('confirm') is not True or action not in ('simulate', 'recalculate')):
        abort(400)
    if action not in ('simulate', 'recalculate', 'grant', 'revoke', 'restore', 'block', 'unblock',
                      'revoke_all', 'restore_all', 'revoke_one', 'restore_one'):
        abort(400)
    pay = data.get('pay') is True
    if pay and (action != 'recalculate' or data.get('confirmXP') is not True):
        abort(400)
    try:
        with ledger.transaction() as s:
            if uid:
                profile = s.scalar(admin.accounts(config).where(UserProfile.media_user_id == uid))
                if not profile:
                    abort(404)
            if action in ('simulate', 'recalculate'):
                admin.schedule(s, current_user, action, uid, pay, config)
                message = _('Operação agendada.')
            else:
                reason, code = data.get('reason'), data.get('medal')
                if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500 or not isinstance(code, str):
                    raise ValueError(_('Informe uma justificativa de até 500 caracteres.'))
                admin.manual(s, profile, current_user, action, code, reason.strip(), config, data)
                message = _('Medalha atualizada. O saldo de XP foi preservado.')
    except ValueError as exc:
        return jsonify(message=str(exc)), 400
    ledger.invalidate()
    return jsonify(message=message)
