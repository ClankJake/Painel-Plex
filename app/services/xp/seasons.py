"""Intervalos semiabertos em UTC, com viradas no calendário local."""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select, update, func
from flask_babel import gettext as _

from ...extensions import db
from ...models import XPAccount, XPEvent, XPSeason, XPResult, UserProfile, agora_utc
from . import UNIT, notices


def zone():
    from ...scheduler import get_app_timezone
    return ZoneInfo(get_app_timezone())


def local(at):
    return at.replace(tzinfo=timezone.utc).astimezone(zone())


def midnight(day):
    return datetime.combine(day, datetime.min.time(), zone()).astimezone(timezone.utc).replace(tzinfo=None)


def periods(at):
    day = local(at).date()
    week = day - timedelta(days=day.weekday())
    month = day.replace(day=1)
    return {key: (midnight(a), midnight(b)) for key, a, b in [
        ('day', day, day + timedelta(days=1)),
        ('week', week, week + timedelta(days=7)),
        ('month', month, (month + timedelta(days=32)).replace(day=1))]}


def months(c):
    return sorted({int(m) for m in c.get('XP_RESET_MONTHS', []) if str(m).isdigit() and 1 <= int(m) <= 12})


def bounds(c, now):
    if not c.get('XP_RESET_ENABLED'):
        return None
    mode = c.get('XP_SEASON_MODE', 'months')
    if mode != 'months':
        start, end = (datetime.fromisoformat(c[k]).replace(tzinfo=zone()).astimezone(timezone.utc).replace(tzinfo=None)
                      if c.get(k) else None for k in ('XP_START', 'XP_END'))
        if mode == 'manual':
            return (start or now, None) if not start or start <= now else None
        return (start, end) if start and end and start <= now < end else None
    year = local(now).year
    dates = [midnight(datetime(y, m, 1).date()) for y in range(year - 1, year + 2) for m in months(c)]
    if dates:
        return max(d for d in dates if d <= now), min(d for d in dates if d > now)


def info(c, season=None, now=None):
    now = now or agora_utc()
    interval = bounds(c, now)
    if not interval:
        return None
    start, end = interval
    if season:
        start, end = season.start_date, season.end_date
    return dict(enabled=True, months=months(c), name=season.name if season else c.get('XP_SEASON_NAME') or _('Temporada'),
                id=season.id if season else None, start=start.isoformat()+'Z',
                next_reset_at=end.isoformat()+'Z' if end else None,
                next_reset_display=local(end).strftime('%d/%m/%Y') if end else _('Manual'),
                days_remaining=max(0, (local(end).date()-local(now).date()).days) if end else None,
                last_reset_at=c.get('XP_LAST_RESET_AT') or None)


def close(s, season, end, now, c):
    from ..tautulli.stats_handler import get_level_info, normalize_level_table
    levels = normalize_level_table(c.get('XP_SEASON_LEVEL_TABLE') or c.get('XP_LEVEL_TABLE'))
    remainder = func.coalesce(XPAccount.remainder, 0)
    rows = s.execute(select(UserProfile, remainder)
                     .outerjoin(XPAccount).where((UserProfile.xp > 0) | (remainder > 0))
                     .order_by(UserProfile.xp.desc(), remainder.desc(), UserProfile.media_user_id))
    for i, (profile, fraction) in enumerate(rows, 1):
        uid, xp = profile.media_user_id, profile.xp
        if now - end < timedelta(days=1):
            notices.queue(s, c, profile, 'END', season)
            notices.queue(s, c, profile, 'RANK', season, ranking_position=i)
        s.add(XPResult(season_id=season.id, media_user_id=uid, units=xp*UNIT+fraction,
                       position=i, level=get_level_info(xp, levels), rewards=[]))
        season.participants = i
    season.active, season.status, season.closed_at, season.end_date = None, 'closed', now, end
    season.rewards_processed = True
    s.execute(update(UserProfile).values(xp=0))
    s.execute(update(XPAccount).values(remainder=0))
    s.flush()


def reconcile(s, c, now, force=False, expected=None):
    active = s.scalar(select(XPSeason).where(XPSeason.active == 1))
    if not c.get('XP_ENABLED', True) and not force:
        return active, []
    interval = bounds(c, now)
    if expected is not None and expected != (active.id if active else 0):
        raise ValueError('Temporada alterada')
    if not active and not interval and not force:
        return None, []
    opening = not active
    if not active:
        start, end = interval or (datetime(1970, 1, 1), None)
        last_end = s.scalar(select(func.max(XPSeason.end_date)).where(XPSeason.status == 'closed'))
        start = max(start, last_end) if last_end else start
        if force and start >= now:
            start = now - timedelta(microseconds=1)
        active = new(s, c, start, end)
        # Abertura sem data histórica verificável pertence ao primeiro ciclo.
        s.execute(update(XPEvent).where(XPEvent.season_id.is_(None),
                  XPEvent.season_units != 0).values(season_id=active.id))
    closed = []
    if not c.get('XP_RESET_ENABLED') and not force:
        active.status = 'paused'
        active.end_date = None
        return active, closed
    if not interval and c.get('XP_SEASON_MODE','months') == 'months' and not force:
        active.end_date = None
        return active, closed
    if interval and c.get('XP_SEASON_MODE') == 'manual':
        active.end_date = None
    while force or (active.end_date and active.end_date <= now):
        # Um botão antigo não pode encerrar o ciclo que acaba de começar.
        end = min(now, active.end_date or now) if force else active.end_date
        if end <= active.start_date:
            raise ValueError('Intervalo inválido')
        close(s, active, end, now, c)
        closed.append(active)
        following = bounds(c, end)
        if not following and c.get('XP_SEASON_MODE') == 'custom':
            return None, closed
        active = new(s, c, end, following[1] if following else None)
        force = False
    if (closed or (opening and now - active.start_date < timedelta(days=1))) and interval and notices.enabled(c, 'START'):
        for profile in s.scalars(select(UserProfile).where(UserProfile.status == 'active')):
            notices.queue(s, c, profile, 'START', active)
    if interval:
        active.status = 'active'
        active.end_date = interval[1]
        if c.get('XP_SEASON_NAME'):
            active.name = c['XP_SEASON_NAME']
    return active, closed


def new(session, c, start, end):
    season = XPSeason(name=c.get('XP_SEASON_NAME') or local(start).strftime('%m/%Y'),
                      start_date=start, end_date=end, active=1, status='active')
    session.add(season)
    session.flush()
    return season


def reset(c, force=False, expected=None):
    from .ledger import transaction, invalidate
    with transaction() as s:
        active, closed = reconcile(s, c, agora_utc(), force, expected)
    if closed:
        invalidate()
    else:
        db.session.expire_all()
    return dict(success=True, reset=bool(closed), affected_users=sum(x.participants for x in closed),
                message=_('Temporada encerrada.') if closed else _('Temporada em dia.'))


def current():
    return db.session.scalar(select(XPSeason).where(XPSeason.active == 1))
