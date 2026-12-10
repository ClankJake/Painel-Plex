"""Recebimento de mensagens privadas pelo provedor de WhatsApp do painel."""
import hashlib
import logging
from threading import Lock
from urllib.parse import quote

from flask import Blueprint, jsonify, request, url_for
from flask_login import login_required

from .auth import admin_required
from .. import extensions
from ..config import load_or_create_config
from ..services import gowa_botoes
from ..services.gowa import aplicar_webhook
from ..services.notifier_manager import NotificationError
from ..services.whatsapp_autoatendimento import responder, url_para_compartilhar, validar
from ..services.whatsapp_webhooks import PROVEDORES, autenticado, mensagem_privada

logger = logging.getLogger(__name__)
whatsapp_bp = Blueprint('whatsapp', __name__)
_em_andamento = set()
_trava = Lock()


@whatsapp_bp.post('/gowa/aplicar')
@login_required
@admin_required
def aplicar_no_gowa():
    if not request.is_json:
        return jsonify(success=False, message='Envie a solicitação pelo painel.'), 415
    config = load_or_create_config()
    if not (config.get('WHATSAPP_ENABLED') and config.get('WHATSAPP_AUTO_ENABLED')
            and config.get('WHATSAPP_PROVIDER') == 'gowa'):
        return jsonify(success=False, message='Ative o WhatsApp e o autoatendimento pelo GOWA.'), 400
    erro = validar(config)
    if erro:
        return jsonify(success=False, message=erro), 400
    base = url_para_compartilhar(config.get('APP_BASE_URL'))
    if not base:
        return jsonify(success=False, message='Configure a URL pública do painel antes de aplicar o webhook.'), 400
    mensagem, status = aplicar_webhook(config, base.rstrip('/') + url_for('whatsapp.receber'))
    return jsonify(success=status == 200, message=mensagem), status


@whatsapp_bp.post('/webhook')
@extensions.limiter.exempt
def receber():
    config = load_or_create_config()
    provedor = config.get('WHATSAPP_PROVIDER')
    if not (config.get('WHATSAPP_ENABLED') and config.get('WHATSAPP_AUTO_ENABLED') and provedor in PROVEDORES):
        return '', 204
    request.max_content_length = 1024 * 1024
    if not autenticado(provedor, config.get('WHATSAPP_WEBHOOK_SECRET'), request):
        return '', 403

    evento = request.get_json(silent=True)
    instancia = (config.get('WHATSAPP_INSTANCE') or '').strip()
    mensagem = mensagem_privada(evento, provedor, instancia, botoes_gowa=gowa_botoes.ativos(config))
    if not mensagem:
        return '', 204
    destino, texto, mensagem_id = mensagem
    sessao = evento.get('session_id') if provedor == 'gowa' else None
    if sessao is not None and not isinstance(sessao, str):
        return '', 204
    dispositivo = evento.get('device_id', '') if provedor == 'gowa' else instancia
    origem = f"{provedor}|{dispositivo}|{destino}|{mensagem_id}"
    chave = 'wa:' + hashlib.sha256(origem.encode()).hexdigest()
    # A confirmação de envio cobre também os reenvios do webhook.
    with _trava:
        if extensions.cache.get(chave):
            return '', 204
        if chave in _em_andamento:
            return '', 503
        _em_andamento.add(chave)
    try:
        id_dispositivo = (sessao or instancia) if provedor == 'gowa' else None
        resposta = responder(config, destino, texto, sessao_gowa=id_dispositivo)
        if resposta:
            cabecalho_dispositivo = quote(id_dispositivo, safe='@') if id_dispositivo else None
            extensions.notifier_manager.enviar_resposta_whatsapp(
                destino, resposta, chave[:17], config, cabecalho_dispositivo)
            extensions.cache.set(chave, True, timeout=86400)
    except NotificationError:
        logger.warning("WhatsApp (%s): falha ao atender a mensagem recebida.", provedor)
        return '', 502
    finally:
        with _trava:
            _em_andamento.discard(chave)
    return '', 204
