"""Validação da entrada administrativa antes da gravação e do reagendamento."""
import math
import re

from flask_babel import gettext as _


TIMES = {
    'EXPIRATION_NOTIFICATION_TIME', 'BLOCK_REMOVAL_TIME', 'UNIVERSAL_EXPIRATION_TIME',
    'CLEANUP_TIME', 'IMAGE_CACHE_CLEANUP_TIME', 'BACKUP_TIME', 'WEEKLY_TIME',
}
LIMITS = {
    'BULK_MAX_CAMPAIGNS': (1, 8),
    'BULK_MAX_ATTEMPTS': (1, 5),
    'STREAM_CHECK_INTERVAL_SECONDS': (5, None),
    'BACKUP_MAX_COUNT': (1, None),
    'CLEANUP_PENDING_PAYMENTS_DAYS': (1, None),
    'IMAGE_CACHE_MAX_AGE_DAYS': (1, None),
    'SHORT_LINK_MAX_AGE_DAYS': (1, None),
    'RECOMMENDATIONS_HISTORY_DAYS': (7, None),
    'RECOMMENDATIONS_MIN_PERCENT_WATCHED': (0, 100),
    'RECOMMENDATIONS_MIN_CO_OCCURRENCE': (1, None),
    'RECOMMENDATIONS_MAX_SECTIONS': (1, 10),
    'RECOMMENDATIONS_ITEMS_PER_SECTION': (1, 20),
    'RECOMMENDATIONS_TRENDING_LIMIT': (1, 20),
    'XP_COMPLETION_THRESHOLD_PERCENT': (1, 100),
    'PRORATION_MIN_DAYS': (1, None),
}


def number(field, value, *, integer):
    raw = str(value).strip().replace(',', '.')
    if not re.fullmatch(r'[0-9]+' if integer else r'[0-9]+(?:\.[0-9]+)?', raw):
        raise ValueError
    parsed = int(raw) if integer else float(raw)
    low, high = LIMITS.get(field, (1 if field.startswith('ACHIEVEMENT_') else 0, None))
    if (not integer and not math.isfinite(parsed)) or parsed < low or (high is not None and parsed > high):
        raise ValueError
    return parsed


def _price(value):
    raw = str(value).strip().replace(',', '.')
    if not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?', raw) or not math.isfinite(float(raw)):
        raise ValueError
    whole, _, cents = raw.partition('.')
    return (whole.lstrip('0') or '0') + '.' + cents.ljust(2, '0')


def validate_schedule_and_prices(data):
    """Normaliza os valores em reais. Um preço vazio desativa aquela opção."""
    for key in TIMES.intersection(data):
        if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', str(data[key])):
            return _('Informe um horário válido em %(field)s (HH:MM).', field=key)
    try:
        if 'RENEWAL_PRICE' in data and data['RENEWAL_PRICE'] != '':
            data['RENEWAL_PRICE'] = _price(data['RENEWAL_PRICE'])
        if 'SCREEN_PRICES' in data:
            prices = data['SCREEN_PRICES']
            if not isinstance(prices, dict) or any(not re.fullmatch(r'[0-9]+', k) for k in prices):
                raise ValueError
            data['SCREEN_PRICES'] = {k: _price(v) for k, v in prices.items() if v != ''}
    except ValueError:
        return _('Confira a tabela de preços. Use valores não negativos com até duas casas decimais.')
    return None


def validar_destinos(config, anterior):
    """Não impede salvar outra aba por causa de uma integração antiga."""
    from .campanhas.encaminhamento import individual, rota
    for canal, chaves in (
        ('webhook', ('BULK_WEBHOOK_INDIVIDUAL', 'WEBHOOK_URL', 'WEBHOOK_BULK_MESSAGE_TEMPLATE')),
        ('whatsapp', ('WHATSAPP_PROVIDER', 'WHATSAPP_API_URL', 'WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE')),
    ):
        campo = f'BULK_{canal.upper()}_DESTINATION_PATH'
        if not any(config.get(k) != anterior.get(k) for k in (*chaves, campo, canal.upper() + '_ENABLED')):
            continue
        if not isinstance(config.get(campo, ''), str) or len(config.get(campo, '')) > 128:
            return _('Informe um caminho de destino válido.')
        if individual(config, canal) and not rota(config, canal):
            return _('Confira o destino de %(canal)s. Use um único campo de encaminhamento com o identificador individual, sem destinos fixos ou adicionais.', canal=canal)
