"""Raridade por medalha. Só números agregados saem do serviço."""
import logging
from uuid import uuid4

from sqlalchemy import event, func, inspect, or_, select
from sqlalchemy.orm import Session

from ...extensions import cache, db
from ...models import AchievementState as State, UnlockedAchievement as Medal, UserProfile as Profile
from ..xp.history import digest
from ..xp.rules import choices
from .definitions import definitions, number, server_key

GENERATION = 'achievements:rarity:version'
SYSTEM_IDS = ('0', '-1', 'system')


def classification(holders, eligible):
    if not eligible:
        return None
    for minimum, label in [(50, 'common'), (25, 'uncommon'), (10, 'rare'), (5, 'epic')]:
        if holders * 100 >= minimum * eligible:
            return label
    return 'legendary'


@event.listens_for(Medal, 'after_insert')
@event.listens_for(Medal, 'after_update')
@event.listens_for(Medal, 'after_delete')
@event.listens_for(Profile, 'after_insert')
@event.listens_for(Profile, 'after_delete')
def changed(mapper, connection, row):
    inspect(row).session.info['achievement_changed'] = True


@event.listens_for(Profile, 'after_update')
def track_profile(mapper, connection, row):
    attrs = inspect(row).attrs
    if any(attrs[k].history.has_changes() for k in (
            'media_user_id', 'status', 'username', 'media_server_type', 'trial_end_date', 'expiration_date')):
        changed(mapper, connection, row)


@event.listens_for(Session, 'after_commit')
def invalidate(session):
    if not session.in_nested_transaction() and session.info.pop('achievement_changed', False):
        try:
            cache.set(GENERATION, uuid4().hex, timeout=0)
        except Exception:
            logging.getLogger(__name__).warning('Falha ao invalidar a raridade.')


@event.listens_for(Session, 'after_rollback')
def discard(session):
    if not session.in_nested_transaction():
        session.info.pop('achievement_changed', None)


def population(config):
    uid = Profile.media_user_id
    server = config.get('MEDIA_SERVER_TYPE', 'plex').lower()
    query = select(uid).outerjoin(State, State.media_user_id == uid).where(
        Profile.status == 'active', uid.not_in(SYSTEM_IDS),
        or_(Profile.media_server_type.is_(None), func.lower(Profile.media_server_type) == server),
        or_(State.server_key.is_(None), State.server_key == server_key(config)))
    excluded = choices(config, 'XP_SKIP_USERS')
    if excluded:
        query = query.where(uid.not_in(excluded), Profile.username.not_in(excluded))
    if config.get('XP_PROTECT'):
        if config.get('XP_SKIP_ADMIN'):
            query = query.where(uid != str(config.get('ADMIN_USER_ID')))
        if config.get('XP_SKIP_TESTS'):
            query = query.where(or_(Profile.trial_end_date.is_(None), Profile.expiration_date.is_not(None)))
    return query.subquery()


def report(config):
    if not config.get('ACHIEVEMENT_ENABLED', True) or not config.get('ACHIEVEMENT_RARITY_ENABLED', True):
        return dict(enabled=False, medals={})
    filters = [config.get(key) for key in ('XP_PROTECT', 'XP_SKIP_USERS', 'XP_SKIP_ADMIN',
                                        'XP_SKIP_TESTS', 'ADMIN_USER_ID', 'ACHIEVEMENT_DISABLED')]
    minimum = number(config, 'RARITY_MIN_USERS', 5)
    filters.append(minimum)
    generation = cache.get(GENERATION)
    if not generation:
        generation = uuid4().hex
        cache.set(GENERATION, generation, timeout=0)
    key = 'achievements:rarity:' + digest([server_key(config), filters, generation])
    result = cache.get(key)
    if result is not None:
        return result
    eligible = population(config)
    total = db.session.scalar(select(func.count()).select_from(eligible))
    counts = dict(db.session.execute(select(Medal.achievement_id, func.count(func.distinct(Medal.media_user_id)))
        .join(eligible, eligible.c.media_user_id == Medal.media_user_id)
        .where(Medal.revoked_at.is_(None)).group_by(Medal.achievement_id)).all())
    medals = {}
    for name, definition in definitions(config).items():
        for tier in definition['levels']:
            identifier = f'{name}_{tier}'
            count = counts.get(identifier, 0)
            medals[identifier] = dict(eligible=total, holders=count,
                                     percent=round(100 * count / total, 2) if total else 0,
                                     rarity=classification(count, total) if total >= minimum and count else None)
    result = dict(enabled=True, medals=medals)
    cache.set(key, result, timeout=300)
    return result
