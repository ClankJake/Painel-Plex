"""Formatos e autenticação dos webhooks de mensagens privadas do WhatsApp."""
import hmac
import re

from .gowa_botoes import comando_do_clique

PROVEDORES = ('gowa', 'evolution', 'waha')
JID_TELEFONE = re.compile(r'([1-9][0-9]{7,14})@s\.whatsapp\.net')
LID = re.compile(r'[0-9]{1,20}@lid')


def autenticado(provedor, segredo, request):
    if not isinstance(segredo, str) or not segredo.strip() or segredo.strip().lower() == 'secret':
        return False
    if provedor == 'evolution':
        recebido = request.headers.get('X-Webhook-Secret', '')
        return hmac.compare_digest(recebido.encode(), segredo.encode())
    if provedor == 'gowa':
        cabecalho, algoritmo, prefixo, tamanho = 'X-Hub-Signature-256', 'sha256', 'sha256=', 71
    elif provedor == 'waha' and request.headers.get('X-Webhook-Hmac-Algorithm') == 'sha512':
        cabecalho, algoritmo, prefixo, tamanho = 'X-Webhook-Hmac', 'sha512', '', 128
    else:
        return False
    recebido = request.headers.get(cabecalho, '')
    if len(recebido) != tamanho or not recebido.startswith(prefixo):
        return False
    digest = hmac.digest(segredo.encode(), request.get_data(), algoritmo).hex()
    return hmac.compare_digest(recebido.encode(), (prefixo + digest).encode())


def _telefone(jid):
    numero = JID_TELEFONE.fullmatch(jid) if isinstance(jid, str) else None
    return numero[1] if numero else None


def _gowa(evento, botoes_ativos):
    """Extrai telefone, texto e ID dos formatos de mensagem do GOWA 7 e 8/9."""
    if evento.get('event') == 'message':
        dados = evento.get('payload')
        if not isinstance(dados, dict) or dados.get('is_from_me', False) is not False:
            return None
        origem = dados.get('from')
        conversa = dados.get('chat_id')
        dispositivo = evento.get('device_id')
        if not isinstance(conversa, str) or origem == dispositivo:
            return None
        # Algumas versões mantêm o LID do chat mesmo após resolver o telefone.
        chat_lid = conversa.endswith('@lid') and conversa == dados.get('from_lid')
        if not chat_lid and not (JID_TELEFONE.fullmatch(conversa) and conversa in (origem, dispositivo)):
            return None
        texto, identificador = dados.get('body'), dados.get('id')
        if 'selection' in dados or 'interactive_reply' in dados:
            texto = comando_do_clique(dados) if botoes_ativos else None
    elif 'event' not in evento and isinstance(evento.get('message'), dict):
        origem = evento.get('from')  # Em grupos, contém "remetente in grupo".
        if (evento.get('is_from_me', False) is not False or not evento.get('chat_id')
                or evento['chat_id'] != evento.get('sender_id')):
            return None
        texto, identificador = evento['message'].get('text'), evento['message'].get('id')
    else:
        return None
    numero = _telefone(origem)
    return numero, texto, identificador


def _evolution(evento, instancia):
    if evento.get('event') not in ('messages.upsert', 'MESSAGES_UPSERT') or evento.get('instance') != instancia:
        return None
    dados = evento.get('data')
    if not isinstance(dados, dict):
        return None
    chave, mensagem = dados.get('key'), dados.get('message')
    if not isinstance(chave, dict) or chave.get('fromMe') is not False or not isinstance(mensagem, dict):
        return None
    jid = chave.get('remoteJid')
    if isinstance(jid, str) and LID.fullmatch(jid):
        jid = chave.get('remoteJidAlt')
    texto = mensagem.get('conversation')
    if not texto and isinstance(mensagem.get('extendedTextMessage'), dict):
        texto = mensagem['extendedTextMessage'].get('text')
    return _telefone(jid), texto, chave.get('id')


def _waha(evento, sessao):
    if evento.get('event') != 'message' or evento.get('session') != sessao:
        return None
    dados = evento.get('payload')
    if not isinstance(dados, dict) or dados.get('fromMe') is not False or dados.get('hasMedia'):
        return None
    jid = dados.get('from')
    if not isinstance(jid, str):
        return None
    if jid.endswith('@c.us'):
        jid = jid.removesuffix('@c.us') + '@s.whatsapp.net'
    destino = jid if LID.fullmatch(jid) else _telefone(jid)
    return destino, dados.get('body'), dados.get('id')


def mensagem_privada(evento, provedor, instancia, *, botoes_gowa=False):
    if not isinstance(evento, dict):
        return None
    if provedor == 'gowa':
        mensagem = _gowa(evento, botoes_gowa)
    elif provedor == 'waha':
        mensagem = _waha(evento, instancia or 'default')
    elif provedor == 'evolution' and instancia:
        mensagem = _evolution(evento, instancia)
    else:
        return None
    if mensagem:
        destino, texto, identificador = mensagem
        if destino and isinstance(texto, str) and texto.strip() and isinstance(identificador, str) and identificador:
            return destino, texto.strip(), identificador
    return None
