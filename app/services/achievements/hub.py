"""Projeção pessoal. O HTTP nunca varre reproduções nem sincroniza provedores."""
import json
from datetime import datetime, timedelta
from math import isfinite
from decimal import Decimal

from flask_babel import format_datetime, format_decimal, gettext as _, ngettext
from sqlalchemy import func, select

from ...extensions import db
from ...models import (AchievementBlock, AchievementState, UnlockedAchievement as Medal, UserProfile,
                       XPEvent, XPSeason, agora_utc, Task)
from ..tautulli.stats_handler import normalize_level_table, get_level_info
from ..xp import UNIT, ledger, seasons
from ..xp.history import digest
from .definitions import definitions, description, number, server_key, tier_name, TIERS, windows
from .progress import snapshot
from .rarity import report


def date_text(at):
    return format_datetime(seasons.local(at), 'short', rebase=False) if at else '—'


def xp_text(units):
    return format_decimal(Decimal(units or 0)/UNIT, format='#,##0.##########')


def safe(value):
    return max(0, value) if type(value) in (int, float) and isfinite(value) else 0


def quantity(key, value):
    n = int(value)
    return {
        'movie_marathon': ngettext('%(n)d filme', '%(n)d filmes', n, n=n),
        'series_binger': ngettext('%(n)d episódio', '%(n)d episódios', n, n=n),
        'night_owl': ngettext('%(n)d sessão', '%(n)d sessões', n, n=n),
        'director_fan': ngettext('%(n)d filme', '%(n)d filmes', n, n=n),
        'time_traveler': ngettext('%(n)d década', '%(n)d décadas', n, n=n),
        'permanent': ngettext('%(n)d nível', '%(n)d níveis', n, n=n),
        'pioneer': ngettext('%(n)d conteúdo', '%(n)d conteúdos', n, n=n),
    }[key]


def goal_text(key, target, hours):
    if key == 'weekend_warrior':
        return f'{round(target*100)}% · {hours} h'
    return quantity(key, target)


def progress_text(key, value, goal, hours, seconds):
    if key == 'weekend_warrior':
        current = format_decimal(value*100, format='0.##')
        left = max(0, hours*3600-seconds)
        gap = format_decimal(max(0, goal-value)*100, format='0.##')
        remaining = _('%(gap)s p.p. e %(minutes)d min restantes', gap=gap, minutes=(left+59)//60)
        return (f'{current}% / {round(goal*100)}% · {seconds//3600} h {seconds//60%60:02d} min / {hours} h',
                min(value/goal, seconds/(hours*3600)), remaining)
    return (_('%(current)d de %(target)s', current=value, target=quantity(key, goal)), value/goal,
            _('Restante · %(value)s', value=quantity(key, max(0, goal-value))))


def summary(uid, config):
    catalog = definitions(config)
    owner = db.session.get(UserProfile, uid)
    state = db.session.get(AchievementState, uid)
    if (state and state.server_key and state.server_key != server_key(config)) or (
            owner and owner.media_server_type and owner.media_server_type.lower() !=
            config.get('MEDIA_SERVER_TYPE', 'plex').lower()):
        return None
    now = agora_utc()
    cycle = db.session.scalar(select(XPSeason).where(XPSeason.active == 1, XPSeason.status == 'active'))
    periods = windows(config, now, [cycle] if cycle else [])
    # Uma consulta por conjunto, mesmo com várias temporadas e recorrências.
    active = Medal.revoked_at.is_(None)
    rows = db.session.execute(select(Medal.achievement_id, func.max(Medal.unlocked_at).filter(active),
        func.sum(XPEvent.total_units), func.count(Medal.id).filter(active)).outerjoin(
            XPEvent, (XPEvent.media_user_id == uid) & (XPEvent.event_id == Medal.xp_event_id)
        ).where(Medal.media_user_id == uid).group_by(Medal.achievement_id)).all()
    earned = {key: (date, units or 0) for key, date, units, n in rows if n}
    occurrences = {key: n for key, date, units, n in rows}
    revoked = {key: units or 0 for key, date, units, n in rows if not n}
    blocked = set(db.session.scalars(select(AchievementBlock.achievement_id).where(AchievementBlock.media_user_id == uid)))
    total_units = db.session.scalar(select(func.sum(XPEvent.total_units)).where(
        XPEvent.media_user_id == uid, XPEvent.event_type == 'achievement'))
    rare = report(config)
    auto = db.session.scalar(select(Task).where(Task.name == 'achievement_auto',
        Task.payload == server_key(config)).order_by(Task.created_at.desc()).limit(1))
    outcome = json.loads(auto.result or '{}') if auto else {}
    failed = bool(auto and auto.status == 'failed' and (
        outcome.get('offline') or digest(uid) in outcome.get('failures', [])
        or digest(uid) in outcome.get('postponed', [])))
    grants = owner and ledger.achievement_rewards_allowed(owner, config)
    show = config.get('ACHIEVEMENT_SHOW_PROGRESS', True)
    cards = []
    counts = dict.fromkeys(TIERS, 0)
    total = eligible = locked = 0
    recent = None
    for key, d in catalog.items():
        period = d['period']
        unavailable = period not in periods or failed
        data = (state.progress if state else {}).get(key, {})
        value = safe(data.get('value'))
        seconds = int(safe(data.get('weekend_seconds')))
        if key == 'permanent':
            unavailable = not config.get('XP_ENABLED', True)
            value = get_level_info(owner.lifetime_xp if owner else 0,
                                   normalize_level_table(config.get('XP_LEVEL_TABLE')))['level_number']
        elif data and (data.get('period') != period or (period == 'season' and
                       (not cycle or data.get('season_id') != cycle.id))):
            unavailable = True
        elif data.get('end') and datetime.fromisoformat(data['end'].rstrip('Z')) <= now:
            unavailable = True
        rule = snapshot(key, d, periods.get(period, (None, None)), config, seasons.zone())
        medals = []
        last = None
        for tier, goal in d['levels'].items():
            code = key+'_'+tier
            at, units = earned.get(code, (None, 0))
            won = code in earned
            excluded = code in blocked or code in revoked
            total += 1
            counts[tier] += won
            eligible += won or (not unavailable and not excluded)
            locked += not won and not unavailable and not excluded
            hours = d.get('hours', {}).get(tier)
            reward = number(config, 'XP_'+tier.upper(), dict(bronze=25, silver=75, gold=150)[tier],
                            low=0) if grants and key != 'permanent' and not excluded else 0
            medals.append(dict(code=code, tier=tier, name=tier_name(tier), won=won, at=date_text(at),
                paid=xp_text(revoked.get(code, units)), revoked=code in revoked, blocked=code in blocked, reward=reward, rarity=rare['medals'].get(code), hours=hours,
                target=goal_text(key, goal, hours), goal=goal,
                description=description(key, dict(rule, goal=goal, minimum_hours=hours))))
            if at and (not last or at > last):
                last = at
            if at and (not recent or at > recent['date'] or (at == recent['date'] and key == recent['key'])):
                recent = dict(title=d['title'], medal=tier_name(tier), date=at, at=date_text(at), key=key)
        won = [m for m in medals if m['won']]
        if not won and not config.get('ACHIEVEMENT_SHOW_LOCKED', True):
            continue
        target = next((m for m in medals if not m['won'] and not m['revoked'] and not m['blocked']), None)
        current = won[-1] if won else None
        focus = target or current or medals[0]
        complete = len(won) == len(medals)
        unavailable |= not target and not complete
        label, ratio, remaining = progress_text(key, value, focus['goal'], focus['hours'], seconds)
        percent = 100 if complete else min(100, int(ratio*100))
        grade = (current or focus)['rarity']
        status = ('complete' if complete else 'unavailable' if unavailable else 'earned' if won
                  else 'progress' if value or seconds else 'locked')
        cards.append(dict(key=key, title=d['title'], icon=d['icon'], status=status, medals=medals,
            current=current, target=target, focus=focus, rarity=grade, progress=label, remaining=remaining,
            percent=percent, visible=show and not unavailable, paid=xp_text(sum(earned.get(m['code'], (None, revoked.get(m['code'], 0)))[1]
            for m in medals)), recent=last.isoformat() if last else '', rank=TIERS.index(current['tier'])+1 if won else 0,
            fresh=bool(last and last >= now-timedelta(days=7)), recurring=d['recurring']))
    count = sum(counts.values())
    return dict(cards=cards, total=total, eligible=eligible, count=count, locked=locked, counts=counts,
                percent=int(100*count/eligible) if eligible else 0, recent=recent, show=show,
                xp=xp_text(total_units), rare=rare['enabled'], synced=date_text(state.through if state and state.source != 'manual' else None),
                prefs=(owner.achievement_preferences or {}) if owner else None, failed=failed)
