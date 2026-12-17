"""Grava só o aviso na transação de XP. O agendador entrega após o commit."""
import html
import json
import logging
from sqlalchemy import select

from ... import extensions as ext
from ...config import load_or_create_config
from ...models import Task, UserProfile, TelegramVinculo, agora_utc
from ...xp_settings import CHANNELS, DEFAULTS, VARIABLES


def enabled(c, kind):
    return [ch for ch in CHANNELS if c.get('XP_NOTIFY_'+kind+'_'+ch, DEFAULTS['XP_NOTIFY_'+kind+'_'+ch])]


def queue(s, c, profile, kind, season=None, previous=0, final_level=None, **values):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    channels = enabled(c, kind)
    if not channels:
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
    s.add(Task(name='xp_notice', payload=json.dumps(dict(uid=profile.media_user_id, kind=kind,
                                                       text=text[:2000], channels=channels))))


def levels(s, c, p, before, season):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    for index, kind in enumerate(('LEVEL', 'SEASON_LEVEL')):
        if index and not (season and c.get('XP_RESET_ENABLED')):
            continue
        table = normalize_level_table((c.get('XP_SEASON_LEVEL_TABLE') if index else None) or c.get('XP_LEVEL_TABLE'))
        old = get_level_info(before[index], table)['level_number']
        if get_level_info(p.xp if index else p.lifetime_xp, table)['level_number'] > old:
            queue(s, c, p, kind, season, previous=old)


def deliver():
    from .ledger import transaction
    c = load_or_create_config()
    for _ in range(25):
        with transaction() as s:
            task = s.scalar(select(Task).where(Task.name == 'xp_notice', Task.status == 'pending')
                            .order_by(Task.created_at).limit(1))
            if not task:
                return
            task.status, task.started_at = 'running', agora_utc()
            data = json.loads(task.payload)
            uid, text = data['uid'], data['text']
            profile = s.get(UserProfile, uid)
            link = s.get(TelegramVinculo, uid)
            chat = (link.chat_id if link else None) or (profile.telegram_user if profile else None)
        failed = False
        if profile and not (data['kind'] == 'RANK' and profile.hide_from_leaderboard):
            for channel in set(data['channels']) & set(enabled(c, data['kind'])):
                try:
                    if channel == 'INTERNAL':
                        ext.data_manager.create_notification(message=text, category='success',
                                                             link='/statistics', media_user_id=uid)
                    elif channel == 'TELEGRAM' and chat and c.get('TELEGRAM_ENABLED'):
                        ext.notifier_manager._send_telegram_notification(html.escape(text), chat,
                                                                         task.id, config=c)
                    elif channel == 'WHATSAPP' and c.get('WHATSAPP_ENABLED') and profile.phone_number:
                        ext.notifier_manager._send_whatsapp_notification(profile.phone_number, text, task.id, c)
                    elif channel == 'PUSH' and c.get('PUSH_ENABLED'):
                        ext.push_manager.enviar(uid, 'XP', text, url='/statistics', tag=task.id)
                except Exception:
                    failed = True
                    logging.getLogger(__name__).warning('Falha no canal de XP %s.', channel)
        ext.data_manager.update_task(task.id, dict(status='failed' if failed else 'completed',
                                                  completed_at=agora_utc(), payload=None))
