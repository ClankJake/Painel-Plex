"""Regras de conteúdo aplicadas antes da assinatura e novamente no transporte."""
from difflib import get_close_matches
import json
import re
from urllib.parse import urlsplit

from flask_babel import gettext as _

from ..notifier_manager import _PLACEHOLDER_RE

PUBLICAS = {'greeting', 'server_name', 'date_time'}
FINANCEIRAS = {'payment_link', 'paymentlink', 'price', 'date', 'days_left', 'plan_name', 'planname'}
PESSOAIS = {'name', 'username', 'email', 'phone_number', 'media_user_id', 'discord_user_id',
            'telegram_id', 'telegram_user'}
VARIAVEIS = tuple(sorted(PUBLICAS | FINANCEIRAS | PESSOAIS))
LINKS = {'payment_link', 'paymentlink'}


class Invalida(ValueError):
    pass


def campos(texto, modelo=False):
    nomes = set(_PLACEHOLDER_RE.findall(texto))
    nomes.update(re.findall(r'\{([\w.-]+)\}', texto))
    if modelo:
        nomes.discard('message')
    for nome in sorted(nomes - set(VARIAVEIS)):
        sugestao = get_close_matches(nome, VARIAVEIS, n=1)
        aviso = _('Variável desconhecida: {%(nome)s}.', nome=nome[:64])
        if sugestao:
            aviso += ' ' + _('Você quis dizer {%(nome)s}?', nome=sugestao[0])
        raise Invalida(aviso)
    return nomes


def restricoes(canal, config, modelo, mensagem, titulo=''):
    """Retorna campos expostos indevidamente. A única exceção é a menção técnica."""
    if canal == 'discord' and '{discord_user_id}' in modelo:
        # O ID não pode escapar para outros campos do JSON, como a URL de um embed.
        try:
            payload = json.loads(modelo)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get('content'), str):
            payload['content'] = re.sub(r'<@!?\{discord_user_id\}>', '', payload['content'])
            modelo = json.dumps(payload)
    privados = (campos(modelo, True) | campos(titulo, True) | campos(mensagem)) - PUBLICAS
    if canal == 'discord':
        return privados
    if canal == 'webhook':
        individual = config.get('BULK_WEBHOOK_INDIVIDUAL') is True
        host = urlsplit(config['WEBHOOK_URL']).hostname.lower().rstrip('.')
        if host in ('hooks.slack.com', 'discord.com', 'discordapp.com') or host.endswith('.discord.com'):
            return privados
        if not individual or not re.search(r'\{(?:phone_number|media_user_id|telegram_id)\}', modelo):
            return privados
    if canal == 'whatsapp' and config.get('WHATSAPP_PROVIDER', '').lower() == 'custom':
        api = config.get('WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE') or ''
        if not re.search(r'"\{phone\}(?:@s\.whatsapp\.net|@c\.us)?"', api) or '@g.us' in api:
            return privados
    return set()


def resumo_push():
    return dict(title=_('Aviso do servidor'), body=_('Acesse sua conta para consultar seus dados.'))
