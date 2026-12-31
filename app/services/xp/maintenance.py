"""Manutenção por usuário. O recálculo reproduz os lançamentos originais."""
import json
from datetime import timedelta
from sqlalchemy import select, func, case, or_

from ... import extensions
from ...config import load_or_create_config
from ...models import Task, XPEvent as E, XPAccount, XPSeason, UserProfile as P, agora_utc
from . import UNIT, seasons
from .ledger import transaction, account, credit, invalidate, store_earn


def adjust(uid, amount, reason, token, c):
    key = 'admin-' + token
    with transaction() as s:
        now = agora_utc()
        profile = s.get(P, uid)
        if not profile:
            raise ValueError
        if s.scalar(select(E.id).where(E.media_user_id == uid, E.event_id == key)):
            return False
        state = account(s, profile, now)
        active, _closed = seasons.reconcile(s, c, now)
        units = amount * UNIT
        seasonal = max(units, -profile.xp * UNIT - state.remainder)
        if not active and c.get('XP_RESET_ENABLED') and c.get('XP_SEASON_MODE') in ('custom', 'manual'):
            # Fora da janela não há competição. O ajuste vale só no vitalício.
            seasonal = 0
        credit(profile, state, units, seasonal)
        store_earn(s, uid, c, 'adjustment', key, units, now, active)
        from .notices import queue
        queue(s, c, profile, 'ADJUST', active, event=key, xp_reward=amount)
        s.add(E(media_user_id=uid, event_id=key, source='admin', event_type='adjustment',
                occurred_at=now, season_id=active.id if active else None, total_units=units,
                season_units=seasonal, reason=reason, rule_version='manual',
                details={'components': {'administrative_adjustment': units}}))
    invalidate()
    return True


def recalculate(uid, preview=True):
    with transaction() as s:
        p = s.get(P, uid)
        if not p:
            raise ValueError
        state = s.get(XPAccount, uid)
        if not state:
            return dict(before=p.lifetime_xp, after=p.lifetime_xp, season=p.xp, previous_season=p.xp)
        active = s.scalar(select(XPSeason.id).where(XPSeason.active == 1))
        total, season = s.execute(select(func.sum(E.total_units),
            func.sum(case((E.season_id == active, E.season_units), else_=0))).where(E.media_user_id == uid)).one()
        total, season = total or 0, season or 0
        if total < 0 or season < 0:
            raise ValueError
        result = dict(before=p.lifetime_xp, after=total//UNIT, season=season//UNIT, previous_season=p.xp)
        if not preview:
            p.lifetime_xp, state.lifetime_remainder = divmod(total, UNIT)
            p.xp, state.remainder = divmod(season, UNIT)
    if not preview:
        invalidate()
    return result


def request_sync(uid, username):
    """O HTTP só agenda. A mesma visita não cria trabalho em cada worker."""
    payload = json.dumps(dict(action='sync', user=str(uid), username=username))
    with transaction() as s:
        state = s.get(XPAccount, str(uid))
        if state and state.synced_at and state.synced_at > agora_utc() - timedelta(minutes=5):
            return
        if not s.scalar(select(Task.id).where(Task.name == 'xp_view', Task.payload == payload,
                                               Task.status.in_(['pending', 'running']))):
            s.add(Task(name='xp_view', payload=payload))


def run_task():
    # A tomada da tarefa e a verificação da validade são atômicas. Uma
    # execução interrompida pode repetir os lotes sem duplicar o saldo.
    with transaction() as s:
        now = agora_utc()
        task = s.scalar(select(Task).where(Task.name.in_(['xp', 'xp_view']), or_(Task.status == 'pending',
            (Task.status == 'running') & (Task.started_at < now - timedelta(hours=2))))
            .order_by(Task.created_at).limit(1))
        if not task:
            return
        task.status, task.started_at = 'running', now
        payload = json.loads(task.payload)
        action, uid = payload['action'], payload.get('user')
        task.progress_total = 1 if uid or action in ('close', 'finalize') else s.scalar(select(func.count()).select_from(P))
    manager = extensions.data_manager
    failed = changed = done = 0
    result = dict(general=action == 'sync' and not uid, began=now.isoformat())
    try:
        if task.name == 'xp_view':
            if extensions.stats_manager.stats.sync_user_xp(uid, payload['username']) is None:
                failed = 1
            done = 1
        elif action == 'finalize':
            from .closing import finalize
            if not finalize(payload['season'], load_or_create_config(), force=True, expected=payload['pending']):
                failed = 1
            done = 1
        elif action == 'close':
            seasons.reset(load_or_create_config(), True, payload['expected'])
            done = 1
        else:
            last = ''
            while True:
                with transaction() as s:
                    rows = s.execute(select(P.media_user_id, P.username).where(
                        P.media_user_id == uid if uid else P.media_user_id > last
                    ).order_by(P.media_user_id).limit(100)).all()
                if not rows:
                    break
                for last, name in rows:
                    try:
                        if action == 'sync':
                            if extensions.stats_manager.stats.sync_user_xp(last, name) is None:
                                failed += 1
                        else:
                            diff = recalculate(last, action == 'preview')
                            changed += int(diff['before'] != diff['after'] or diff['season'] != diff['previous_season'])
                            if uid:
                                result.update(diff)
                    except Exception:
                        failed += 1
                    done += 1
                    if done % 5 == 0:
                        manager.update_task(task.id, dict(progress_current=done, started_at=agora_utc(),
                            result=json.dumps(dict(result, failed=failed))))
                if uid:
                    break
    except Exception:
        failed += 1
    manager.update_task(task.id, dict(progress_current=done, payload=None, status='failed' if failed else 'completed',
                        completed_at=agora_utc(), result=json.dumps(dict(result, failed=failed, changed=changed))))
