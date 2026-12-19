"""Fila de manutenção. A simulação lê apenas evidências locais confirmadas."""
import json

from flask_babel import gettext as _
from sqlalchemy import select, func

from ...models import (AchievementBlock, AchievementPlay as Play, AchievementState as State, AuditLog, Task,
                       UnlockedAchievement as Medal, UserProfile, XPSeason, agora_utc)
from ..xp import ledger, seasons
from ..xp.history import digest
from ..xp.intervals import epoch
from .definitions import definitions, server_key, windows, TIERS
from .progress import award
from .rarity import SYSTEM_IDS
from .service import evaluate, lookback

JOB = 'achievement_review'
AUTO = 'achievement_auto'


def accounts(config):
    server = config.get('MEDIA_SERVER_TYPE', 'plex').lower()
    return select(UserProfile).outerjoin(State, State.media_user_id == UserProfile.media_user_id).where(
        UserProfile.status == 'active', UserProfile.media_user_id.not_in(SYSTEM_IDS),
        (UserProfile.media_server_type.is_(None)) | (func.lower(UserProfile.media_server_type) == server),
        (State.server_key.is_(None)) | (State.server_key == server_key(config)))


def audit(s, actor, action, target, **details):
    s.add(AuditLog(acao='conquistas.'+action, ator=actor.username, ator_id=str(actor.id),
                   alvo_tipo='conquista', alvo_id=target, detalhes=json.dumps(details, ensure_ascii=False)))


def manual(s, profile, actor, action, identifier, reason, config, data):
    key, separator, tier = identifier.rpartition('_')
    if key not in definitions(config, include_disabled=True) or tier not in TIERS:
        raise ValueError(_('Medalha inválida.'))
    uid = profile.media_user_id
    bind(s, uid, config)
    query = select(Medal).where(Medal.media_user_id == uid, Medal.achievement_id == identifier)
    block = s.get(AchievementBlock, (uid, identifier))
    single = action in ('revoke_one', 'restore_one')
    if single:
        occurrence, scope = data.get('occurrence'), data.get('scope')
        if type(occurrence) is not int or not 0 < occurrence < 2**63 or not isinstance(scope, str):
            raise ValueError(_('Ocorrência inválida.'))
        query = query.where(Medal.id == occurrence, Medal.scope == scope)
    rows = s.scalars(query).all()
    if single and len(rows) != 1:
        raise ValueError(_('Ocorrência inválida.'))
    legacy = action in ('revoke', 'restore')
    if (action.endswith('_all') or legacy and (len(rows) != 1 or rows[0].scope != 'once')) and data.get('confirm') is not True:
        raise ValueError(_('Confirme a alteração de todas as ocorrências.'))
    now = agora_utc()
    if action in ('revoke_one', 'revoke_all', 'revoke'):
        if not any(not row.revoked_at for row in rows):
            raise ValueError(_('Essa medalha não está ativa.'))
        for row in rows:
            if not row.revoked_at:
                row.revoked_at, row.revocation_reason = now, reason
    elif action in ('restore_one', 'restore_all', 'restore'):
        if not any(row.revoked_at for row in rows):
            raise ValueError(_('Essa medalha não está revogada.'))
        for row in rows:
            row.revoked_at = None
    elif action == 'grant':
        if rows or block or key not in definitions(config):
            raise ValueError(_('Medalha desativada, já registrada ou aguardando restauração.'))
        for t in TIERS[:TIERS.index(tier)+1]:
            code = key+'_'+t
            previous = s.scalar(select(Medal).where(Medal.media_user_id == uid, Medal.achievement_id == code))
            if not previous and not s.get(AchievementBlock, (uid, code)):
                s.add(Medal(media_user_id=uid, username=profile.username, achievement_id=code,
                            unlocked_at=now, origin='manual', scope='once'))
    if action in ('revoke', 'block') and not block:
        s.add(AchievementBlock(media_user_id=uid, achievement_id=identifier))
    if action in ('restore', 'unblock') and block:
        s.delete(block)
    audit(s, actor, action, uid, medal=identifier, reason=reason,
          scope=rows[0].scope if single else 'future' if action in ('block','unblock') else 'once' if action == 'grant' else 'all',
          occurrence=rows[0].id if single else None)


def bind(s, uid, config):
    # Uma medalha manual também pertence a um único servidor. A primeira
    # sincronização real ainda terá de consultar a janela completa.
    state = s.get(State, uid)
    if not state:
        now = agora_utc()
        state = State(media_user_id=uid, source='manual', through=now, reviewed_at=now, progress={})
        s.add(state)
    if not state.server_key:
        state.server_key = server_key(config)
        s.info['achievement_changed'] = True
    return state


def policy(config):
    return digest({k: v for k, v in config.items() if k.startswith(('ACHIEVEMENT_', 'XP_')) or k == 'ADMIN_USER_ID'})


def schedule(s, actor, action, uid, pay, config):
    if not definitions(config):
        raise ValueError(_('Ative as conquistas e pelo menos uma categoria antes de recalcular.'))
    if s.scalar(select(Task.id).where(Task.name == JOB, Task.status.in_(['pending', 'running']))):
        raise ValueError(_('Já existe um processamento em andamento.'))
    query = accounts(config).with_only_columns(UserProfile.media_user_id)
    if uid:
        query = query.where(UserProfile.media_user_id == uid)
    # Congela a seleção autorizada. Uma nova conta não herda a vaga de uma conta removida.
    users = s.scalars(query.order_by(UserProfile.media_user_id)).all()
    count = len(users)
    if not count:
        raise ValueError(_('Nenhuma conta elegível.'))
    payload = dict(users=users, action=action, pay=pay, server=server_key(config), policy=policy(config))
    task = Task(name=JOB, progress_total=count, payload=json.dumps(payload),
                result=json.dumps(dict(eligible=0, existing=0, added=0, units=0, issues=0, failed=0)))
    s.add(task)
    s.flush()
    audit(s, actor, action, uid or '*', task=task.id, pay=pay, count=count)


def recalculate(s, profile, config, now, payload, report):
    uid = profile.media_user_id
    state = s.get(State, uid)
    catalog = definitions(config)
    active = s.scalar(select(XPSeason).where(XPSeason.active == 1, XPSeason.status == 'active'))
    cycles = [active] if active else []
    periods = windows(config, now, cycles)
    first = min((periods[d['period']][0] for d in catalog.values()
                 if d['period'] != 'permanent' and d['period'] in periods), default=now)
    rows = s.scalars(select(Play.evidence).where(Play.media_user_id == uid,
        Play.archived.is_(False), Play.started >= epoch(first - lookback(config)), Play.started < epoch(now))
        .order_by(Play.started, Play.event_id)).all()
    progress = evaluate(rows, catalog, config, cycles, now, seasons.zone())
    preview = payload['action'] == 'simulate'
    if not preview and not payload['pay']:
        config = dict(config, ACHIEVEMENT_REWARDS_ENABLED=False)
    if not state or state.source == 'manual':
        report['issues'] += 1
    award(s, profile, catalog, [progress], now, config, 'recalculation', preview=preview, report=report)
    if not preview:
        bind(s, uid, config).progress = progress


def run_task(config, size=10):
    """Uma transação por conta, incluindo o cursor. Retoma mesmo após reinício."""
    for _index in range(size):
        with ledger.transaction() as s:
            task = s.scalar(select(Task).where(Task.name == JOB, Task.status.in_(['pending', 'running'])))
            if not task:
                return
            payload = json.loads(task.payload)
            report = json.loads(task.result)
            task.started_at = task.started_at or agora_utc()
            task.status = 'running'
            if payload['server'] != server_key(config) or payload['policy'] != policy(config):
                task.status, task.completed_at = 'failed', agora_utc()
                report['changed'] = True
                task.result = json.dumps(report)
                return
            uid = payload['users'][task.progress_current]
            profile = s.scalar(accounts(config).where(UserProfile.media_user_id == uid))
            try:
                with s.begin_nested():
                    if profile is None:
                        report['issues'] += 1
                    else:
                        recalculate(s, profile, config, agora_utc(), payload, report)
            except Exception as exc:
                report = json.loads(task.result)
                report['failed'] += 1
                report['failure'] = type(exc).__name__
            task.progress_current += 1
            task.result = json.dumps(report)
            if task.progress_current >= task.progress_total:
                task.status = 'failed' if report['failed'] else 'completed'
                task.completed_at = agora_utc()
        if payload['action'] != 'simulate':
            ledger.invalidate()
