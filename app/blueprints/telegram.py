"""Rotas para o bot de autoatendimento."""
import base64
import hmac
import io
import logging
import re
from datetime import datetime, timezone

from flask_babel import gettext as _
from sqlalchemy.exc import SQLAlchemyError

import qrcode
import requests
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, request, url_for
from flask_login import current_user, login_required

from .auth import admin_required
from ..config import load_or_create_config
from ..extensions import db, limiter
from ..models import TelegramVinculo, UserProfile
from ..services import audit, telegram_vinculo
from ..services.telegram_autoatendimento import (
    endereco, pedido_de_aprovacao, processar_vinculo, responder, resposta_do_vinculo, segredo, validar, validar_transporte,
)

logger = logging.getLogger(__name__)
telegram_bp = Blueprint('telegram', __name__)


def _api(config, metodo, **dados):
    try:
        response = requests.post(f"https://api.telegram.org/bot{config['TELEGRAM_BOT_TOKEN']}/{metodo}",
                                 json=dados, timeout=3 if metodo in ('answerCallbackQuery', 'editMessageText', 'editMessageReplyMarkup') else 8,
                                 allow_redirects=False)
        body = response.json()
        if response.ok and isinstance(body, dict) and body.get('ok'):
            return body.get('result')
        if metodo == 'getMe' and response.status_code in (401, 404):
            return {}
        logger.warning("Telegram recusou %s (HTTP %s).", metodo, response.status_code)
    except requests.RequestException as exc:
        logger.warning("Falha na chamada ao Telegram (%s): %s.", metodo, type(exc).__name__)
    except ValueError:
        logger.warning("Resposta inválida do Telegram em %s.", metodo)
    audit.registar('telegram.falha', detalhes={'metodo': metodo})
    return None


def _tipos(info):
    # WebhookInfo omite o filtro padrão. Em getUpdates, omitir o argumento
    # mantém a configuração do token, inclusive a de outros consumidores.
    filtro = info.get('allowed_updates')
    if filtro is None or filtro == []:
        return True, True
    if not isinstance(filtro, list):
        return False, False
    return 'message' in filtro, 'callback_query' in filtro


@telegram_bp.post('/diagnostico')
@login_required
@admin_required
@limiter.limit("6 per minute", override_defaults=False)
def diagnostico():
    verificar_origem()
    config = load_or_create_config()
    ativo = config.get('TELEGRAM_ENABLED')
    desativado, habilitado = _("Desabilitado"), _("Habilitado")
    incompleto, indisponivel = _("Configuração incompleta"), _("Indisponível")
    status = incompleto if ativo else desativado
    api = mensagens = callbacks = vinculo = notificacoes = _("Não verificado") if ativo else desativado
    auto = desativado
    if ativo and config.get('AUTO_BOT_ENABLED'):
        auto = incompleto if validar(config) else _("Não verificado")
    if ativo and not config.get('TELEGRAM_BOT_TOKEN'):
        notificacoes = vinculo = incompleto
    nome = webhook = modo = erro = "—"
    pendentes = None
    orientar = fila = False
    if ativo and config.get('TELEGRAM_BOT_TOKEN'):
        bot = _api(config, 'getMe')
        status = _("Token inválido") if bot == {} else _("Telegram indisponível")
        api = notificacoes = vinculo = indisponivel
        if isinstance(bot, dict) and re.fullmatch(r'[a-zA-Z0-9_]{1,32}', bot.get('username') or ''):
            api, notificacoes = _("Operacional"), habilitado
            nome = '@' + bot['username']
            info = _api(config, 'getWebhookInfo')
            if isinstance(info, dict) and isinstance(info.get('url'), str):
                url = info.get('url')
                proprio = url and config.get('APP_BASE_URL') and url == endereco(config, 'telegram.receber')
                pendentes = info.get('pending_update_count')
                if type(pendentes) is not int:
                    pendentes = None
                webhook = _("Conectado") if proprio else _("Webhook externo") if url else _("Desconectado")
                fila = not url
                modo = _("Webhook") if proprio else _("Externo") if url else _("Fila curta")
                status = webhook if url else _("Fila congestionada") if (pendentes or 0) >= 100 else _("Conectado")
                if info.get('last_error_message') or info.get('last_error_date'):
                    erro = _("Falha de entrega")
                    try:
                        erro += ' · ' + datetime.fromtimestamp(info['last_error_date'], timezone.utc).isoformat()
                    except (KeyError, ValueError, TypeError, OverflowError, OSError):
                        pass
                mensagem, botao = _tipos(info)
                orientar = bool(proprio and not (mensagem and botao))
                if orientar:
                    webhook = _("Requer reconexão")
                if proprio or not url:
                    mensagens = habilitado if mensagem else desativado
                    callbacks = habilitado if botao else desativado
                    if mensagem and (url or (pendentes or 0) < 100):
                        vinculo = habilitado if botao else _("Somente sem aprovação")
                else:
                    mensagens = callbacks = indisponivel
                if auto not in (incompleto, desativado):
                    auto = habilitado if proprio and mensagem else indisponivel
    return jsonify(bot=status, nome=nome, webhook=webhook, metodo=modo,
                   api=api, mensagens=mensagens, callbacks=callbacks, vinculo=vinculo,
                   notificacoes=notificacoes, auto=auto, fila=fila,
                   pendentes=pendentes, erro=erro, verificado=datetime.now(timezone.utc).isoformat(),
                   reconectar=orientar, **telegram_vinculo.inconsistencias())


@telegram_bp.post('/conectar')
@login_required
@admin_required
def conectar():
    verificar_origem()
    config = load_or_create_config()
    if not config.get('TELEGRAM_ENABLED'):
        return jsonify(success=False, message=_('Ative o Telegram e salve as configurações primeiro.')), 400
    if erro := validar_transporte(config):
        return jsonify(success=False, message=_(erro)), 400
    if not current_app.secret_key or not re.fullmatch(r'[a-zA-Z0-9_-]{1,256}', segredo(config)):
        return jsonify(success=False, message=_('Confira a chave de autenticação do painel.')), 400
    bot = _api(config, 'getMe')
    if not isinstance(bot, dict) or not re.fullmatch(r'[a-zA-Z0-9_]{1,32}', bot.get('username') or ''):
        return jsonify(success=False, message=_('Não foi possível validar o bot. Confira o token.')), 502
    info = _api(config, 'getWebhookInfo')
    if isinstance(info, dict) and info.get('url') and info['url'] != endereco(config, 'telegram.receber'):
        return jsonify(success=False, message='Webhook externo em uso. Configure um bot exclusivo para o painel.'), 409
    if not isinstance(info, dict) or not isinstance(info.get('url'), str) or not _api(
            config, 'setWebhook', url=endereco(config, 'telegram.receber'),
            secret_token=segredo(config), allowed_updates=['message', 'callback_query']):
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


def _callback(config, dados):
    decisao = telegram_vinculo.ler_callback(dados)
    estado, perfil = 'expirado', None
    if decisao:
        chat, codigo, recusar = decisao
        estado, perfil = telegram_vinculo.confirmar(config, codigo, chat, True, callback=True, recusar=recusar)
    concluido = estado in ('vinculado', 'recusado')
    if isinstance(dados.get('id'), str):
        aviso = {
            'repetido': '✅ Este vínculo já foi confirmado.',
            'ja_recusado': 'Esta solicitação já foi recusada.',
            'botao_expirado': '⏳ Este link expirou. Gere um novo no painel.',
            'substituido': 'Uma solicitação mais recente está disponível.',
            'falha': 'Não foi possível confirmar agora. Tente novamente.',
        }.get(estado, 'Solicitação inválida, encerrada ou expirada.')
        _api(config, 'answerCallbackQuery', callback_query_id=dados['id'], **({} if concluido else {'text': aviso}))
    if not concluido:
        if estado in ('botao_expirado', 'substituido'):
            _api(config, 'editMessageReplyMarkup', chat_id=chat, message_id=dados['message']['message_id'],
                 reply_markup={'inline_keyboard': []})
        return
    if estado == 'recusado':
        texto = ('❌ Solicitação recusada\n\nO vínculo não foi realizado. Se você não reconhece '
                 'essa solicitação, nenhuma ação adicional é necessária.')
    else:
        texto = '✅ Solicitação confirmada.'
    editada = _api(config, 'editMessageText', chat_id=chat, message_id=dados['message']['message_id'],
                   text=texto, reply_markup={'inline_keyboard': []})
    if estado == 'vinculado':
        # O chat pode ter sido removido durante a chamada de edição.
        vinculo = TelegramVinculo.query.filter_by(chat_id=chat).populate_existing().first()
        if not vinculo:
            return
        atual = db.session.get(UserProfile, vinculo.media_user_id, populate_existing=True)
        if atual is not perfil or not telegram_vinculo.confirmado(atual, vinculo):
            return
        resposta, botoes = resposta_do_vinculo(config, estado, perfil)
        _api(config, 'sendMessage', chat_id=chat, text=resposta, reply_markup=botoes)
    elif not editada:
        _api(config, 'sendMessage', chat_id=chat, text=texto)


def _verificar_fila(config, uid, codigo, aprovacao):
    resultado = telegram_vinculo.verificar_fila(config, uid, codigo, aprovacao)
    if resultado.motivo:
        return resultado.motivo
    if resultado.callback:
        return _callback(config, resultado.callback)
    if resultado.chat_id:
        texto = ('/confirmar_' if aprovacao else '/start vincular_') + codigo
        resposta, botoes = processar_vinculo(config, resultado.chat_id, texto)
        if resposta:
            # Envio único, depois do commit. Um timeout não comprova a não entrega.
            entregue = _api(config, 'sendMessage', chat_id=resultado.chat_id, text=resposta, reply_markup=botoes)
            if not entregue and botoes and botoes.get('inline_keyboard'):
                telegram_vinculo.falhou_envio(config, botoes['inline_keyboard'][0][0]['callback_data'][5:])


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
    consultas = ('status', 'retomar', 'acompanhar', 'verificar')
    if acao not in consultas and (somente_consulta or acao not in ('gerar', 'reenviar', 'cancelar')):
        abort(400)
    versao = dados.get('versao')
    # Clientes antigos consultavam "status" sem referência ao expirar.
    # Só uma retomada explícita pode recuperar a versão da solicitação atual.
    if (acao in ('cancelar', 'reenviar', 'acompanhar') and not versao
            or dados.get('acao') in ('status', 'verificar') and not (versao or dados.get('codigo'))):
        return jsonify(success=False, estado='substituido'), 409
    try:
        estado, segundos, detalhes = telegram_vinculo.consultar(
            uid, segredo, acao == 'cancelar', codigo=dados.get('codigo'), config=config, versao=versao)
        if acao == 'status' and not (versao or dados.get('codigo')):
            detalhes.pop('versao', None)
        link = modo = None
        if acao == 'gerar' and estado not in ('vinculado', 'sessao', 'substituido'):
            db.session.rollback()
            nome = telegram_vinculo.nome_do_bot(config, _api)
            info = _api(config, 'getWebhookInfo') if nome else None
            if not isinstance(info, dict) or not isinstance(info.get('url'), str):
                return jsonify(success=False, estado='indisponivel'), 503
            webhook = info.get('url')
            if webhook and (not config.get('APP_BASE_URL') or webhook != endereco(config, 'telegram.receber')):
                audit.registar('telegram.falha', detalhes={'motivo': 'webhook_externo'})
                return jsonify(success=False, estado='ocupado'), 409
            modo = 'webhook' if webhook else 'fila'
            if modo == 'fila' and type(info.get('pending_update_count')) is int and info['pending_update_count'] >= 100:
                return jsonify(success=False, estado='fila'), 503
            mensagens, callbacks = _tipos(info)
            estado, codigo = telegram_vinculo.solicitar(
                config, uid, segredo, modo, versao, mensagens=mensagens, callbacks=callbacks)
            segundos, detalhes = 0, {}
            if codigo or estado == 'vinculado':
                estado, segundos, detalhes = telegram_vinculo.consultar(uid, segredo, codigo=codigo, config=config)
                if codigo and segundos:
                    link = telegram_vinculo.link_de_vinculo(config, 'vincular_' + codigo, nome)
        elif acao == 'reenviar' and estado == 'aprovar':
            reserva = telegram_vinculo.reenviar(config, uid, segredo, versao)
            if reserva:
                chat, pedido = reserva
                texto, botoes = pedido_de_aprovacao(config, pedido)
                if not _api(config, 'sendMessage', chat_id=chat, text=texto, reply_markup=botoes):
                    telegram_vinculo.falhou_envio(config, pedido[1])
            estado, segundos, detalhes = telegram_vinculo.consultar(uid, segredo, versao=versao)
        elif acao == 'verificar' and estado in ('pendente', 'aprovar'):
            motivo = _verificar_fila(config, uid, dados.get('codigo'), estado == 'aprovar')
            if motivo:
                audit.registar('telegram.falha', detalhes={'motivo': motivo})
                return jsonify(success=False, estado=motivo), 503
            estado, segundos, detalhes = telegram_vinculo.consultar(
                uid, segredo, versao=versao, codigo=dados.get('codigo'), config=config)
        if redirecionar and link:
            response = redirect(link, 303)
        else:
            http = {'sessao': 403, 'conflito': 409, 'substituido': 409, 'incompativel': 409}
            response = jsonify(success=estado not in http, estado=estado, vinculado=estado == 'vinculado',
                               segundos=segundos, link=link, qr=_qr(link), **detalhes)
            response.status_code = http.get(estado, 200)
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
    dados = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(dados, dict):
        abort(400)
    try:
        telegram_vinculo.desvincular(current_user.id, dados)
    except telegram_vinculo.ConflitoTelegram:
        estado, segundos, detalhes = telegram_vinculo.consultar(current_user.id)
        return jsonify(success=False, estado=estado, segundos=segundos, desatualizado=True, **detalhes), 409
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
        try:
            telegram_vinculo.desvincular(media_user_id, dados)
        except telegram_vinculo.ConflitoTelegram:
            return jsonify(success=False, message=_("Telegram alterado em outra sessão. Recarregue o perfil.")), 409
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
    if isinstance(update, dict) and isinstance(update.get('callback_query'), dict):
        _callback(config, update['callback_query'])
        return '', 204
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
