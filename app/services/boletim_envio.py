"""Destinos explícitos do boletim. Nunca usa os contatos individuais dos perfis."""
import base64
import json
import logging
import re
from io import BytesIO

import requests
from flask_babel import gettext as _

from .notifier_manager import HTTP_TIMEOUT

logger = logging.getLogger(__name__)
ARQUIVO = 'boletim.jpg'


def _lista(valor):
    return list(dict.fromkeys(v for v in re.split(r'[,;\s]+', valor) if v))


def destinos(config):
    if config.get('TELEGRAM_ENABLED') is True and config.get('TELEGRAM_BOT_TOKEN'):
        for chat in _lista(config.get('WEEKLY_TELEGRAM_CHATS', '')):
            yield 'Telegram', chat
    if (config.get('WHATSAPP_ENABLED') is True and config.get('WHATSAPP_API_URL')
            and config.get('WHATSAPP_PROVIDER', 'evolution') in ('evolution', 'gowa', 'waha')
            and (config.get('WHATSAPP_PROVIDER', 'evolution') != 'evolution' or config.get('WHATSAPP_INSTANCE'))):
        for grupo in _lista(config.get('WEEKLY_WHATSAPP_GROUPS', '')):
            yield 'WhatsApp', grupo
    if (config.get('DISCORD_ENABLED') is True and config.get('WEEKLY_DISCORD') is True
            and config.get('DISCORD_WEBHOOK_URL')):
        yield 'Discord', config['DISCORD_WEBHOOK_URL']
    if (config.get('WEBHOOK_ENABLED') is True and config.get('WEEKLY_WEBHOOK') is True
            and config.get('WEBHOOK_URL')):
        yield 'Webhook', config['WEBHOOK_URL']


def validar(config):
    for campo in ('WEEKLY_ENABLED', 'WEEKLY_DISCORD', 'WEEKLY_WEBHOOK'):
        if not isinstance(config.get(campo, False), bool):
            return _('Confira as opções do boletim semanal.')
    for campo, formato, erro in (
        ('WEEKLY_TELEGRAM_CHATS', r'-[0-9]+|@[A-Za-z0-9_]{5,32}', _('Confira os grupos ou canais do Telegram.')),
        ('WEEKLY_WHATSAPP_GROUPS', r'[0-9]+(?:-[0-9]+)?@g\.us|[0-9]+@newsletter',
         _('Confira os IDs dos grupos ou canais do WhatsApp.')),
    ):
        valor = config.get(campo, '')
        if not isinstance(valor, str) or any(not re.fullmatch(formato, v) for v in _lista(valor)):
            return erro
    if config.get('WEEKLY_ENABLED') and not any(destinos(config)):
        return _('Selecione pelo menos um destino com o canal ativo em Notificações.')
    return None


def _post(url, **kwargs):
    # Um timeout pode ocorrer depois da entrega. Não repetir o POST automaticamente.
    resposta = requests.post(url, timeout=HTTP_TIMEOUT, allow_redirects=False, **kwargs)
    if not 200 <= resposta.status_code < 300:
        raise ValueError('Falha na entrega')


def _enviar(notificador, config, canal, destino, imagem, legenda):
    anexo = (ARQUIVO, imagem, 'image/jpeg')
    if canal == 'Telegram':
        foto = BytesIO(imagem)
        foto.name = ARQUIVO
        notificador._get_bot(config).send_photo(chat_id=destino, photo=foto, caption=legenda, timeout=30)
    elif canal == 'Discord':
        payload = {'content': legenda, 'allowed_mentions': {'parse': []}}
        _post(destino, data={'payload_json': json.dumps(payload)}, files={'files[0]': anexo})
    elif canal == 'Webhook':
        _post(destino, headers=notificador._webhook_headers(config), json={
            'event': 'weekly_digest', 'content': legenda, 'filename': ARQUIVO,
            'mime_type': 'image/jpeg', 'image_base64': base64.b64encode(imagem).decode('ascii'),
        })
    elif canal == 'WhatsApp':
        url, headers, payload = notificador._build_whatsapp_media_request(config, destino, legenda, None)
        provedor = config.get('WHATSAPP_PROVIDER', 'evolution')
        if provedor == 'gowa':
            headers.pop('Content-Type', None)
            if config.get('WHATSAPP_INSTANCE'):
                headers['X-Device-Id'] = config['WHATSAPP_INSTANCE']
            _post(url, headers=headers, data={'phone': destino, 'caption': legenda}, files={'image': anexo})
        else:
            dados = base64.b64encode(imagem).decode('ascii')
            if provedor == 'waha':
                payload.update(chatId=destino, file=dict(data=dados, mimetype='image/jpeg', filename=ARQUIVO))
            else:
                payload.update(media=dados, mimetype='image/jpeg', fileName=ARQUIVO)
            _post(url, headers=headers, json=payload)


def enviar_boletim(notificador, config, imagem, legenda):
    entregues = 0
    for canal, destino in destinos(config):
        try:
            _enviar(notificador, config, canal, destino, imagem, legenda)
            entregues += 1
        except Exception as erro:
            # URLs, credenciais e IDs podem estar na mensagem de erro do provedor.
            logger.warning("Falha no envio do boletim via %s (%s).", canal, type(erro).__name__)
    logger.info("Boletim semanal entregue a %d destino(s).", entregues)
    return entregues
