"""Rotas para o bot de autoatendimento."""
import base64
import hmac
import io
import logging
from sqlalchemy.exc import SQLAlchemyError

import qrcode
import requests
from flask import Blueprint, abort, flash, jsonify, redirect, request, url_for
from flask_login import current_user, login_required

from .auth import admin_required
from ..config import load_or_create_config
from ..extensions import db, limiter
from ..models import UserProfile
from ..services import audit, telegram_vinculo
from ..services.telegram_autoatendimento import endereco, processar_vinculo, responder, segredo

logger = logging.getLogger(__name__)
telegram_bp = Blueprint('telegram', __name__)


def _api(config, metodo, **dados):
    try:
        response = requests.post(f"https://api.telegram.org/bot{config['TELEGRAM_BOT_TOKEN']}/{metodo}",
                                 json=dados, timeout=8, allow_redirects=False)
        body = response.json()
        if response.ok and isinstance(body, dict) and body.get('ok'):
            return body.get('result')
        logger.warning("Telegram recusou %s (HTTP %s).", metodo, response.status_code)
    except requests.RequestException as exc:
        logger.warning("Falha na chamada ao Telegram (%s): %s.", metodo, type(exc).__name__)
    except ValueError:
        logger.warning("Resposta inválida do Telegram em %s.", metodo)
    audit.registar('telegram.falha', detalhes={'metodo': metodo})
    return None


@telegram_bp.post('/conectar')
@login_required
@admin_required
def conectar():
    verificar_origem()
    config = load_or_create_config()
    if not config.get('AUTO_BOT_ENABLED'):
        return jsonify(success=False, message='Ative o bot e salve as configurações primeiro.'), 400
    bot = _api(config, 'getMe')
    info = _api(config, 'getWebhookInfo') if bot else None
    if isinstance(info, dict) and info.get('url') and info['url'] != endereco(config, 'telegram.receber'):
        return jsonify(success=False, message='Webhook externo em uso. Configure um bot exclusivo para o painel.'), 409
    if not bot or not isinstance(info, dict) or not _api(
            config, 'setWebhook', url=endereco(config, 'telegram.receber'),
            secret_token=segredo(config), allowed_updates=['message']):
        return jsonify(success=False, message='Confira o token e a URL pública HTTPS do painel.'), 502
    logger.info("Telegram conectado: webhook registrado.")
    return jsonify(success=True, message=f"Bot conectado: @{bot['username']}.")


@telegram_bp.post('/vincular')
@login_required
@limiter.limit("10 per minute", override_defaults=False)
def vincular():
    return operacao(current_user.id, redirecionar=not request.is_json)


@telegram_bp.post('/status')
@login_required
@limiter.limit("20 per minute; 240 per hour")
def situacao_telegram_da_conta():
    return operacao(current_user.id, somente_consulta=True)


def verificar_origem():
    if request.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
        abort(403)
    if request.origin and request.origin.rstrip('/') != request.host_url.rstrip('/'):
        abort(403)


def _verificar_fila(config, uid, codigo, aprovacao):
    resultado = telegram_vinculo.verificar_fila(config, uid, codigo, aprovacao)
    if resultado.motivo:
        return resultado.motivo
    if resultado.chat_id:
        texto = ('/confirmar_' if aprovacao else '/start vincular_') + codigo
        resposta, botoes = processar_vinculo(config, resultado.chat_id, texto)
        if resposta:
            # Envio único, depois do commit. Um timeout não comprova a não entrega.
            entregue = _api(config, 'sendMessage', chat_id=resultado.chat_id, text=resposta, reply_markup=botoes)
            if not entregue and botoes and botoes.get('one_time_keyboard'):
                return telegram_vinculo.FALHOU


def _qr(link):
    if not link:
        return None
    imagem = io.BytesIO()
    qrcode.make(link, box_size=6).save(imagem, format='PNG')
    return 'data:image/png;base64,' + base64.b64encode(imagem.getvalue()).decode('ascii')


def operacao(uid, segredo=None, redirecionar=False, somente_consulta=False):
    verificar_origem()
    config = load_or_create_config()
    if not config.get('TELEGRAM_ENABLED') or not config.get('TELEGRAM_BOT_TOKEN'):
        return jsonify(success=False, estado='indisponivel'), 503
    dados = request.get_json(silent=True) or {}
    if not isinstance(dados, dict):
        abort(400)
    acao = 'gerar' if redirecionar else dados.get('acao', 'status')
    if somente_consulta and acao not in ('status', 'verificar'):
        abort(400)
    try:
        estado, segundos = telegram_vinculo.consultar(
            uid, segredo, acao == 'cancelar', codigo=dados.get('codigo'), config=config)
        link = modo = None
        if acao == 'gerar' and estado not in ('vinculado', 'sessao'):
            db.session.rollback()
            nome = telegram_vinculo.nome_do_bot(config, _api)
            info = _api(config, 'getWebhookInfo') if nome else None
            if not isinstance(info, dict):
                return jsonify(success=False, estado='indisponivel'), 503
            webhook = info.get('url')
            if webhook and (not config.get('APP_BASE_URL') or webhook != endereco(config, 'telegram.receber')):
                audit.registar('telegram.falha', detalhes={'motivo': 'webhook_externo'})
                return jsonify(success=False, estado='ocupado'), 409
            modo = 'webhook' if webhook else 'fila'
            estado, codigo = telegram_vinculo.solicitar(config, uid, segredo, modo)
            if codigo:
                link = telegram_vinculo.link_de_vinculo(config, 'vincular_' + codigo, nome)
                segundos = int(telegram_vinculo.VALIDADE.total_seconds())
        elif acao == 'verificar' and estado in ('pendente', 'aprovar'):
            motivo = _verificar_fila(config, uid, dados.get('codigo'), estado == 'aprovar')
            if motivo:
                audit.registar('telegram.falha', detalhes={'motivo': motivo})
                return jsonify(success=False, estado=motivo), 503
            estado, segundos = telegram_vinculo.consultar(uid, segredo)
        if redirecionar and link:
            response = redirect(link, 303)
        else:
            response = jsonify(success=estado not in ('sessao', 'conflito'), estado=estado,
                               vinculado=estado == 'vinculado', segundos=segundos, link=link, qr=_qr(link),
                               verificar_fila=bool(link and modo == 'fila'))
            response.status_code = {'sessao': 403, 'conflito': 409}.get(estado, 200)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except SQLAlchemyError:
        db.session.rollback()
        audit.registar('telegram.falha', detalhes={'motivo': 'banco'})
        return jsonify(success=False, estado='indisponivel'), 503


@telegram_bp.post('/desvincular')
@login_required
def desvincular():
    verificar_origem()
    telegram_vinculo.desvincular(current_user.id)
    logger.info("Telegram: vínculo removido em Minha conta.")
    if request.is_json:
        return jsonify(success=True, estado='disponivel')
    flash('Vínculo de autoatendimento removido.', 'success')
    return redirect(url_for('main.account_page'), 303)


@telegram_bp.post('/admin/<media_user_id>')
@login_required
@admin_required
@limiter.limit("10 per minute", override_defaults=False)
def administrar(media_user_id):
    verificar_origem()
    dados = request.get_json(silent=True)
    if not isinstance(dados, dict):
        abort(400)
    perfil = db.session.get(UserProfile, media_user_id)
    if not perfil:
        abort(404)
    if dados.get('acao') == 'remover':
        telegram_vinculo.desvincular(media_user_id)
        return jsonify(success=True)
    # O administrador não recebe o desafio. Apenas o titular autenticado
    # poderá gerá-lo em Minha conta.
    config = load_or_create_config()
    if (dados.get('acao') != 'solicitar' or not config.get('TELEGRAM_ENABLED')
            or not config.get('TELEGRAM_BOT_TOKEN') or not config.get('APP_BASE_URL', '').startswith('https://')
            or not (perfil.telegram_user or '').isdigit()):
        return jsonify(success=False), 400
    enviado = _api(config, 'sendMessage', chat_id=perfil.telegram_user,
                   text='Para confirmar seu Telegram, entre em Minha conta e escolha Vincular Telegram.',
                   reply_markup={'inline_keyboard': [[{'text': 'Minha conta',
                                                       'url': endereco(config, 'main.account_page')}]]})
    if not enviado:
        return jsonify(success=False), 502
    audit.registar('telegram.solicitar_admin')
    return jsonify(success=True)


@telegram_bp.post('/webhook')
@limiter.exempt
def receber():
    config = load_or_create_config()
    if config.get('TELEGRAM_ENABLED') is not True or not config.get('TELEGRAM_BOT_TOKEN'):
        return '', 204
    assinatura = request.headers.get('X-Telegram-Bot-Api-Secret-Token', '')
    if not hmac.compare_digest(assinatura.encode(), segredo(config).encode()):
        logger.warning("Telegram: webhook recusado por assinatura inválida.")
        abort(403)
    update = request.get_json(silent=True)
    msg = update.get('message') if isinstance(update, dict) else None
    if not isinstance(msg, dict):
        return '', 204
    chat = msg.get('chat')
    if not isinstance(chat, dict) or not isinstance(msg.get('from'), dict):
        return '', 204
    texto = msg.get('text')
    if (chat.get('type') != 'private' or type(chat.get('id')) is not int
            or msg['from'].get('is_bot') or type(msg['from'].get('id')) is not int
            or chat['id'] <= 0 or chat['id'] != msg.get('from', {}).get('id') or not isinstance(texto, str)):
        return '', 204
    vinculo = processar_vinculo(config, str(chat['id']), texto.strip())
    if vinculo:
        resposta, botoes = vinculo
        if not resposta:
            return '', 204
        return jsonify(method='sendMessage', chat_id=chat['id'], text=resposta, reply_markup=botoes)
    if not config.get('AUTO_BOT_ENABLED'):
        return '', 204
    logger.debug("Telegram: mensagem privada recebida pelo webhook.")
    resposta, botoes = responder(config, str(chat['id']), texto.strip())
    return jsonify(method='sendMessage', chat_id=chat['id'], text=resposta, reply_markup=botoes)
