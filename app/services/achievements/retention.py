"""Compactação opcional. Conserva a identidade original de cada evento."""
from datetime import timedelta
from sqlalchemy import func, select, update, tuple_

from ...extensions import db
from ...models import AchievementPlay as Play, AchievementState as State, XPClosingSync, XPSeason, Task
from ..xp.intervals import epoch
from ..xp.ledger import transaction
from .definitions import number, server_key
from .service import lookback

JOB = 'achievement_retention'


def scope(config):
    return (State.media_user_id == Play.media_user_id) & (State.server_key == server_key(config))


def eligible(s, config, now):
    days = number(config, 'RETENTION_DAYS', 0, low=0, high=36500)
    # Inclui mês civil, ciclo anterior, contexto para retomadas e margem
    # para o fuso e a sobreposição de busca. Nunca reduz a janela configurada.
    span = lookback(config)
    guard = max(timedelta(days=31), span) + span + timedelta(days=3)
    cutoff = now - max(timedelta(days=days), guard)
    first = s.scalar(select(func.min(XPSeason.start_date)).where(
        (XPSeason.active == 1) | (XPSeason.status != 'closed') | (XPSeason.end_date > cutoff)))
    if first:
        cutoff = min(cutoff, first-span-timedelta(days=2))
    return select(Play.media_user_id, Play.event_id).join(State, scope(config)).where(
        Play.archived.is_(False), Play.started < epoch(cutoff), State.source != 'manual',
        State.through >= now-timedelta(days=1), State.reviewed_at >= now-timedelta(days=1),
        State.checked_at == State.through,
        ~select(XPClosingSync.season_id).where(XPClosingSync.media_user_id == State.media_user_id).exists())


def inspect(config, now):
    s = db.session
    count, first, size = s.execute(select(func.count(), func.min(Play.started),
        func.sum(func.length(func.cast(Play.evidence, db.LargeBinary)))).join(State, scope(config))
        .where(Play.archived.is_(False))).one()
    last = s.scalar(select(func.max(Task.completed_at)).where(Task.name == JOB, Task.payload == server_key(config)))
    return dict(count=count, oldest=first, size=size or 0, last=last,
                eligible=s.scalar(select(func.count()).select_from(eligible(s, config, now).subquery())))


def maintain(config, now, size=200, *, users=None):
    if not number(config, 'RETENTION_DAYS', 0, low=0, high=36500):
        return 0
    with transaction() as s:
        if s.scalar(select(Task.id).where(Task.name == 'achievement_review', Task.status.in_(['pending','running']))):
            return 0
        keys = eligible(s, config, now)
        if users is not None:
            keys = keys.where(Play.media_user_id.in_(users))
        keys = keys.limit(size)
        n = s.execute(update(Play).where(tuple_(Play.media_user_id, Play.event_id).in_(keys))
            .values(archived=True, evidence={'archived':True})
            .execution_options(synchronize_session=False)).rowcount
        s.add(Task(name=JOB, status='completed', payload=server_key(config), started_at=now,
                   completed_at=now, progress_current=n, progress_total=n))
    return n
