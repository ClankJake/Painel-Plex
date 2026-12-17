"""Histórico das opções de missões. A API pública não pode editar as versões."""
from bisect import bisect_right
from datetime import timezone
from functools import lru_cache

from ...xp_settings import DEFAULTS, EXISTING
from .history import digest
from .seasons import midnight

KEYS = {'XP_MISSIONS', 'XP_ACTIVE_MINUTES', 'XP_MISSIONS_CAPPED', 'XP_PROTECT',
        'XP_DAILY', 'XP_DAILY_BONUS', 'XP_COMPLETION_THRESHOLD_PERCENT'}
KEYS.update(k for k in DEFAULTS if k.startswith(('XP_GOAL_', 'XP_REWARD_')))


def snapshot(c):
    return {k: c.get(k, DEFAULTS.get(k, EXISTING.get(k))) for k in KEYS}


def record(old, new, now):
    before, after = snapshot(old), snapshot(new)
    if before == after or not (before['XP_MISSIONS'] or after['XP_MISSIONS']):
        return
    history = list(old.get('XP_MISSION_HISTORY') or [])
    if not history and before['XP_MISSIONS']:
        history.append(dict(start=old.get('XP_MISSIONS_SINCE', 0), rules=before))
    if not before['XP_MISSIONS']:
        new['XP_MISSIONS_SINCE'] = now
    history.append(dict(start=now, rules=after))
    new['XP_MISSION_HISTORY'] = history


class Policies:
    def __init__(self, c):
        history = c.get('XP_MISSION_HISTORY') or [dict(start=c.get('XP_MISSIONS_SINCE', 0), rules=snapshot(c))]
        self.starts = [entry['start'] for entry in history]
        self.rules = [entry['rules'] if entry['rules']['XP_MISSIONS'] else None for entry in history]
        self.versions = [digest(r) if r else None for r in self.rules]
        self.period = lru_cache(maxsize=128)(self._period)

    def index(self, timestamp):
        return bisect_right(self.starts, timestamp)-1

    def at(self, timestamp):
        index = self.index(timestamp)
        return self.rules[index] if index >= 0 else None

    def _period(self, first):
        # Congela a meta e o prêmio no começo do período, ou na primeira
        # ativação dentro dele. Desativações interrompem a elegibilidade.
        ts = midnight(first).replace(tzinfo=timezone.utc).timestamp()
        i = max(0, self.index(ts))
        while i < len(self.rules) and not self.rules[i]:
            i += 1
        if i < len(self.rules):
            return self.rules[i], self.versions[i]
        return {}, None
