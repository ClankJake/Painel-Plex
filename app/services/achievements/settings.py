"""Validação das alterações parciais da aba Gamificação."""
from flask_babel import gettext as _
from .definitions import definitions, TIERS


def limits(catalog):
    fields = dict(RARITY_MIN_USERS=(1, 1000000), RETENTION_DAYS=(0, 36500), IDLE_MINUTES=(30, 1440), UNKNOWN_SECONDS=(60, 86400), PERIOD_DAYS=(1, 3650), SESSION_MINUTES=(1, 1440), SYNC_MINUTES=(1, 1440),
                  COMPLETION_PERCENT=(1, 100), PIONEER_WINDOW_HOURS=(1, 87600),
                  OWL_START=(0, 23), OWL_END=(0, 24))
    for tier in TIERS:
        fields['XP_'+tier.upper()] = (0, 1000000)
        fields[f'WEEKEND_{tier.upper()}_PERCENT'] = (1, 100)
        fields[f'WEEKEND_{tier.upper()}_HOURS'] = (1, 87600)
        for key in catalog.keys() - {'weekend_warrior'}:
            fields[f'{key}_{tier}'.upper()] = (1, 100 if key == 'permanent' else 1000000)
    return fields


def validate(data, old):
    raw = {key.removeprefix('ACHIEVEMENT_'): value for key, value in data.items()
           if key.startswith('ACHIEVEMENT_')}
    if not raw:
        return {}
    catalog = definitions({}, include_disabled=True)
    periods = set(catalog) - {'permanent'}
    ranges = limits(catalog)
    changes = {}
    for field, value in raw.items():
        valid = False
        if field in ranges:
            low, high = ranges[field]
            valid = type(value) in (int, str) and str(value).isascii() and str(value).isdigit()
            if not valid or len(str(value)) > 9 or not low <= int(value) <= high:
                raise ValueError(_('Informe um número inteiro entre %(min)d e %(max)d.', min=low, max=high))
            value = int(value)
        elif field in ('ENABLED', 'SHOW_LOCKED', 'SHOW_PROGRESS', 'PUBLIC', 'REWARDS_ENABLED',
                       'STRICT_COMPLETION', 'XP_SEASONAL', 'RARITY_ENABLED', 'NOTIFY_INTERNAL', 'NOTIFY_WHATSAPP', 'NOTIFY_WEBHOOK'):
            valid = isinstance(value, bool)
        elif field in ('DISABLED', 'RECURRING'):
            valid = isinstance(value, list) and all(isinstance(k, str) and k in (
                periods if field == 'RECURRING' else catalog) for k in value)
        elif field == 'PERIODS':
            valid = isinstance(value, dict) and all(k in periods and v in (
                'periodic', 'day', 'week', 'month', 'season') for k, v in value.items())
        if not valid:
            raise ValueError(_('Confira as opções e os períodos das conquistas.'))
        changes['ACHIEVEMENT_'+field] = value
    proposed = old | changes
    if {'OWL_START', 'OWL_END'} & raw.keys() and int(proposed.get('ACHIEVEMENT_OWL_START', 2)) == int(
            proposed.get('ACHIEVEMENT_OWL_END', 5)):
        raise ValueError(_('Escolha horários diferentes para o início e o fim da madrugada.'))
    for key, item in definitions(proposed, include_disabled=True).items():
        prefix = 'WEEKEND_' if key == 'weekend_warrior' else key.upper()+'_'
        for group in ('levels', 'hours'):
            if group in item and any(k.startswith(prefix) for k in raw):
                bronze, silver, gold = item[group].values()
                if not bronze < silver < gold:
                    raise ValueError(_('%(name)s exige metas crescentes de Bronze, Prata e Ouro.', name=item['title']))
    return changes
