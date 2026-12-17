"""Regras só para eventos inéditos. As decisões fazem parte do extrato."""
from datetime import timedelta
from decimal import Decimal
from sqlalchemy import select, func

from ...models import XPEvent as E
from . import UNIT
from .seasons import periods


def score(item, config):
    rate = Decimal(str(config.get('XP_PER_MINUTE_WATCHED', 1)))
    if not rate.is_finite() or not 0 <= rate <= 100000:
        raise ValueError('Taxa inválida')
    seconds = int(item['duration'])
    if config.get('XP_PROTECT') and not config.get('XP_PAUSES', True):
        seconds += max(0, int(item.get('paused_counter') or 0))
    percent = Decimal(str(item.get('percent_complete') or 0))
    if not percent.is_finite() or percent < 0:
        raise ValueError('Conclusão inválida')
    completed = percent >= config.get('XP_COMPLETION_THRESHOLD_PERCENT', 90)
    base = int(rate * 1000000 * seconds)
    bonus = config.get('XP_BONUS_PER_COMPLETED_ITEM', 20)
    if config.get('XP_BALANCED'):
        completed = completed and not item.get('estimated')
        runtime = int(item.get('runtime') or item.get('media_duration') or 0)
        episode = config.get('XP_SHORT', 5) if 0 < runtime < 900 else config.get('XP_EPISODE', 10)
        bonus = {'movie': config.get('XP_MOVIE', 30), 'episode': episode}.get(item.get('media_type'), 0)
    return seconds, completed, base, bonus * UNIT if completed else 0


def choices(c, key):
    return {v.strip() for v in c.get(key, '').split(',') if v.strip()}


def cap(value, limit, used):
    return min(value, max(0, limit * UNIT - used)) if limit else value


class Rules:
    def __init__(self, session, profile, config):
        self.s, self.p, self.c = session, profile, config
        self.owner = E.media_user_id == profile.media_user_id
        self.day = None
        self.enabled = config.get('XP_PROTECT')
        self.watch = config.get('XP_BALANCED') or self.enabled

    def start_day(self, at):
        start, end = self.day = periods(at)['day']
        self.used, self.bonus, self.count = self.s.execute(select(
            func.coalesce(func.sum(E.total_units), 0), func.coalesce(func.sum(E.bonus_units), 0),
            func.count(E.id)).where(self.owner, E.occurred_at >= start, E.occurred_at < end,
                                    E.event_type.in_(['play', 'mission', 'streak'] if
                                        self.c.get('XP_MISSIONS_CAPPED', True) else ['play']))).one()

    def exclude(self, item, seconds):
        c, p = self.c, self.p
        libraries = {str(item.get(k) or '') for k in ('library', 'section_id', 'library_name')}
        included = choices(c, 'XP_LIBRARIES')
        if (included and not libraries & included) or (self.enabled and libraries & choices(c, 'XP_SKIP_LIBRARIES')):
            return 'library'
        if {p.media_user_id, p.username} & choices(c, 'XP_SKIP_USERS'):
            return 'user'
        if self.enabled:
            if c.get('XP_SKIP_ADMIN') and str(c.get('ADMIN_USER_ID')) == p.media_user_id:
                return 'admin'
            if c.get('XP_SKIP_TESTS') and p.trial_end_date and not p.expiration_date:
                return 'trial'
            minimum = c.get('XP_MINUTES', 5) * 60
            runtime = int(item.get('runtime') or item.get('media_duration') or
                          (seconds if item.get('estimated') else 0))
            if seconds < min(minimum, runtime or minimum):
                return 'minimum'
        if not seconds:
            return 'empty'

    def prepare(self, batch):
        self.items, self.intervals = {}, []
        if not self.enabled:
            return
        keys = {str(item.get('rating_key')) for _, _, item in batch if item.get('rating_key')}
        if keys:
            for key, at, bonus in self.s.execute(select(E.rating_key, E.occurred_at, E.bonus_units)
                    .where(self.owner, E.event_type == 'play', E.rating_key.in_(keys))):
                self.items.setdefault(key, []).append((at, bonus))
        if self.c.get('XP_OVERLAP', True) or self.c.get('XP_FLAG', True):
            start, end = batch[0][0], batch[-1][0]
            for t, seconds in self.s.execute(select(E.occurred_at, E.watch_seconds).where(
                    self.owner, E.event_type == 'play', E.estimated.is_(False),
                    E.occurred_at >= start - timedelta(days=2), E.occurred_at < end + timedelta(days=2))):
                self.intervals.append((t, t + timedelta(seconds=seconds)))

    def evaluate(self, item, at):
        if item.get('removed'):
            return 0, False, 0, 0, 'removed', {}
        seconds, complete, base, bonus = score(item, self.c)
        reason = self.exclude(item, seconds)
        details = {}
        c = self.c
        key = str(item.get('rating_key') or '')
        if self.watch and (not self.day or at >= self.day[1]):
            self.start_day(at)
        if self.enabled and not reason:
            previous = self.items.get(key, [])
            if previous and not c.get('XP_REWATCH', True):
                reason = 'rewatch'
            cooldown = timedelta(days=c.get('XP_COOLDOWN_DAYS', 30))
            if any(b and (not c.get('XP_REPEAT_BONUS', True) or abs(t-at) < cooldown) for t, b in previous):
                bonus = 0
                details['repeat'] = True
            if not item.get('estimated'):
                end = at + timedelta(seconds=seconds)
                if any(a < end and b > at for a, b in self.intervals):
                    if c.get('XP_OVERLAP', True):
                        reason = 'overlap'
                    if c.get('XP_FLAG', True):
                        details['flag'] = 'overlap'
                if seconds > 43200 and c.get('XP_FLAG', True):
                    details['flag'] = 'duration'
                if not reason:
                    self.intervals.append((at, end))
        if reason:
            return 0, False, 0, 0, reason, details
        if complete and item.get('media_type') == 'episode' and not item.get('estimated'):
            details.update(self.collections.completed(item))
        if c.get('XP_BALANCED'):
            if details.get('season'):
                bonus += c.get('XP_SEASON_BONUS', 100) * UNIT
            if details.get('series'):
                bonus += c.get('XP_SERIES', 300) * UNIT
            if not self.count:
                bonus += c.get('XP_FIRST', 10) * UNIT
                details['first'] = True
        if self.enabled:
            original = base + bonus
            base = cap(base, c.get('XP_DAILY', 600), self.used)
            bonus = cap(bonus, c.get('XP_DAILY_BONUS'), self.bonus)
            bonus = cap(bonus, c.get('XP_DAILY', 600), self.used + base)
            if key:
                self.items.setdefault(key, []).append((at, bonus))
            if base + bonus < original:
                details['limit'] = True
        if self.watch:
            self.used += base + bonus
            self.bonus += bonus
            self.count += 1
        return seconds, complete, base, bonus, None, details
