"""Telas contratadas são a base de cobrança. Só o acesso soma os adicionais."""
from flask import has_app_context
from sqlalchemy import func, select

from ...extensions import db
from ...models import RewardRedemption as R, agora_utc


def active_screens(now):
    return (R.reward_type == 'extra_screen_temp', R.status == 'completed',
            R.expires_at > now)


def extras(uids, session=None, now=None):
    if not uids or not has_app_context():
        return {}
    query = select(R.user_id, func.count()).where(R.user_id.in_(uids), *active_screens(
        now or agora_utc())).group_by(R.user_id)
    return dict((session or db.session).execute(query).all())


def effective_limit(uid, base, counts=None):
    if not base or base <= 0:
        return 0
    if counts is None:
        counts = extras([uid])
    return base + counts.get(str(uid), 0)


def composition(session, uid, base, now, exclude=None):
    """Identifica inclusive uma troca de bônus que mantém o mesmo total."""
    active = select(R.id).where(R.user_id == uid, *active_screens(now))
    if exclude is not None:
        active = active.where(R.id != exclude)
    ids = list(session.scalars(active.order_by(R.id)))
    return {'base': max(0, base or 0), 'bonuses': ids, 'limit': effective_limit(uid, base, {str(uid): len(ids)})}
