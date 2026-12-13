"""Destinos do boletim. O envio privado exige ativação explícita."""
import base64
import json
import logging
import re
from io import BytesIO

import requests
from flask_babel import gettext as _

from . import boletim_whatsapp
from .notifier_manager import DISCORD_MAX_CONTENT_LEN, HTTP_TIMEOUT, TELEGRAM_MAX_CAPTION_LEN

logger = logging.getLogger(__name__)
ARQUIVO = 'boletim.jpg'
# Margens conservadoras para as diferentes APIs de WhatsApp e para o receptor genérico.
LIMITES = {
    'WhatsApp': 1024,
    'Telegram': TELEGRAM_MAX_CAPTION_LEN,
    'Discord': DISCORD_MAX_CONTENT_LEN,
    'Webhook': 2000,
}


def _tamanho(texto):
    # Contagem conservadora para caracteres como emojis, que usam duas unidades UTF-16.
    return len(texto.encode('utf-16-le')) // 2


def _abreviar(texto, limite):
    if _tamanho(texto) <= limite:
        return texto
    prefixo = texto.encode('utf-16-le')[:2 * (limite - 1)]
    return prefixo.decode('utf-16-le', errors='ignore').rstrip() + '…'


def _ajustar_legenda(texto, canal):
    """Preserva os dois cabeçalhos e divide o espaço entre os títulos mais longos."""
    limite = LIMITES[canal]
    tamanho = _tamanho(texto)
    if tamanho <= limite:
        return texto

    linhas = texto.split('\n')
    itens = [i for i, linha in enumerate(linhas) if i and linha.startswith('• ')]
    # Desconta tudo que é fixo, inclusive quebras de linha e o prefixo de teste.
    espaco = limite - tamanho + sum(_tamanho(linhas[i]) for i in itens)
    if not itens or espaco < 3 * len(itens):
        return _abreviar(texto, limite)

    # As linhas curtas liberam sua sobra para as demais. A ordem de exibição não muda.
    itens.sort(key=lambda i: _tamanho(linhas[i]))
    for posicao, i in enumerate(itens):
        cota = espaco // (len(itens) - posicao)
        linhas[i] = _abreviar(linhas[i], cota)
        espaco -= _tamanho(linhas[i])
    return '\n'.join(linhas)


def _lista(valor):
    return list(dict.fromkeys(v for v in re.split(r'[,;\s]+', valor) if v))


def destinos(config):
    if config.get('TELEGRAM_ENABLED') is True and config.get('TELEGRAM_BOT_TOKEN'):
        for chat in _lista(config.get('WEEKLY_TELEGRAM_CHATS', '')):
            yield 'Telegram', chat
    if boletim_whatsapp.disponivel(config):
        for grupo in _lista(config.get('WEEKLY_WHATSAPP_GROUPS', '')):
            yield 'WhatsApp', grupo
    if (config.get('DISCORD_ENABLED') is True and config.get('WEEKLY_DISCORD') is True
            and config.get('DISCORD_WEBHOOK_URL')):
        yield 'Discord', config['DISCORD_WEBHOOK_URL']
    if (config.get('WEBHOOK_ENABLED') is True and config.get('WEEKLY_WEBHOOK') is True
            and config.get('WEBHOOK_URL')):
        yield 'Webhook', config['WEBHOOK_URL']


def validar(config):
    for campo in ('WEEKLY_ENABLED', 'WEEKLY_DISCORD', 'WEEKLY_WEBHOOK', 'WEEKLY_WHATSAPP_PRIVATE'):
        if not isinstance(config.get(campo, False), bool):
            return _('Confira as opções do boletim semanal.')
    for campo, formato, erro in (
        ('WEEKLY_TELEGRAM_CHATS', r'-[0-9]+|@[A-Za-z0-9_]{5,32}', _('Confira os grupos ou canais do Telegram.')),
        ('WEEKLY_WHATSAPP_GROUPS', boletim_whatsapp.DESTINO,
         _('Confira os IDs dos grupos ou canais do WhatsApp.')),
    ):
        valor = config.get(campo, '')
        if not isinstance(valor, str) or any(not re.fullmatch(formato, v) for v in _lista(valor)):
            return erro
    privados = config.get('WEEKLY_WHATSAPP_PRIVATE') is True and boletim_whatsapp.disponivel(config)
    if config.get('WEEKLY_ENABLED') and not privados and not any(destinos(config)):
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
        # O construtor já aplica o sufixo correto para telefones individuais.
        if provedor == 'gowa':
            headers.pop('Content-Type', None)
            if config.get('WHATSAPP_INSTANCE'):
                headers['X-Device-Id'] = config['WHATSAPP_INSTANCE']
            telefone = destino if '@' in destino else payload['phone']
            _post(url, headers=headers, data={'phone': telefone, 'caption': legenda}, files={'image': anexo})
        else:
            dados = base64.b64encode(imagem).decode('ascii')
            if provedor == 'waha':
                if '@' in destino:
                    payload['chatId'] = destino
                payload['file'] = dict(data=dados, mimetype='image/jpeg', filename=ARQUIVO)
            else:
                payload.update(media=dados, mimetype='image/jpeg', fileName=ARQUIVO)
            _post(url, headers=headers, json=payload)


def enviar_teste(notificador, config, numero, imagem, legenda):
    # Nunca expandir os destinos agendados em um teste.
    texto = _ajustar_legenda('[TESTE] ' + legenda, 'WhatsApp')
    _enviar(notificador, config, 'WhatsApp', numero, imagem, texto)


def _entregas(notificador, config):
    yield from destinos(config)
    if config.get('WEEKLY_WHATSAPP_PRIVATE') is not True or not boletim_whatsapp.disponivel(config):
        return
    from .. import extensions
    try:
        numeros = extensions.data_manager.telefones_do_boletim(config)
    except Exception:
        logger.warning('Falha ao consultar destinatários privados do boletim.')
        return
    try:
        intervalo = max(0, float(config.get('BULK_SEND_INTERVAL_SECONDS', 0.2)))
    except (TypeError, ValueError):
        intervalo = 0.2
    for i, numero in enumerate(numeros):
        if i and intervalo:
            notificador._sleep(intervalo)
        yield 'WhatsApp', numero


def enviar_boletim(notificador, config, imagem, legenda):
    entregues = 0
    legendas = {}
    for canal, destino in _entregas(notificador, config):
        try:
            if canal not in legendas:
                legendas[canal] = _ajustar_legenda(legenda, canal)
            _enviar(notificador, config, canal, destino, imagem, legendas[canal])
            entregues += 1
        except Exception as erro:
            # URLs, credenciais e IDs podem estar na mensagem de erro do provedor.
            logger.warning("Falha no envio do boletim via %s (%s).", canal, type(erro).__name__)
    logger.info("Boletim semanal entregue a %d destino(s).", entregues)
    return entregues
