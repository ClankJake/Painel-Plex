"""O monitor lê apenas dados locais. Uma página tem no máximo 25 perfis."""
import json
from datetime import datetime, timedelta, timezone
from sqlalchemy import select, func, case, literal, distinct

from ... import extensions
from ...extensions import db, cache
from ...models import UserProfile as P, XPAccount as A, XPClosingSync as Pending, XPEvent as E
from ...models import XPSeason, XPSyncStatus as S, XPDelivery as D, Task
from ..tautulli.stats_handler import get_level_info
from . import seasons, UNIT
from .diagnostics import CACHE, FAILURES, messages


def iso(at):
    return at.isoformat()+'Z' if at else None


def count(condition):
    return func.count(case((condition, 1)))


def activity(now, refresh):
    periods = seasons.periods(now)
    start = periods['month'][0]
    key = start.isoformat(), periods['day'][0].isoformat()
    saved = None if refresh else cache.get(CACHE)
    if saved and saved[0] == key:
        return saved[1]
    month = E.occurred_at >= start
    sums = [func.sum(case(((E.occurred_at >= a) & (E.occurred_at < b), E.total_units), else_=0))
            for a,b in periods.values()]
    values = db.session.execute(select(*sums, count(month), count(month & (E.event_type == 'ignored')),
        count(month & (E.details['overlap_seconds'].as_integer() > 0)),
        count(month & (E.details['missing'].as_boolean().is_(True) | (E.reason == 'removed'))),
        func.count(distinct(case((month & E.details['limit'].as_boolean().is_(True), E.media_user_id)))),
        count(month & (E.event_type == 'mission'))).where(
            E.occurred_at >= min(a for a,b in periods.values()),
            E.event_type.not_in(['opening', 'adjustment']))).one()
    result = dict(zip(periods, [int(n or 0)//UNIT for n in values[:3]]))
    result.update(zip(['processed','ignored','overlap','missing','limited','missions'], values[3:]))
    cache.set(CACHE, (key, result), timeout=20)
    return result


def batch(now, c):
    from ...scheduler import xp_trigger, get_app_timezone
    general = (Task.name == 'xp_batch') | ((Task.name == 'xp') & (
        Task.result.contains('"general": true') |
        (Task.payload.contains('"action": "sync"') & Task.payload.contains('"user": null'))))
    task = db.session.scalar(select(Task).where(general).order_by(Task.created_at.desc()).limit(1))
    last = db.session.scalar(select(func.max(Task.completed_at)).where(general))
    upcoming = None
    if c.get('XP_ENABLED', True):
        job = extensions.scheduler.get_job('sync_xp_job') if extensions.scheduler else None
        upcoming = getattr(job, 'next_run_time', None)
        # Nos outros workers o agendador não está rodando. Para horários
        # fixos usamos a mesma regra, para intervalos o último lote do líder.
        if not upcoming and c.get('XP_SYNC_HOURS', 24) == 24:
            upcoming = xp_trigger(c, get_app_timezone()).get_next_fire_time(None, now.replace(tzinfo=timezone.utc))
        if not upcoming:
            saved = db.session.scalar(select(Task.result).where(Task.name == 'xp_batch')
                                      .order_by(Task.created_at.desc()).limit(1))
            value = json.loads(saved or '{}').get('next')
            if value:
                upcoming = datetime.fromisoformat(value)
    due = upcoming.astimezone(timezone.utc).replace(tzinfo=None) if upcoming else None
    schedule = dict(last=iso(last), next=iso(due) if due and due > now else None)
    if not task:
        return None, schedule
    info = json.loads(task.result or '{}')
    start = datetime.fromisoformat(info['began']) if info.get('began') else task.started_at or task.created_at
    state = task.status
    if state == 'running' and now-start > timedelta(hours=2) and task.name == 'xp_batch':
        state = 'interrupted'
    done, total, failed = task.progress_current, task.progress_total, info.get('failed',0)
    return dict(state=state, done=done, total=total, success=max(0,done-failed), failed=failed,
                elapsed=max(0,int(((task.completed_at or now)-start).total_seconds())),
                percent=min(100,100*done//total) if total else 0), schedule


def overview(c, args, offset, now, permanent, seasonal):
    pending = select(Pending.media_user_id, func.count().label('n'),
                     func.min(Pending.next_attempt).label('retry')).join(
                         XPSeason, XPSeason.id == Pending.season_id
                     ).where(XPSeason.status == 'closing').group_by(Pending.media_user_id).subquery()
    stale = (S.state == 'running') & (S.attempted_at < now-timedelta(hours=2))
    state = case((stale,'temporary'), (S.state.is_not(None),S.state),
                 (A.synced_at.is_not(None),'synced'), else_='waiting') if c.get('XP_ENABLED', True) else literal('disabled')
    waiting = func.coalesce(S.counters['pending'].as_integer(),0) + func.coalesce(pending.c.n,0)
    uid = P.media_user_id

    def query(*fields):
        return select(*fields).select_from(P).outerjoin(A).outerjoin(S, S.media_user_id == uid).outerjoin(
            pending, pending.c.media_user_id == uid)

    stats = dict(activity(now, args.get('refresh') == '1'))
    totals = db.session.execute(query(func.count(),count(state.in_(['synced','warnings'])),
        count(state.in_(FAILURES)),count(waiting > 0),func.sum(S.counters['duplicates'].as_integer()),
        count(state == 'running'))).one()
    stats.update(zip(['users','synced','errors','pending','duplicates','running'],[int(x or 0) for x in totals]))
    stats['notices'] = db.session.scalar(select(func.count()).select_from(D).where(
        D.status.in_(['failed','uncertain','retry'])))
    stats['closing'] = db.session.scalar(select(func.count()).select_from(XPSeason).where(XPSeason.status=='closing'))
    season = seasons.current() if c.get('XP_RESET_ENABLED') else None
    task, schedule = batch(now, c)
    q = query(P, A, S, state, waiting, pending.c.retry)
    if name := args.get('q','').strip()[:100]:
        q = q.where(func.lower(P.username).contains(name.lower(), autoescape=True))
    if args.get('state'):
        q = q.where(state == args['state'])
    order = {'xp':P.lifetime_xp.desc(), 'season':P.xp.desc(), 'synced':A.synced_at.desc(),
             'pending':waiting.desc()}.get(args.get('sort'), P.username)
    records = db.session.execute(q.order_by(order,uid).offset(offset).limit(26)).all()
    rows = []
    labels = messages()
    for p, a, status, value, n, retry in records[:25]:
        code = status.code if status else None
        if status and status.state == 'running' and value == 'temporary':
            code = 'interrupted'
        rows.append(dict(id=p.media_user_id, username=p.username, xp=p.lifetime_xp,
            level=get_level_info(p.lifetime_xp, permanent)['level_number'],
            season_xp=p.xp if season else None,
            season_level=get_level_info(p.xp,seasonal)['level_number'] if season else None,
            state=value, pending=n, synced=iso(a.synced_at) if a else None,
            attempted=iso(status.attempted_at) if status else None, source=status.source if status else a.source if a else None,
            failures=status.failures if status else 0, retry=iso(retry) or schedule['next'],
            code=code, message=labels.get(code), counters=dict(status.counters or {}) if status else {}))
    return dict(success=True, stats=stats, rows=rows, more=len(records)>25, task=task, schedule=schedule,
                season=season.name if season else None)
