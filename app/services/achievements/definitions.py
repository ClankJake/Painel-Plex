"""Identificadores públicos, metas e calendário de cada categoria."""
from datetime import date, timedelta

from flask_babel import gettext as _

from ..xp import seasons
from ..xp.history import digest

TIERS = ('bronze', 'silver', 'gold')


def server_key(config):
    """Separa as instalações sem persistir URL, token ou chave de API."""
    server = config.get('MEDIA_SERVER_TYPE', 'plex').lower()
    address = config.get(server.upper() + '_URL') or config.get('TAUTULLI_URL') or ''
    return digest([server, address.rstrip('/')])


def number(config, key, default, low=1, high=1_000_000):
    raw = str(config.get('ACHIEVEMENT_' + key, default))
    if raw.isascii() and raw.isdigit() and len(raw) <= 9 and low <= int(raw) <= high:
        return int(raw)
    return default


def definitions(config, *, include_disabled=False):
    if not include_disabled and not config.get('ACHIEVEMENT_ENABLED', True):
        return {}
    periods = config.get('ACHIEVEMENT_PERIODS') or {}
    days = number(config, 'PERIOD_DAYS', 30, high=3650)
    recurring = config.get('ACHIEVEMENT_RECURRING', [])
    result = {}
    for key, title, icon, goals in [
        ('movie_marathon', _('Maratonista de Cinema'), '🎬', (5, 10, 20)),
        ('series_binger', _('Rei das Séries'), '📺', (20, 50, 100)),
        ('weekend_warrior', _('Guerreiro de Fim de Semana'), '🎉', (55, 65, 75)),
        ('time_traveler', _('Viajante do Tempo'), '⏳', (3, 5, 7)),
        ('director_fan', _('Fã do Diretor'), '🎥', (3, 5, 7)),
        ('night_owl', _('Coruja'), '🦉', (3, 10, 25)),
        ('pioneer', _('Pioneiro'), '🚀', (1, 5, 15)),
        ('permanent', _('Nível permanente'), '🏅', (2, 5, 8)),
    ]:
        if not include_disabled and key in (config.get('ACHIEVEMENT_DISABLED') or []):
            continue
        period = periods.get(key) if isinstance(periods, dict) else None
        if period not in ('season', 'day', 'week', 'month'):
            period = 'periodic'
        if key == 'permanent':
            period = 'permanent'
        repeat = key != 'permanent' and isinstance(recurring, list) and key in recurring
        if repeat and period == 'periodic':
            period = 'cycle'
        if key == 'weekend_warrior':
            levels = {t: number(config, f'WEEKEND_{t.upper()}_PERCENT', g, high=100) / 100
                      for t, g in zip(TIERS, goals)}
        else:
            levels = {t: number(config, f'{key}_{t}'.upper(), g)
                      for t, g in zip(TIERS, goals)}
        result[key] = dict(title=title, icon=icon, levels=levels, period=period, recurring=repeat,
                           days=days if period in ('periodic', 'cycle') else None)
        if key == 'weekend_warrior':
            result[key]['hours'] = {t: number(config, f'WEEKEND_{t.upper()}_HOURS', h)
                                    for t, h in zip(TIERS, (3, 6, 10))}
    return result


def windows(config, at, cycles):
    calendar = seasons.periods(at)
    days = number(config, 'PERIOD_DAYS', 30, high=3650)
    first = seasons.local(at).date() - timedelta(days=days - 1)
    calendar['periodic'] = seasons.midnight(first), calendar['day'][1]
    # Na recorrência, janelas móveis sobrepostas pagariam o mesmo conteúdo
    # a cada virada de dia. Ciclos fixos usam uma âncora no calendário local.
    today = seasons.local(at).date()
    start = today - timedelta(days=(today - date(1970, 1, 1)).days % days)
    calendar['cycle'] = seasons.midnight(start), seasons.midnight(start + timedelta(days=days))
    calendar['permanent'] = None, None
    for cycle in cycles:
        if cycle.start_date <= at and (not cycle.end_date or at < cycle.end_date):
            calendar['season'] = cycle.start_date, cycle.end_date
            break
    return calendar


def tier_name(tier):
    return dict(bronze=_('Bronze'), silver=_('Prata'), gold=_('Ouro'))[tier]


def description(key, rule):
    goal = rule['goal']
    if key == 'weekend_warrior':
        text = _('Assista a pelo menos %(percent)d%% do tempo elegível aos sábados e domingos.',
                 percent=round(goal * 100))
        if rule.get('minimum_hours'):
            text += ' ' + (_('Mínimo de 1 hora no fim de semana.') if rule['minimum_hours'] == 1
                           else _('Mínimo de %(hours)d horas no fim de semana.', hours=rule['minimum_hours']))
    elif key == 'night_owl' and goal == 1:
        text = _('Assista a uma sessão entre %(start)02dh e %(end)02dh.',
                 start=rule.get('owl_start', 2), end=rule.get('owl_end', 5))
    elif key == 'night_owl':
        text = _('Assista a %(goal)d sessões entre %(start)02dh e %(end)02dh.',
                 goal=goal, start=rule.get('owl_start', 2), end=rule.get('owl_end', 5))
    elif key == 'pioneer':
        if rule.get('hours') == 1:
            text = (_('Assista a um conteúdo na primeira hora após a inclusão no servidor.') if goal == 1
                    else _('Assista a %(goal)d conteúdos diferentes na primeira hora após a inclusão no servidor.', goal=goal))
        elif goal == 1:
            text = _('Assista a um conteúdo nas primeiras %(hours)d horas após a inclusão no servidor.',
                     hours=rule.get('hours', 48))
        else:
            text = _('Assista a %(goal)d conteúdos diferentes nas primeiras %(hours)d horas após a inclusão no servidor.',
                     goal=goal, hours=rule.get('hours', 48))
    elif goal == 1 and key != 'permanent':
        text = {
            'movie_marathon': _('Assista a um filme.'),
            'series_binger': _('Assista a um episódio.'),
            'time_traveler': _('Assista a um filme de uma década identificada.'),
            'director_fan': _('Assista a um filme com diretor identificado.'),
        }[key]
    else:
        text = {
            'movie_marathon': _('Assista a %(goal)d filmes diferentes.', goal=goal),
            'series_binger': _('Assista a %(goal)d episódios diferentes.', goal=goal),
            'time_traveler': _('Assista a filmes de %(goal)d décadas diferentes.', goal=goal),
            'director_fan': _('Assista a %(goal)d filmes diferentes do mesmo diretor.', goal=goal),
            'permanent': _('Alcance o nível permanente %(goal)d.', goal=goal),
        }[key]
    if rule.get('session_minutes'):
        text += ' ' + (_('Sessões de pelo menos 1 minuto.') if rule['session_minutes'] == 1
                       else _('Sessões de pelo menos %(n)d minutos.', n=rule['session_minutes']))
    if rule.get('completion_percent'):
        text += ' ' + _('Conclusão mínima de %(n)d%%.', n=rule['completion_percent'])
    if rule.get('days') == 1:
        return _('%(text)s Período de 1 dia.', text=text)
    if rule.get('days'):
        return _('%(text)s Período de %(days)d dias.', text=text, days=rule['days'])
    suffix = dict(day=_('No dia.'), week=_('Na semana.'), month=_('No mês.'), season=_('Na temporada.'))
    return (text + ' ' + suffix.get(rule.get('period'), '')).strip()
