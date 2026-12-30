"""Opções só de XP. A ausência delas mantém o modelo original."""
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

DEFAULTS = dict(
    XP_STORE_ATTEMPTS=8, XP_STORE_TIMEOUT_MINUTES=1440, XP_STORE_BACKOFF_MINUTES=60,
    XP_STORE_ENABLED=False, XP_STORE_RATE=100, XP_STORE_CARRY=True,
    XP_STORE_ACTIVE=True, XP_STORE_TRIAL=False, XP_STORE_EXPIRED=False,
    XP_STORE_MISSIONS=False, XP_STORE_ACHIEVEMENTS=False, XP_STORE_ADJUSTMENTS=False,
    XP_STORE_DAYS_USER=0, XP_STORE_DAYS_GLOBAL=0, XP_STORE_STACK=False,
    XP_ENABLED=True, XP_NOTICE_MAX_ATTEMPTS=5, XP_SOURCE='auto', XP_LOOKBACK_HOURS=48, XP_SYNC_HOURS=24,
    XP_BALANCED=False, XP_MOVIE=30, XP_EPISODE=10, XP_SHORT=5, XP_FIRST=10,
    XP_SEASON_BONUS=100, XP_SERIES=300, XP_SEASON_LEVEL_TABLE=[],
    XP_SEASON_CLOSING_GRACE_HOURS=24, XP_SEASON_MODE='months', XP_SEASON_NAME='', XP_START='', XP_END='',
    XP_PROTECT=False, XP_REWATCH=True, XP_REPEAT_BONUS=True, XP_COOLDOWN_DAYS=30,
    XP_DAILY=600, XP_DAILY_BONUS=0, XP_MINUTES=5, XP_OVERLAP=True, XP_OVERLAP_TOLERANCE_SECONDS=0, XP_PAUSES=True,
    XP_LIBRARIES='', XP_SKIP_LIBRARIES='', XP_SKIP_USERS='', XP_SKIP_ADMIN=False,
    XP_SKIP_TESTS=False, XP_FLAG=True,
)

CHOICES = {'XP_SOURCE': ('auto', 'plex', 'tautulli'), 'XP_SEASON_MODE': ('months', 'manual', 'custom')}
RANGES = {'XP_STORE_ATTEMPTS': (1, 50), 'XP_STORE_TIMEOUT_MINUTES': (1, 10080),
          'XP_STORE_BACKOFF_MINUTES': (1, 240), 'XP_STORE_RATE': (0, 1000), 'XP_NOTICE_MAX_ATTEMPTS': (1, 10), 'XP_OVERLAP_TOLERANCE_SECONDS': (0, 300), 'XP_SEASON_CLOSING_GRACE_HOURS': (0, 720), 'XP_LOOKBACK_HOURS': (1, 8760), 'XP_SYNC_HOURS': (1, 168), 'XP_COOLDOWN_DAYS': (0, 3650),
          'XP_MINUTES': (0, 1440), 'XP_COMPLETION_THRESHOLD_PERCENT': (1, 100)}
EXISTING = dict(XP_RESET_ENABLED=False, XP_RESET_MONTHS=[], XP_LEVEL_TABLE=[],
                XP_PER_MINUTE_WATCHED=1.0, XP_BONUS_PER_COMPLETED_ITEM=20, XP_COMPLETION_THRESHOLD_PERCENT=90)


def clean(value, size):
    if not isinstance(value, str) or len(value) > size or re.search(r'[<>\x00-\x1f\x7f]', value):
        raise ValueError
    return value.strip()


def levels(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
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
            if key.startswith('XP_TEMPLATE_'):
                from string import Formatter
                if not value or any(name is not None and (name not in VARIABLES or spec or conv)
                                    for _, name, spec, conv in Formatter().parse(value)):
                    raise ValueError
            if key in ('XP_START', 'XP_END') and value:
                datetime.strptime(value, '%Y-%m-%dT%H:%M')
        updated[key] = value
    c = old | updated
    if updated and c.get('XP_SEASON_MODE') == 'custom' and not (c.get('XP_START') and c['XP_START'] < c.get('XP_END', '')):
        raise ValueError
    return updated


# Período, métrica, meta e prêmio. Zero desativa uma missão.
MISSIONS = {
    'D_TIME': ('day', 'minutes', 30, 15), 'D_EPISODE': ('day', 'episode', 1, 10),
    'D_MOVIE': ('day', 'movie', 1, 25), 'W_TIME': ('week', 'minutes', 90, 100),
    'W_MOVIE': ('week', 'movie', 3, 150), 'W_EPISODE': ('week', 'episode', 10, 100),
    'W_DAYS': ('week', 'days', 5, 150), 'M_SEASON': ('month', 'season', 1, 250),
    'M_MOVIE': ('month', 'movie', 15, 300), 'M_DAYS': ('month', 'days', 20, 400),
    'STREAK_SHORT': ('streak', 'days', 7, 150), 'STREAK_LONG': ('streak', 'days', 30, 500),
}
DEFAULTS.update(XP_MISSIONS=False, XP_ACTIVE_MINUTES=5, XP_MISSIONS_CAPPED=True)
for key, (period, metric, goal, reward) in MISSIONS.items():
    DEFAULTS['XP_GOAL_'+key] = goal
    DEFAULTS['XP_REWARD_'+key] = reward
    RANGES['XP_GOAL_'+key] = (0, 365 if period == 'streak' else 100000)
RANGES['XP_ACTIVE_MINUTES'] = (1, 1440)

NOTICES = {
    'STORE_REVIEW': 'O resgate #{redemption_id} de {reward_name} está em revisão pela administração.',
    'STORE_REDEEM': 'Resgate concluído! {reward_name} · {xp_reward} XP.',
    'STORE_EXPIRE': 'O benefício {reward_name} expirou em {expires_at}.',
    'STORE_REFUND': 'Devolvemos {xp_reward} XP do resgate de {reward_name}.',
    'STORE_FAILURE': 'Falha no resgate #{redemption_id} de {reward_name} para {username}.',
    'LEVEL': 'Você chegou ao nível {level}! {level_icon} {level_name}',
    'SEASON_LEVEL': '{season_name} · Nível {level} {level_icon} {level_name}',
    'MISSION': 'Missão concluída! {mission_name} · +{xp_reward} XP',
    'STREAK': 'Sequência alcançada! {mission_name} · +{xp_reward} XP',
    'START': 'Começou a temporada {season_name}.',
    'END': 'A temporada {season_name} terminou.',
    'RANK': '{season_name} · Classificação final #{ranking_position}',
    'ADJUST': 'Ajuste de {xp_reward} XP. Saldo vitalício de {lifetime_xp} XP.',
}
CHANNELS = ('INTERNAL', 'TELEGRAM', 'WHATSAPP', 'PUSH')
VARIABLES = ('username', 'level', 'level_name', 'level_icon', 'previous_level', 'total_xp',
             'lifetime_xp', 'season_xp', 'next_level', 'xp_remaining', 'season_name',
             'ranking_position', 'mission_name', 'xp_reward', 'reward_name', 'expires_at', 'redemption_id')
for key, message in NOTICES.items():
    DEFAULTS['XP_TEMPLATE_'+key] = message
    for channel in CHANNELS:
        DEFAULTS[f'XP_NOTIFY_{key}_{channel}'] = key in ('LEVEL', 'STORE_REVIEW', 'STORE_REDEEM', 'STORE_EXPIRE', 'STORE_REFUND', 'STORE_FAILURE') and channel == 'INTERNAL'
