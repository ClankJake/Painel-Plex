"""Progresso derivado apenas de reproduções elegíveis, nunca de prêmios."""
from collections import Counter, defaultdict
from datetime import timedelta
from flask_babel import gettext as _
from sqlalchemy import select, func

from ...models import XPEvent as E
from ...xp_settings import MISSIONS
from . import UNIT, notices
from .history import digest
from .rules import cap
from .seasons import local, midnight, periods, season_at


def labels():
    return dict(D_TIME=_('Minutos por dia'), D_EPISODE=_('Episódios por dia'), D_MOVIE=_('Filmes por dia'),
                W_TIME=_('Minutos por semana'), W_MOVIE=_('Filmes por semana'), W_EPISODE=_('Episódios por semana'),
                W_DAYS=_('Dias ativos na semana'), M_SEASON=_('Temporadas completas no mês'),
                M_MOVIE=_('Filmes por mês'), M_DAYS=_('Dias ativos no mês'),
                STREAK_SHORT=_('Sequência curta'), STREAK_LONG=_('Sequência longa'))


def activity(s, uid, start, end, c, moments=None):
    counts = defaultdict(Counter)
    running = defaultdict(Counter)
    rows = s.execute(select(E.occurred_at, E.watch_seconds, E.media_type, E.completed, E.details)
        .where(E.media_user_id == uid, E.event_type == 'play', E.occurred_at >= midnight(start),
               E.occurred_at < midnight(end)).order_by(E.occurred_at, E.id).execution_options(yield_per=500))
    for at, seconds, media, complete, details in rows:
        if not (details or {}).get('missions'):
            continue
        date = local(at).date()
        day = counts[date]
        delta = Counter(seconds=seconds)
        if complete:
            delta[media] += 1
        if details.get('season'):
            delta['season'] += 1
        if not day['days'] and day['seconds'] + seconds >= c.get('XP_ACTIVE_MINUTES', 5)*60:
            delta['days'] = 1
        day.update(delta)
        if moments is not None:
            # Uma virada manual pode dividir o dia. Atribua cada missão ao
            # instante em que o último requisito foi atingido.
            week, month = date.isocalendar()[:2], (date.year, date.month)
            totals = {'day': day, 'week': running['week', week], 'month': running['month', month]}
            totals['week'].update(delta)
            totals['month'].update(delta)
            for key, (period, metric, default, _) in MISSIONS.items():
                if period == 'streak':
                    reached = day['days']
                else:
                    bucket = totals[period]
                    value = bucket['seconds']//60 if metric == 'minutes' else bucket[metric]
                    reached = value >= c.get('XP_GOAL_'+key, default)
                if reached:
                    moments.setdefault((date, key), at)
    return counts


def progress(c, counts, date):
    start = dict(day=date, week=date-timedelta(days=date.weekday()), month=date.replace(day=1))
    yesterday = date - timedelta(days=1)
    streak = 0
    cursor = date if counts[date]['days'] else yesterday
    while counts[cursor]['days'] and streak < 366:
        streak += 1
        cursor -= timedelta(days=1)
    start['streak'] = cursor + timedelta(days=1)
    names = labels()
    for key, (period, metric, default, amount) in MISSIONS.items():
        goal, reward = c.get('XP_GOAL_'+key, default), c.get('XP_REWARD_'+key, amount)
        if not goal or not reward:
            continue
        first = start[period]
        if period == 'streak':
            value = streak
        else:
            total = sum((counts[date-timedelta(days=i)] for i in range((date-first).days+1)), Counter())
            value = total['seconds']//60 if metric == 'minutes' else total[metric]
        yield dict(name=names[key], progress=value, goal=goal, reward=reward, done=value >= goal,
                   event_type='streak' if period == 'streak' else 'mission',
                   code=key, start=first.isoformat(), key=digest([key, first.isoformat()]))


def current(s, uid, c, now):
    if not c.get('XP_MISSIONS'):
        return []
    day = local(now).date()
    counts = activity(s, uid, day-timedelta(days=366), day+timedelta(days=1), c)
    return [{k: m[k] for k in ('name', 'progress', 'goal', 'reward', 'done')}
            for m in progress(c, counts, day)]


def award(s, p, state, c, now, season, touched, version, past):
    from .ledger import credit
    uid, today = p.media_user_id, local(now).date()
    # Uma importação não concede anos de missões retroativas.
    start = max(min(touched), today - timedelta(hours=c.get('XP_LOOKBACK_HOURS', 48)+23))
    for old in past:
        if old.status == 'closing':
            start = min(start, max(min(touched), local(old.start_date).date()))
    moments = {}
    counts = activity(s, uid, start-timedelta(days=366), today+timedelta(days=1), c, moments)
    streaks = {}
    for date, details in s.execute(select(E.occurred_at, E.details).where(
            E.media_user_id == uid, E.event_type == 'streak', E.occurred_at >= midnight(start-timedelta(days=366)))
            .order_by(E.occurred_at)):
        streaks[(details or {}).get('code')] = local(date).date()
    for i in range((today-start).days+1):
        day = start + timedelta(days=i)
        if not counts[day]['seconds']:
            continue
        at = midnight(day)
        due = [m for m in progress(c, counts, day) if m['done']]
        if not due:
            continue
        known = set(s.scalars(select(E.event_id).where(E.media_user_id == uid,
                                                       E.event_id.in_([m['key'] for m in due]))))
        lower, upper = periods(at)['day']
        used, bonuses = s.execute(select(func.sum(E.total_units), func.sum(E.bonus_units)).where(
            E.media_user_id == uid, E.occurred_at >= lower, E.occurred_at < upper,
            E.event_type.in_(['play', 'mission', 'streak']))).one()
        used, bonuses = used or 0, bonuses or 0
        for m in due:
            if m['key'] in known:
                continue
            if m['event_type'] == 'streak':
                previous = streaks.get(m['code'])
                if previous and (previous.isoformat() >= m['start'] or
                                 (m['progress'] == 366 and (day-previous).days <= 366)):
                    continue
                streaks[m['code']] = day
            units = m['reward'] * UNIT
            if c.get('XP_PROTECT') and c.get('XP_MISSIONS_CAPPED', True):
                units = cap(cap(units, c.get('XP_DAILY', 600), used), c.get('XP_DAILY_BONUS'), bonuses)
            used += units
            bonuses += units
            at = moments.get((day, m['code']), midnight(day))
            target = season_at(at, season, past)
            active = target is season and (season is not None or not c.get('XP_RESET_ENABLED'))
            competitive = active or (target and target.status == 'closing')
            credit(p, state, units, units if active else 0)
            s.add(E(media_user_id=uid, source='xp', event_id=m['key'], event_type=m['event_type'],
                    occurred_at=at, bonus_units=units, total_units=units, season_units=units if competitive else 0,
                    season_id=target.id if target else None, rule_version=version, reason=m['name'],
                    details={'code': m['code'], 'goal': m['goal'],
                             'components': {m['event_type'] + '_bonus': units}}))
            if state.synced_at and day == today and units:
                notices.queue(s, c, p, m['event_type'].upper(), target, mission_name=m['name'], xp_reward=units//UNIT)
        s.flush()
