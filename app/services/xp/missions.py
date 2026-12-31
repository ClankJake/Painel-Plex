"""Progresso derivado apenas de reproduções elegíveis, nunca de prêmios."""
from collections import Counter
from datetime import date, timedelta
from flask_babel import gettext as _
from sqlalchemy import select, func

from ...models import XPEvent as E
from ...xp_settings import MISSIONS
from . import UNIT, notices
from .history import digest
from .intervals import epoch
from .mission_rules import Policies
from .rules import cap
from .seasons import local, midnight, periods, season_at


def labels():
    return dict(D_TIME=_('Minutos por dia'), D_EPISODE=_('Episódios por dia'), D_MOVIE=_('Filmes por dia'),
                W_TIME=_('Minutos por semana'), W_MOVIE=_('Filmes por semana'), W_EPISODE=_('Episódios por semana'),
                W_DAYS=_('Dias ativos na semana'), M_SEASON=_('Temporadas completas no mês'),
                M_MOVIE=_('Filmes por mês'), M_DAYS=_('Dias ativos no mês'),
                STREAK_SHORT=_('Sequência curta'), STREAK_LONG=_('Sequência longa'))


def periods_start(day):
    return dict(day=day, week=day-timedelta(days=day.weekday()), month=day.replace(day=1))


def activity(s, uid, start, end, policies):
    """Fluxo ordenado. Só os contadores dos períodos correntes ficam em memória."""
    rows = s.execute(select(E.occurred_at, E.watch_seconds, E.media_type, E.completed, E.details)
        .where(E.media_user_id == uid, E.event_type == 'play', E.estimated.is_(False),
               E.occurred_at >= midnight(start), E.occurred_at < midnight(end))
        .order_by(E.occurred_at, E.id).execution_options(yield_per=500))
    counters, starts = {}, {}
    last_active = run = None
    for at, seconds, media, complete, details in rows:
        if not seconds or not (details or {}).get('missions') or not policies.at(epoch(at)):
            continue
        date = local(at).date()
        for period, first in periods_start(date).items():
            if starts.get(period) != first:
                starts[period], counters[period] = first, Counter()
        daily, _ = policies.period(date)
        delta = Counter(seconds=seconds)
        if details.get('mission_completed', complete):
            delta[media] += 1
        if details.get('season'):
            delta['season'] += 1
        if last_active != date and counters['day']['seconds'] + seconds >= daily['XP_ACTIVE_MINUTES']*60:
            if last_active != date-timedelta(days=1):
                run = date
            last_active = date
            delta['days'] = 1
        for period in ('day','week','month'):
            counters[period].update(delta)
        if last_active:
            starts['streak'] = run
            counters['streak'] = Counter(days=(last_active-run).days+1)
        yield at, date, starts, counters


def progress(policies, date, starts, counters, names):
    for key, (period, metric, _, _) in MISSIONS.items():
        first = starts.get(period, date)
        rules, version = policies.period(first)
        if not rules:
            continue
        goal, reward = rules['XP_GOAL_'+key], rules['XP_REWARD_'+key]
        if not goal or not reward:
            continue
        bucket = counters.get(period, Counter())
        value = bucket['seconds']//60 if metric == 'minutes' else bucket[metric]
        yield dict(name=names[key], progress=value, goal=goal, reward=reward, done=value >= goal,
                   event_type='streak' if period == 'streak' else 'mission', version=version,
                   code=key, start=first.isoformat(), key=digest([key, first.isoformat()]))


def current(s, uid, c, now):
    if not c.get('XP_MISSIONS'):
        return []
    day = local(now).date()
    policies = Policies(c)
    starts, counters = {}, {}
    for _, _, starts, counters in activity(s, uid, day-timedelta(days=366), day+timedelta(days=1), policies):
        pass
    for period, first in periods_start(day).items():
        if starts.get(period) != first:
            starts[period], counters[period] = first, Counter()
    if 'streak' in starts and starts['streak']+timedelta(days=counters['streak']['days']) < day:
        del starts['streak'], counters['streak']
    return [{k: m[k] for k in ('name', 'progress', 'goal', 'reward', 'done')}
            for m in progress(policies, day, starts, counters, labels())]


def pending_days(s, uid, start, today, policies):
    # Contexto suficiente para todas as metas, inclusive 365 dias seguidos.
    # O instante da meta define a temporada mesmo em uma virada manual.
    names = labels()
    pending, previous = {}, None
    for at, day, starts, counters in activity(s, uid, start-timedelta(days=366),
                                              today+timedelta(days=1), policies):
        if day < start:
            continue
        if previous != day:
            if pending:
                yield previous, pending
            previous, pending = day, {}
        for m in progress(policies, day, starts, counters, names):
            if not m['done'] or m['code'] in pending:
                continue
            if m['event_type'] == 'streak':
                # Sem um novo dia ativo não há novo marco. Uma sequência
                # iniciada antes da janela de contexto já ultrapassou a meta.
                if not counters['day']['days'] or m['progress'] != m['goal']:
                    continue
            pending[m['code']] = (at, m)
    if pending:
        yield previous, pending


def award(s, p, state, c, now, season, touched, policies, past):
    from .ledger import credit, store_earn
    uid, today = p.media_user_id, local(now).date()
    # A primeira passagem cobre também as reproduções elegíveis da
    # versão anterior. Depois, basta o intervalo pendente e os atrasos.
    pending = select(func.min(E.occurred_at)).where(
        E.media_user_id == uid, E.event_type == 'play', E.occurred_at <= now,
        E.details['missions'].as_boolean().is_(True))
    if state.missions_through:
        pending = pending.where(E.occurred_at > state.missions_through)
    first = s.scalar(pending)
    if first or touched:
        start = min(first or now, touched or now)
        for day, due in pending_days(s, uid, local(start).date(), today, policies):
            lower, upper = periods(midnight(day))['day']
            known = set(s.scalars(select(E.event_id).where(E.media_user_id == uid,
                E.event_id.in_([m['key'] for _, m in due.values()]))))
            due = [(at, m) for at, m in due.values() if m['key'] not in known]
            if not due:
                continue
            used, bonuses = s.execute(select(func.sum(E.total_units), func.sum(E.bonus_units)).where(
                E.media_user_id == uid, E.occurred_at >= lower, E.occurred_at < upper,
                E.event_type.in_(['play', 'mission', 'streak', 'achievement']))).one()
            used, bonuses = used or 0, bonuses or 0
            for at, m in due:
                if m['event_type'] == 'streak' and already_paid(s, uid, at, m):
                    continue
                units = m['reward'] * UNIT
                policy = policies.at(epoch(at))
                if policy['XP_PROTECT'] and policy['XP_MISSIONS_CAPPED']:
                    units = cap(cap(units, policy['XP_DAILY'], used), policy['XP_DAILY_BONUS'], bonuses)
                used += units
                bonuses += units
                target = season_at(at, season, past)
                active = target is season and (season is not None or not c.get('XP_RESET_ENABLED'))
                competitive = active or (target and target.status == 'closing')
                credit(p, state, units, units if active else 0)
                store_earn(s, uid, c, m['event_type'], m['key'], units, at, season)
                s.add(E(media_user_id=uid, source='xp', event_id=m['key'], event_type=m['event_type'],
                        occurred_at=at, bonus_units=units, total_units=units, season_units=units if competitive else 0,
                        season_id=target.id if target else None, rule_version=m['version'], reason=m['name'],
                        details={'code': m['code'], 'goal': m['goal'], 'start': m['start'],
                                 'limit': units < m['reward'] * UNIT,
                                 'limited_units': m['reward'] * UNIT - units,
                                 'components': {m['event_type'] + '_bonus': units}}))
                if state.synced_at and day == today and units and c.get('XP_MISSIONS'):
                    notices.queue(s, c, p, m['event_type'].upper(), target, event=m['key'], mission_name=m['name'], xp_reward=units//UNIT)
            s.flush()
    state.missions_through = max(state.missions_through or now, now)


def already_paid(s, uid, at, mission):
    """Um atraso pode estender para trás uma sequência que já pagou o marco."""
    first = date.fromisoformat(mission['start'])
    day = local(at).date()
    rows = s.execute(select(E.occurred_at, E.details).where(E.media_user_id == uid,
        E.event_type == 'streak', E.occurred_at >= midnight(first),
        E.occurred_at < midnight(day+timedelta(days=366))))
    for when, details in rows:
        if details['code'] != mission['code']:
            continue
        previous = (date.fromisoformat(details['start']) if details.get('start') else
                    local(when).date()-timedelta(days=details['goal']-1))
        if previous <= day:
            return True
    return False
