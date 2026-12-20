"""Rotas para o bot de autoatendimento."""
import hmac
import logging
import re
from sqlalchemy.exc import SQLAlchemyError

import requests
from flask import Blueprint, abort, flash, jsonify, redirect, request, url_for
from flask_login import current_user, login_required

from .auth import admin_required
from ..config import load_or_create_config
from ..extensions import db, limiter
from ..services import telegram_vinculo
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
    return None


@telegram_bp.post('/conectar')
@login_required
@admin_required
def conectar():
    config = load_or_create_config()
    if not config.get('AUTO_BOT_ENABLED'):
        return jsonify(success=False, message='Ative o bot e salve as configurações primeiro.'), 400
    bot = _api(config, 'getMe')
    if not bot or not _api(config, 'setWebhook', url=endereco(config, 'telegram.receber'),
                           secret_token=segredo(config), allowed_updates=['message']):
        return jsonify(success=False, message='Confira o token e a URL pública HTTPS do painel.'), 502
    logger.info("Telegram conectado: webhook registrado.")
    return jsonify(success=True, message=f"Bot conectado: @{bot['username']}.")


@telegram_bp.post('/vincular')
@login_required
@limiter.limit("10 per minute", override_defaults=False)
def vincular():
    return operacao(current_user.id, redirecionar=not request.is_json)


def verificar_origem():
    if request.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site'):
        abort(403)
    if request.origin and request.origin.rstrip('/') != request.host_url.rstrip('/'):
        abort(403)


def operacao(uid, segredo=None, redirecionar=False):
    verificar_origem()
    config = load_or_create_config()
    if not config.get('TELEGRAM_ENABLED') or not config.get('TELEGRAM_BOT_TOKEN'):
        return jsonify(success=False, estado='indisponivel'), 503
    dados = request.get_json(silent=True) or {}
    if not isinstance(dados, dict):
        abort(400)
    acao = 'gerar' if redirecionar else dados.get('acao', 'status')
    try:
        estado, segundos = telegram_vinculo.consultar(uid, segredo, acao == 'cancelar')
        link = None
        if acao == 'gerar' and estado not in ('vinculado', 'sessao'):
            bot = _api(config, 'getMe')
            if not bot or not re.fullmatch(r'[A-Za-z0-9_]+', bot.get('username', '')):
                return jsonify(success=False, estado='indisponivel'), 503
            estado, codigo = telegram_vinculo.solicitar(config, uid, segredo)
            if codigo:
                link = f"https://t.me/{bot['username']}?start=vincular_{codigo}"
                segundos = 900
        if redirecionar and link:
            response = redirect(link, 303)
        else:
            response = jsonify(success=estado not in ('sessao', 'conflito'), estado=estado,
                               vinculado=estado == 'vinculado', segundos=segundos, link=link)
            response.status_code = {'sessao': 403, 'conflito': 409}.get(estado, 200)
        response.headers['Cache-Control'] = 'no-store'
        return response
    except SQLAlchemyError:
        db.session.rollback()
        return jsonify(success=False, estado='indisponivel'), 503


@telegram_bp.post('/desvincular')
@login_required
def desvincular():
    verificar_origem()
    telegram_vinculo.desvincular(current_user.id)
    logger.info("Telegram: vínculo removido em Minha conta.")
    flash('Vínculo de autoatendimento removido.', 'success')
    return redirect(url_for('main.account_page'), 303)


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
