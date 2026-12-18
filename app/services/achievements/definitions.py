"""Identificadores públicos, metas e calendário de cada categoria."""
from datetime import timedelta

from flask_babel import gettext as _

from ..xp import seasons

TIERS = ('bronze', 'silver', 'gold')


def number(config, key, default, low=1, high=1_000_000):
    raw = str(config.get('ACHIEVEMENT_' + key, default))
    if raw.isascii() and raw.isdigit() and len(raw) <= 9 and low <= int(raw) <= high:
        return int(raw)
    return default


def definitions(config):
    periods = config.get('ACHIEVEMENT_PERIODS') or {}
    days = number(config, 'PERIOD_DAYS', 30, high=3650)
    result = {}
    for key, title, icon, goals in [
        ('movie_marathon', _('Maratonista de Cinema'), '🎬', (5, 10, 20)),
        ('series_binger', _('Rei das Séries'), '📺', (20, 50, 100)),
        ('weekend_warrior', _('Guerreiro de Fim de Semana'), '🎉', (0.55,)),
        ('time_traveler', _('Viajante do Tempo'), '⏳', (3, 5, 7)),
        ('director_fan', _('Fã do Diretor'), '🎥', (3, 5, 7)),
        ('night_owl', _('Coruja'), '🦉', (3, 10, 25)),
        ('pioneer', _('Pioneiro'), '🚀', (1, 5, 15)),
        ('permanent', _('Nível permanente'), '🏅', (2, 5, 8)),
    ]:
        period = periods.get(key) if isinstance(periods, dict) else None
        if period not in ('season', 'day', 'week', 'month'):
            period = 'periodic'
        if key == 'permanent':
            period = 'permanent'
        levels = {tier: goal if key in ('permanent', 'weekend_warrior') else
                  number(config, f'{key}_{tier}'.upper(), goal) for tier, goal in zip(TIERS, goals)}
        result[key] = dict(title=title, icon=icon, levels=levels, period=period,
                           days=days if period == 'periodic' else None)
    return result


def windows(config, at, cycles):
    calendar = seasons.periods(at)
    days = number(config, 'PERIOD_DAYS', 30, high=3650)
    first = seasons.local(at).date() - timedelta(days=days - 1)
    calendar['periodic'] = seasons.midnight(first), calendar['day'][1]
    calendar['permanent'] = None, None
    for cycle in cycles:
        if cycle.start_date <= at and (not cycle.end_date or at < cycle.end_date):
            calendar['season'] = cycle.start_date, cycle.end_date
            break
    return calendar


def description(key, rule):
    goal = rule['goal']
    messages = {
        'movie_marathon': _('Assista a %(goal)d filmes.', goal=goal),
        'series_binger': _('Assista a %(goal)d episódios.', goal=goal),
        'weekend_warrior': _('Assista a pelo menos 55% do seu tempo no fim de semana.'),
        'time_traveler': _('Assista a filmes de %(goal)d décadas diferentes.', goal=goal),
        'director_fan': _('Assista a %(goal)d filmes do mesmo diretor.', goal=goal),
        'night_owl': _('Assista a %(goal)d sessões entre %(start)02dh e %(end)02dh.',
                       goal=goal, start=rule.get('owl_start', 2), end=rule.get('owl_end', 5)),
        'pioneer': _('Assista a %(goal)d lançamentos até %(hours)dh após a inclusão.',
                     goal=goal, hours=rule.get('hours', 48)),
        'permanent': _('Alcance o nível %(goal)d.', goal=goal),
    }
    text = messages[key]
    if rule.get('days'):
        return _('%(text)s Período de %(days)d dias.', text=text, days=rule['days'])
    return text
