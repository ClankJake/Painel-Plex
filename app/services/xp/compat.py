"""Contrato de adaptadores de perfil sem sessão SQLAlchemy."""
from datetime import datetime, timezone
from flask_babel import gettext as _

from . import UNIT
from .history import Activity, event_key, history_start, pages
from .rules import score
from .seasons import local, months


def sync(api, manager, uid, username, c):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    p = manager.get_user_profile(uid) or {}
    if not p and not username:
        return 0
    previous = p.get('xp_last_sync_at') or 0
    cutoff = p.get('xp_cutoff', previous)
    ids = dict(p.get('xp_keys', {}))
    window = c.get('XP_LOOKBACK_HOURS', 48)*3600
    start = max(cutoff, previous-window)
    after = datetime.fromtimestamp(start, timezone.utc).date().isoformat() if start else None
    newest, gained = previous, 0
    activity = Activity()
    for batch in pages(api, uid, after, 'tautulli', activity):
        for item in batch:
            ts = history_start(item)
            key = event_key('adapter', item)
            if ts <= cutoff or ts < start or key in ids:
                continue
            seconds, completed, base, bonus = score(item, c)
            gained += base+bonus
            newest, ids[key] = max(newest,ts), ts
    newest = previous if activity.incomplete else newest or datetime.now(timezone.utc).timestamp()
    if activity.earliest:
        newest = min(newest, activity.earliest)
    whole, fraction = divmod(gained + p.get('xp_remainder',0), UNIT)
    xp = (p.get('xp') or 0)+whole
    old = p.get('lifetime_xp') or 0
    manager.set_user_profile(uid, dict({} if p else {'username':username}, xp=xp,
        lifetime_xp=old+whole, xp_last_sync_at=newest, xp_remainder=fraction, xp_cutoff=cutoff,
        xp_keys={k:v for k,v in ids.items() if v >= newest-window}))
    table = normalize_level_table(c.get('XP_LEVEL_TABLE'))
    level = get_level_info(old+whole, table)
    if level['level_number'] > get_level_info(old, table)['level_number']:
        manager.create_notification(
            message=_("Você subiu de nível: %(icon)s %(name)s!", icon=level['level_icon'], name=level['level_name']),
            category='success', link='/statistics', media_user_id=uid)
    return xp


def reset(manager, c, force):
    from ...config import save_app_config
    from ...models import agora_utc
    now = local(agora_utc())
    period = now.strftime('%Y-%m')
    if not force and (not c.get('XP_RESET_ENABLED') or now.month not in months(c)
                      or c.get('XP_LAST_RESET_PERIOD') == period):
        return dict(success=True, reset=False)
    affected = manager.reset_all_users_xp()
    c.update(XP_LAST_RESET_AT=now.astimezone(timezone.utc).isoformat(), XP_LAST_RESET_PERIOD=period)
    save_app_config(c)
    return dict(success=True, reset=True, affected_users=affected, message=_('Temporada encerrada.'))
