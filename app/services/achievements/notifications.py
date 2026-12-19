"""Um aviso por categoria, com entregas externas na fila persistente de XP."""
from collections import defaultdict
from decimal import Decimal

from flask_babel import gettext as _, format_decimal

from ...models import Notification
from ..xp import UNIT
from ..xp.history import digest
from ..xp.notices import enqueue
from .definitions import TIERS, tier_name


def channels(profile, config):
    prefs = profile.achievement_preferences or {}
    return [ch for ch in ('INTERNAL', 'WHATSAPP', 'WEBHOOK')
            if config.get('ACHIEVEMENT_NOTIFY_' + ch, ch == 'INTERNAL') is True
            and prefs.get(ch.lower(), ch == 'INTERNAL') is True
            and (ch == 'INTERNAL' or config.get(ch + '_ENABLED'))
            and (ch != 'WHATSAPP' or profile.phone_number)
            and (ch != 'WEBHOOK' or config.get('WEBHOOK_URL'))]


def notify(session, profile, grants, catalog, config):
    targets = channels(profile, config)
    grouped = defaultdict(list)
    for grant in grants:
        grouped[grant['criteria']['category']].append(grant)
    for category, items in grouped.items():
        best = max(items, key=lambda g: TIERS.index(g['criteria']['tier']))
        rule = best['criteria']
        definition = catalog[category]
        title = definition['icon'] + ' ' + definition['title']
        label = tier_name(rule['tier'])
        text = _('🏆 Nova conquista desbloqueada! %(title)s · %(tier)s.', title=title, tier=label)
        if category == 'weekend_warrior':
            minutes = rule['weekend_seconds']//60
            text += ' ' + (_('1 minuto elegível no fim de semana.') if minutes == 1
                           else _('%(n)d minutos elegíveis no fim de semana.', n=minutes))
        elif category == 'movie_marathon':
            text += ' ' + _('Filmes elegíveis assistidos: %(value)d.', value=rule['value'])
        else:
            text += ' ' + _('Progresso de %(value)d para a meta de %(goal)d.',
                            value=rule['value'], goal=rule['goal'])
        units = sum(item.get('paid', 0) for item in items)
        if units:
            text += ' ' + _('Recompensa recebida: +%(xp)s XP.',
                            xp=format_decimal(Decimal(units)/UNIT, format='#,##0.##########'))
        limited = sum(item.get('limited', 0) for item in items)
        if limited:
            text += ' ' + _('Prêmio previsto de %(expected)s XP. XP limitado em %(limited)s.',
                expected=format_decimal(Decimal(units+limited)/UNIT, format='#,##0.##########'),
                limited=format_decimal(Decimal(limited)/UNIT, format='#,##0.##########'))
            if not units:
                text += ' ' + _('Nenhum XP creditado.')
            text += ' ' + limit_reason(best.get('limits'))
        link = '/statistics#achievement-' + best['id']
        if 'INTERNAL' in targets:
            session.add(Notification(media_user_id=profile.media_user_id, category='success',
                                     message=text, link=link))
        external = [ch for ch in targets if ch != 'INTERNAL']
        if external:
            event = digest(sorted((g['id'], g['scope']) for g in items))
            enqueue(session, profile.media_user_id, 'ACHIEVEMENT', event, text, external)


def limit_reason(limits):
    if limits == ['daily']:
        return _('O limite diário de XP foi atingido.')
    if limits == ['bonus']:
        return _('O limite diário de bônus foi atingido.')
    if limits == ['daily', 'bonus']:
        return _('Os limites diários de XP e bônus foram atingidos.')
    return _('O extrato não identifica qual limite foi atingido.')
