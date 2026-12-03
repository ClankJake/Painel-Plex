"""Recebimento de mensagens assinadas pelo GOWA."""
import hashlib
import hmac
import logging
from threading import Lock
from urllib.parse import quote

from flask import Blueprint, request

from .. import extensions
from ..config import load_or_create_config
from ..services.notifier_manager import NotificationError
from ..services.whatsapp_autoatendimento import mensagem_privada, responder

logger = logging.getLogger(__name__)
whatsapp_bp = Blueprint('whatsapp', __name__)
_em_andamento = set()
_trava = Lock()


@whatsapp_bp.post('/webhook')
@extensions.limiter.exempt
def receber():
    config = load_or_create_config()
    if not (config.get('WHATSAPP_ENABLED') and config.get('WHATSAPP_AUTO_ENABLED')
            and config.get('WHATSAPP_PROVIDER') == 'gowa'):
        return '', 204
    segredo = config.get('WHATSAPP_WEBHOOK_SECRET')
    if not segredo or segredo.strip().lower() == 'secret':
        return '', 403
    assinatura = request.headers.get('X-Hub-Signature-256', '')
    if len(assinatura) != 71 or not assinatura.startswith('sha256='):
        return '', 403
    request.max_content_length = 1024 * 1024
    digest = hmac.digest(segredo.encode(), request.get_data(), 'sha256').hex()
    if not hmac.compare_digest(assinatura.encode(), f'sha256={digest}'.encode()):
        return '', 403

    evento = request.get_json(silent=True)
    mensagem = mensagem_privada(evento)
    if not mensagem:
        return '', 204
    telefone, texto, mensagem_id = mensagem
    sessao = evento.get('session_id')
    if sessao is not None and not isinstance(sessao, str):
        return '', 204
    origem = f"{evento.get('device_id', '')}|{telefone}|{mensagem_id}"
    chave = 'gowa:' + hashlib.sha256(origem.encode()).hexdigest()
    # O GOWA repete a entrega se a consulta ou o envio demorar. O cache
    # conserva os sucessos e a trava cobre o intervalo antes da resposta.
    with _trava:
        if extensions.cache.get(chave):
            return '', 204
        if chave in _em_andamento:
            return '', 503
        _em_andamento.add(chave)
    try:
        resposta = responder(config, telefone, texto)
        if resposta:
            extensions.notifier_manager.enviar_texto_whatsapp(
                telefone, resposta, chave[:17], config, dispositivo=quote(sessao, safe='@') if sessao else None)
            extensions.cache.set(chave, True, timeout=86400)
    except NotificationError:
        logger.warning("GOWA: falha ao entregar resposta do autoatendimento.")
        return '', 502
    finally:
        with _trava:
            _em_andamento.discard(chave)
    return '', 204
