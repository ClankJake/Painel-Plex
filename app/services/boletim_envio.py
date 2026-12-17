"""Destinos do boletim. O envio privado exige ativação explícita."""
import base64
import hmac
import json
import logging
import re
from collections import Counter
from datetime import datetime
from io import BytesIO

import requests
from flask import current_app
from flask_babel import gettext as _
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..extensions import db
from ..models import EntregaBoletim
from . import boletim_whatsapp
from .boletim_log import LogBoletim, motivo
from .notifier_manager import DISCORD_MAX_CONTENT_LEN, HTTP_TIMEOUT, TELEGRAM_MAX_CAPTION_LEN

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


def _lotes(config):
    """Inclui seleções inativas para explicar por que ficaram de fora do envio."""
    chats = _lista(config.get('WEEKLY_TELEGRAM_CHATS', ''))
    if chats:
        ativo = config.get('TELEGRAM_ENABLED') is True and bool(config.get('TELEGRAM_BOT_TOKEN'))
        yield 'Telegram', 'Telegram', chats, ativo
    grupos = _lista(config.get('WEEKLY_WHATSAPP_GROUPS', ''))
    if grupos:
        yield 'WhatsApp', 'WhatsApp (grupos e canais)', grupos, boletim_whatsapp.disponivel(config)
    for canal, chave, campo in [('Discord', 'DISCORD', 'DISCORD_WEBHOOK_URL'), ('Webhook', 'WEBHOOK', 'WEBHOOK_URL')]:
        if config.get('WEEKLY_' + chave) is True:
            url = config.get(campo)
            yield canal, canal, [url], config.get(chave + '_ENABLED') is True and bool(url)
    if config.get('WEEKLY_WHATSAPP_PRIVATE') is True:
        # Consultar telefones só na hora do envio, nunca para validar a configuração.
        yield 'WhatsApp', 'WhatsApp (privado)', None, boletim_whatsapp.disponivel(config)


def destinos(config):
    for canal, _, lista, ativo in _lotes(config):
        if ativo and lista:
            for destino in lista:
                yield canal, destino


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
    minimo = config.get('WEEKLY_MIN_VIEWERS', 3)
    if type(minimo) is not int or minimo < 2:
        return _('Informe pelo menos dois espectadores distintos para o ranking.')
    bibliotecas = config.get('WEEKLY_LIBRARIES', '')
    if not isinstance(bibliotecas, str) or any(not re.fullmatch('[a-f0-9]{64}', b) for b in bibliotecas.split()):
        return _('Confira as bibliotecas do boletim.')
    if config.get('WEEKLY_ENABLED') and not bibliotecas.strip():
        return _('Selecione pelo menos uma biblioteca para o boletim.')
    privados = config.get('WEEKLY_WHATSAPP_PRIVATE') is True and boletim_whatsapp.disponivel(config)
    if config.get('WEEKLY_ENABLED') and not privados and not any(destinos(config)):
        inativos = [nome for _, nome, _, ativo in _lotes(config) if not ativo]
        if inativos:
            return _('Confira a ativação e as credenciais em Notificações para %(canais)s.',
                     canais=', '.join(inativos))
        return _('Selecione pelo menos um destino com o canal ativo em Notificações.')
    return None


def _post(url, **kwargs):
    # Um timeout pode ocorrer depois da entrega. Não repetir o POST automaticamente.
    resposta = requests.post(url, timeout=HTTP_TIMEOUT, allow_redirects=False, **kwargs)
    if not 200 <= resposta.status_code < 300:
        raise requests.HTTPError('Falha na entrega', response=resposta)
    return resposta


def _enviar(notificador, config, canal, destino, imagem, legenda):
    anexo = (ARQUIVO, imagem, 'image/jpeg')
    if canal == 'Telegram':
        foto = BytesIO(imagem)
        foto.name = ARQUIVO
        mensagem = notificador._get_bot(config).send_photo(chat_id=destino, photo=foto, caption=legenda, timeout=30)
        if not mensagem:
            raise boletim_whatsapp.RespostaInconclusiva()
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
            resposta = _post(url, headers=headers, data={'phone': telefone, 'caption': legenda}, files={'image': anexo})
        else:
            dados = base64.b64encode(imagem).decode('ascii')
            if provedor == 'waha':
                if '@' in destino:
                    payload['chatId'] = destino
                payload['file'] = dict(data=dados, mimetype='image/jpeg', filename=ARQUIVO)
            else:
                payload.update(media=dados, mimetype='image/jpeg', fileName=ARQUIVO)
            resposta = _post(url, headers=headers, json=payload)
        boletim_whatsapp.confirmar_envio(provedor, resposta)


def enviar_teste(notificador, config, numero, imagem, legenda):
    # Nunca expandir os destinos agendados em um teste.
    texto = _ajustar_legenda('[TESTE] ' + legenda, 'WhatsApp')
    _enviar(notificador, config, 'WhatsApp', numero, imagem, texto)


def _reservar(edicao, canal, destino):
    # O commit precede a chamada externa. Uma queda em qualquer ponto a partir
    # daqui deixa a entrega incerta e a chave única impede um segundo POST.
    if canal == 'Telegram':
        destino = destino.casefold()
    chave = dict(edicao=edicao, canal=canal, destino=hmac.digest(
        current_app.secret_key.encode(), f'{edicao}:{canal}:{destino}'.encode(), 'sha256').hex())
    tabela = EntregaBoletim.__table__
    try:
        with db.engine.begin() as conn:
            conn.execute(tabela.insert().values(**chave, estado='incerta'))
    except IntegrityError:
        with db.engine.connect() as conn:
            anterior = conn.execute(select(tabela.c.estado).filter_by(**chave)).scalar_one()
        return chave, anterior
    return chave, None


def _registrar(chave, estado):
    tabela = EntregaBoletim.__table__
    with db.engine.begin() as conn:
        conn.execute(tabela.update().filter_by(**chave).values(estado=estado))


def _recusa(erro):
    codigo = getattr(erro, 'error_code', None) or getattr(getattr(erro, 'response', None), 'status_code', None)
    return (isinstance(erro, boletim_whatsapp.RecusaDoProvedor)
            or (type(codigo) is int and 400 <= codigo < 500 and codigo != 408))


def _enviar_lote(notificador, config, lote, imagem, legenda, log, edicao):
    from .. import extensions

    canal, nome, lista, ativo = lote
    if not ativo:
        log.warning("%s ignorado. Confira a ativação e as credenciais em Notificações.", nome)
        return 0, 0
    privado = lista is None
    intervalo = 0
    if privado:
        try:
            lista = extensions.data_manager.telefones_do_boletim(config)
        except Exception as erro:
            log.error("%s sem envio. Falha ao consultar destinatários (%s).", nome, motivo(erro))
            return 0, 0
        if not lista:
            log.warning("%s sem envio. Nenhum assinante elegível com telefone válido.", nome)
            return 0, 0
        log.info("%s iniciando o envio para %d destinatários.", nome, len(lista))

        try:
            intervalo = max(0, float(config.get('BULK_SEND_INTERVAL_SECONDS', 0.2)))
        except (TypeError, ValueError):
            intervalo = 0.2

    texto = _ajustar_legenda(legenda, canal)
    if texto != legenda:
        log.info("%s com legenda abreviada para respeitar o limite de %d caracteres.", nome, LIMITES[canal])
    falhas = Counter()
    anteriores = Counter()
    aceitos = recusas = incertas = 0
    for posicao, destino in enumerate(lista, 1):
        if posicao > 1 and intervalo:
            notificador._sleep(intervalo)
        chave, anterior = _reservar(edicao, canal, destino)
        if anterior:
            anteriores[anterior] += 1
            continue
        try:
            _enviar(notificador, config, canal, destino, imagem, texto)
        except Exception as erro:
            if _recusa(erro):
                _registrar(chave, 'falha')
                recusas += 1
            else:
                incertas += 1
            causa = motivo(erro)
            falhas[causa] += 1
            if not privado and len(lista) > 1:
                log.warning("%s, destino %d de %d sem confirmação (%s).", nome, posicao, len(lista), causa)
        else:
            _registrar(chave, 'aceita')
            aceitos += 1

    if anteriores:
        log.log(logging.WARNING if anteriores['incerta'] else logging.INFO,
                "%s, edição %s. Sem reenvio de entregas aceitas (%d), falhas (%d) ou incertas (%d).",
                nome, edicao, anteriores['aceita'], anteriores['falha'], anteriores['incerta'])
    erros = recusas + incertas
    if erros:
        log.warning("%s — Falhas definitivas (%d) · Entregas incertas (%d).", nome, recusas, incertas)
    if not aceitos and not erros:
        return 0, 0
    detalhes = ', '.join(f'{n} × {causa}' for causa, n in falhas.items())
    nivel = logging.WARNING if erros else logging.INFO
    log.log(nivel if aceitos else logging.ERROR, "%s — %d/%d aceitos pelo provedor%s.",
            nome, aceitos, aceitos + erros, f'. Falhas ou envios sem confirmação ({detalhes})' if detalhes else '')
    return aceitos, erros


def enviar_boletim(notificador, config, imagem, legenda, *, log=None, agora=None):
    from .data_manager import get_app_timezone

    log = log or LogBoletim('envio')
    fuso = get_app_timezone()
    ano, semana, _dia = (agora or datetime.now(fuso)).astimezone(fuso).isocalendar()
    edicao = f'{ano:04}-W{semana:02}'
    log.info("Registrando entregas da edição %s.", edicao)
    aceitos = falhas = ignorados = 0
    for lote in _lotes(config):
        ok, erros = _enviar_lote(notificador, config, lote, imagem, legenda, log, edicao)
        aceitos += ok
        falhas += erros
        if not ok and not erros:
            ignorados += 1

    nivel = logging.INFO
    if falhas or ignorados or not aceitos:
        nivel = logging.ERROR if falhas and not aceitos else logging.WARNING
    log.log(nivel, "Envio finalizado em %.1f s. Aceitos pelos provedores (%d) · "
            "Falhas ou envios sem confirmação (%d) · Lotes ignorados (%d).", log.duracao(), aceitos, falhas, ignorados)
    return aceitos
