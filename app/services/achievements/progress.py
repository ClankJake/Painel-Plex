"""Projeção de leitura e registro cumulativo das medalhas."""
from flask_babel import gettext as _
from sqlalchemy import select

from ...extensions import db
from ...models import AchievementState, Notification, UnlockedAchievement
from .definitions import definitions, description, number


def iso(at):
    return at.isoformat() + 'Z' if at else None


def snapshot(key, definition, bounds, config, zone):
    start, end = bounds
    data = dict(period=definition['period'], start=iso(start), end=iso(end),
                days=definition['days'], timezone=str(zone))
    if key == 'permanent':
        return data
    if key in ('night_owl', 'weekend_warrior'):
        data['session_minutes'] = number(config, 'SESSION_MINUTES', 15, high=1440)
    else:
        data['completion_percent'] = number(config, 'COMPLETION_PERCENT', 85, high=100)
    if key == 'night_owl':
        data.update(owl_start=number(config, 'OWL_START', 2, low=0, high=23),
                    owl_end=number(config, 'OWL_END', 5, low=0, high=24))
    if key == 'pioneer':
        data['hours'] = number(config, 'PIONEER_WINDOW_HOURS', 48)
    return data


def award(session, profile, catalog, evaluations, now):
    """Grava todos os degraus e avisa só o mais alto de cada categoria no lote."""
    uid = profile.media_user_id
    known = {row.achievement_id: row for row in session.scalars(
        select(UnlockedAchievement).where(UnlockedAchievement.media_user_id == uid))}
    changed = False
    for key, definition in catalog.items():
        inherited = None
        notice = None
        for tier, goal in reversed(definition['levels'].items()):
            identifier = f'{key}_{tier}'
            if identifier in known:
                inherited = known[identifier]
                continue
            rule = next((data[key] for data in evaluations
                         if key in data and data[key]['value'] >= goal), None)
            if inherited is None and rule is None:
                continue
            legacy = inherited is not None and inherited.achievement_id in known
            criteria = None
            if not legacy:
                criteria = dict(rule or inherited.criteria, goal=goal)
                criteria.pop('goals', None)
                criteria.pop('active_days', None)
                criteria.pop('value', None)
            medal = UnlockedAchievement(
                media_user_id=uid, username=profile.username, achievement_id=identifier,
                unlocked_at=inherited.unlocked_at if legacy else now, criteria=criteria)
            session.add(medal)
            changed = True
            if not legacy and not notice:
                notice = tier
            if not inherited:
                inherited = medal
        # O aviso de subida de nível já cobre a categoria permanente.
        if notice and key != 'permanent':
            label = dict(bronze=_('Bronze'), silver=_('Prata'), gold=_('Ouro'))[notice]
            session.add(Notification(media_user_id=uid, category='success', link='/statistics',
                message=_('Nova conquista desbloqueada: %(title)s (%(level)s)!',
                          title=definition['title'], level=label)))
    return changed


def read(uid, config, manager):
    if not manager:
        return dict(achievements=[], achievement_progress={})
    catalog = definitions(config)
    from ..data_manager import DataManager
    if isinstance(manager, DataManager):
        rows = db.session.scalars(select(UnlockedAchievement).where(
            UnlockedAchievement.media_user_id == uid).order_by(UnlockedAchievement.id))
        medals = [(r.achievement_id, r.unlocked_at, r.criteria) for r in rows]
        state = db.session.get(AchievementState, uid)
    else:
        medals = [(key, None, None) for key in manager.get_unlocked_achievements(uid)]
        state = None
    result = []
    for identifier, at, criteria in medals:
        key, _, tier = identifier.rpartition('_')
        if key in catalog and tier in catalog[key]['levels']:
            item = catalog[key]
            rule = criteria or dict(goal=item['levels'][tier])
            result.append(dict(id=identifier, title=item['title'], description=description(key, rule),
                               icon=item['icon'], level=tier, unlocked_at=iso(at), criteria=criteria))
    return dict(achievements=result, achievement_progress=state.progress if state else {})
