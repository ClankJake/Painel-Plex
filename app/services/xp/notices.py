"""Grava só o aviso na transação de XP. O agendador entrega após o commit."""
import html
import json
import logging
import uuid
from datetime import timedelta
from .history import digest
from ..notifier_manager import NotificationError, NotificationUncertain, _xp_rejected
from sqlalchemy import select

from ... import extensions as ext
from ...config import load_or_create_config
from ...models import Task, XPDelivery as Delivery, Notification, UserProfile, TelegramVinculo, agora_utc
from ...xp_settings import CHANNELS, DEFAULTS, VARIABLES


def enabled(c, kind):
    return [ch for ch in CHANNELS if c.get('XP_NOTIFY_'+kind+'_'+ch, DEFAULTS['XP_NOTIFY_'+kind+'_'+ch])]


def queue(s, c, profile, kind, season=None, previous=0, final_level=None, event=None, **values):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    channels = enabled(c, kind)
    if not channels or not c.get('XP_ENABLED', True):
        return
    seasonal = kind == 'SEASON_LEVEL'
    table = normalize_level_table((c.get('XP_SEASON_LEVEL_TABLE') if seasonal else None) or c.get('XP_LEVEL_TABLE'))
    lvl = final_level or get_level_info(profile.xp if seasonal else profile.lifetime_xp, table)
    variables = dict.fromkeys(VARIABLES, '')
    variables.update(username=profile.username, level=lvl['level_number'], level_name=lvl['level_name'],
        level_icon=lvl['level_icon'], previous_level=previous, total_xp=lvl['xp'],
        lifetime_xp=profile.lifetime_xp, season_xp=final_level['xp'] if final_level else profile.xp, next_level=(lvl['next_level'] or {}).get('name',''),
        xp_remaining=lvl['xp_for_next_level'], season_name=season.name if season else '', **values)
    key = 'XP_TEMPLATE_'+kind
    text = c.get(key, DEFAULTS[key]).format_map(variables)
    enqueue(s, profile.media_user_id, kind, event or (season.id if season else None), text, channels)


def enqueue(s, uid, kind, event, text, channels):
    key = digest([uid, kind, event])
    task_id = str(uuid.uuid5(uuid.NAMESPACE_OID, key))
    if s.get(Task, task_id) or s.scalar(select(Delivery.id).where(Delivery.task_id == task_id).limit(1)):
        return
    data = dict(uid=uid, kind=kind, text=text[:2000], channels=channels, split=True)
    s.add(Task(id=task_id, name='xp_notice', payload=json.dumps(data)))
    split(s, task_id, data)


def split(s, task_id, data, uncertain=False):
    allowed = ('WHATSAPP', 'WEBHOOK') if data['kind'] == 'ACHIEVEMENT' else CHANNELS
    for ch in set(data['channels']).intersection(allowed):
        s.add(Delivery(id=digest([task_id, data['uid'], ch]), task_id=task_id,
            media_user_id=data['uid'], kind=data['kind'], channel=ch,
            message=None if uncertain else data['text'], status='uncertain' if uncertain else 'pending',
            next_attempt=None if uncertain else agora_utc()))


def levels(s, c, p, before, season):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    for index, kind in enumerate(('LEVEL', 'SEASON_LEVEL')):
        if index and not (season and c.get('XP_RESET_ENABLED')):
            continue
        table = normalize_level_table((c.get('XP_SEASON_LEVEL_TABLE') if index else None) or c.get('XP_LEVEL_TABLE'))
        old = get_level_info(before[index], table)['level_number']
        new = get_level_info(p.xp if index else p.lifetime_xp, table)['level_number']
        if new > old:
            queue(s, c, p, kind, season, previous=old, event=[season.id if index else None, new])


def summarize(s, task_id):
    task = s.get(Task, task_id)
    if task:
        states = list(s.scalars(select(Delivery.status).where(Delivery.task_id == task_id)))
        task.result = json.dumps({key: states.count(key) for key in set(states)})
        task.payload = None
        if set(states) & {'running', 'pending', 'retry', 'manual'}:
            task.status, task.completed_at = 'running', None
        else:
            task.status = 'failed' if set(states) & {'failed', 'uncertain'} else 'completed'
            task.completed_at = agora_utc()


def recover(s, now):
    # Não existe confirmação individual nas tarefas da versão anterior.
    orphan = ~select(Delivery.id).where(Delivery.task_id == Task.id).exists()
    for t in s.scalars(select(Task).where(Task.name == 'xp_notice', orphan,
                      Task.status.in_(['pending','running'])).limit(25)):
        data = json.loads(t.payload or '{}')
        if not data.get('split') and data.get('uid') and s.get(UserProfile, data['uid']):
            split(s, t.id, data, t.status == 'running')
        summarize(s, t.id)
    for d in s.scalars(select(Delivery).where(Delivery.status == 'running',
                       (Delivery.last_attempt.is_(None)) | (Delivery.last_attempt < now-timedelta(minutes=10))).limit(50)):
        d.status, d.message = 'uncertain', None
        summarize(s, d.task_id)


def send(d, c, phone, chat):
    try:
        if d.channel == 'WEBHOOK' and d.kind == 'ACHIEVEMENT':
            payload = dict(event='achievement', event_id=d.id, media_user_id=d.media_user_id, message=d.message)
            result = ext.notifier_manager._send_webhook_notification(payload, d.id, dict(c, _xp_check=True))
        elif d.channel == 'TELEGRAM':
            result = ext.notifier_manager._send_telegram_notification(html.escape(d.message), chat, d.id, config=dict(c, _xp_check=True))
        elif d.channel == 'WHATSAPP':
            result = ext.notifier_manager._send_whatsapp_notification(phone, d.message, d.id,
                                                                        dict(c, _xp_check=True))
        else:
            if d.kind == 'STORE_FAILURE':
                result = ext.push_manager.enviar_ao_administrador('xp_store', 'Loja de XP', d.message,
                                                                  url='/settings', tag=d.id)
            else:
                result = ext.push_manager.enviar(d.media_user_id, 'XP', d.message, url='/statistics', tag=d.id)
            # O adaptador Push agrega dispositivos e também devolve zero em timeouts.
            if not result:
                return 'uncertain'
        return 'failed' if _xp_rejected(result) else 'sent'
    except NotificationUncertain:
        return 'uncertain'
    except NotificationError:
        return 'failed'
    except Exception:
        return 'uncertain'


def finish(s, d, status, limit):
    if status == 'failed' and d.attempts < limit:
        delay = (1, 5, 15, 60)[min(3, d.attempts-1)] * 2**max(0, d.attempts-4)
        d.next_attempt = agora_utc()+timedelta(minutes=delay)
        status = 'retry'
    else:
        d.next_attempt = None
    if status in ('cancelled', 'sent', 'uncertain'):
        d.message = None
    d.status = status
    summarize(s, d.task_id)


def deliver():
    from .ledger import transaction
    with transaction() as s:
        recover(s, agora_utc())
    for _ in range(25):
        with transaction() as s:
            now = agora_utc()
            d = s.scalar(select(Delivery).where(Delivery.status.in_(['pending','retry','manual']),
                         Delivery.next_attempt <= now).order_by(Delivery.next_attempt, Delivery.id).limit(1))
            if not d:
                break
            c = load_or_create_config()
            limit = c.get('XP_NOTICE_MAX_ATTEMPTS', 5)
            p = s.get(UserProfile, d.media_user_id)
            link = s.get(TelegramVinculo, d.media_user_id) if d.channel == 'TELEGRAM' else None
            chat = (link.chat_id if link else None) or (p.telegram_user if p else None)
            phone = p.phone_number if p else None
            if d.kind == 'STORE_FAILURE':
                admin = s.get(UserProfile, c['ADMIN_USER_ID']) if c.get('ADMIN_USER_ID') else None
                phone = admin.phone_number if admin else None
                chat = c.get('TELEGRAM_CHAT_ID') or (admin.telegram_user if admin else None)
            if d.kind == 'ACHIEVEMENT':
                from ..achievements.notifications import channels
                from ..achievements.definitions import server_key
                from ...models import AchievementState
                state = s.get(AchievementState, d.media_user_id)
                allowed = ()
                if (p and p.status == 'active' and c.get('ACHIEVEMENT_ENABLED', True)
                        and state and state.server_key == server_key(c)):
                    allowed = channels(p, c)
            else:
                allowed = enabled(c, d.kind) if c.get('XP_ENABLED', True) else ()
            if (not p or d.channel not in allowed
                    or (d.kind == 'RANK' and p.hide_from_leaderboard)
                    or (d.channel != 'INTERNAL' and not c.get(d.channel+'_ENABLED'))
                    or (d.channel == 'TELEGRAM' and not chat) or (d.channel == 'WHATSAPP' and not phone)):
                finish(s, d, 'cancelled', limit)
                continue
            if d.attempts >= limit and d.status != 'manual':
                finish(s, d, 'failed', limit)
                continue
            d.status, d.last_attempt, d.next_attempt = 'running', now, None
            d.attempts += 1
            if d.channel == 'INTERNAL':
                s.add(Notification(message=d.message, category='success', link='/statistics', media_user_id=d.media_user_id))
                finish(s, d, 'sent', limit)
                continue
            summarize(s, d.task_id)
        status = send(d, c, phone, chat)
        if status != 'sent':
            logging.getLogger(__name__).warning('XP %s %s (%s)', d.channel, status, d.id)
        with transaction() as s:
            current = s.get(Delivery, d.id)
            if current and current.status == 'running' and current.attempts == d.attempts:
                finish(s, current, status, limit)
    ext.db.session.expire_all()
