"""Opções só de XP. A ausência delas mantém o modelo original."""
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

DEFAULTS = dict(
    XP_ENABLED=True, XP_SOURCE='auto', XP_LOOKBACK_HOURS=48, XP_SYNC_HOURS=24,
    XP_BALANCED=False, XP_MOVIE=30, XP_EPISODE=10, XP_SHORT=5, XP_FIRST=10,
    XP_SEASON_BONUS=100, XP_SERIES=300, XP_SEASON_LEVEL_TABLE=[],
    XP_SEASON_MODE='months', XP_SEASON_NAME='', XP_START='', XP_END='',
    XP_PROTECT=False, XP_REWATCH=True, XP_REPEAT_BONUS=True, XP_COOLDOWN_DAYS=30,
    XP_DAILY=600, XP_DAILY_BONUS=0, XP_MINUTES=5, XP_OVERLAP=True, XP_PAUSES=True,
    XP_LIBRARIES='', XP_SKIP_LIBRARIES='', XP_SKIP_USERS='', XP_SKIP_ADMIN=False,
    XP_SKIP_TESTS=False, XP_FLAG=True,
)

CHOICES = {'XP_SOURCE': ('auto', 'plex', 'tautulli'), 'XP_SEASON_MODE': ('months', 'manual', 'custom')}
RANGES = {'XP_LOOKBACK_HOURS': (1, 8760), 'XP_SYNC_HOURS': (1, 168), 'XP_COOLDOWN_DAYS': (0, 3650),
          'XP_MINUTES': (0, 1440), 'XP_COMPLETION_THRESHOLD_PERCENT': (1, 100)}
EXISTING = dict(XP_RESET_ENABLED=False, XP_RESET_MONTHS=[], XP_LEVEL_TABLE=[],
                XP_PER_MINUTE_WATCHED=1.0, XP_BONUS_PER_COMPLETED_ITEM=20, XP_COMPLETION_THRESHOLD_PERCENT=90)


def clean(value, size):
    if not isinstance(value, str) or len(value) > size or re.search(r'[<>\x00-\x1f\x7f]', value):
        raise ValueError
    return value.strip()


def levels(rows):
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError
    result = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError
        name = clean(row.get('name'), 80)
        icon = clean(row.get('icon', '⭐'), 16)
        xp = row.get('threshold')
        if not name or not icon or type(xp) is not int or not 0 <= xp <= 10**10 or xp in seen:
            raise ValueError
        seen.add(xp)
        result.append(dict(name=name, icon=icon, threshold=xp))
    if result and 0 not in seen:
        raise ValueError
    return sorted(result, key=lambda r: r['threshold'])


def validate(data, old):
    updated = {}
    for key, default in {**DEFAULTS, **EXISTING}.items():
        if key not in data:
            continue
        value = data[key]
        if key.endswith('LEVEL_TABLE'):
            value = levels(value)
        elif key == 'XP_RESET_MONTHS':
            if not isinstance(value, list) or any(type(m) is not int or not 1 <= m <= 12 for m in value):
                raise ValueError
            value = sorted(set(value))
        elif key in CHOICES:
            if value not in CHOICES[key]:
                raise ValueError
        elif isinstance(default, bool):
            if type(value) is not bool:
                raise ValueError
        elif isinstance(default, int):
            low, high = RANGES.get(key, (0, 1000000))
            if not re.fullmatch('[0-9]+', str(value)) or not low <= int(value) <= high:
                raise ValueError
            value = int(value)
        elif isinstance(default, float):
            try:
                rate = Decimal(str(value).replace(',', '.'))
            except InvalidOperation as error:
                raise ValueError from error
            if not rate.is_finite() or not 0 <= rate <= 100000 or rate.as_tuple().exponent < -6:
                raise ValueError
            value = float(rate)
        else:
            value = clean(value, 100 if key == 'XP_SEASON_NAME' else 1000)
            if key in ('XP_START', 'XP_END') and value:
                datetime.strptime(value, '%Y-%m-%dT%H:%M')
        updated[key] = value
    c = old | updated
    if updated and c.get('XP_SEASON_MODE') == 'custom' and not (c.get('XP_START') and c['XP_START'] < c.get('XP_END', '')):
        raise ValueError
    return updated
