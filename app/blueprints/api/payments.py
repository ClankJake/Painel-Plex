import logging
import hmac
from contextlib import nullcontext
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import secrets
from filelock import Timeout
import csv
from io import StringIO
import threading
import json
from datetime import datetime, date, timezone

from flask import Blueprint, jsonify, request, url_for, current_app, Response, stream_with_context
from flask_login import current_user, login_required
from flask_babel import gettext as _

from ... import extensions
from ...config import load_or_create_config
from ..auth import admin_required
from ...locks import trava_por_chave
from ...services import pendencias, pix
from ...models import UserProfile, PixPayment, Task
from ...extensions import limiter
from ...services.data_manager import get_app_timezone, normalize_coupon_code
from ...utils.log_sanitizer import mask_token
from ...utils.identity import normalize_user_id
from ...services import audit
from ...services.pricing_manager import dinheiro
from ...services.resumo_da_conta import dias_ate_vencimento

logger = logging.getLogger(__name__)
payments_api_bp = Blueprint('payments_api', __name__)

# Período máximo de uma exportação. Não é um limite arbitrário: é o que impede
# que um pedido de "desde sempre" leia a tabela inteira num só relatório.
CSV_MAX_INTERVALO_DIAS = 366

# Caracteres que transformam uma célula em fórmula ao abrir o ficheiro no Excel
# ou no Google Sheets.
CSV_PREFIXOS_PERIGOSOS = ('=', '+', '-', '@', '\t', '\r')


def _csv_seguro(valor):
    """
    Neutraliza texto que o Excel interpretaria como fórmula.

    ⚠️ Isto protege contra CSV injection: o nome de utilizador vem do Plex, não
    do administrador. Alguém chamado '=cmd|...' conseguia que a fórmula corresse
    na máquina de quem abrisse o relatório de contabilidade. Prefixar com uma
    plica força a célula a ser tratada como texto.
    """
    if valor is None:
        return ''
    texto = str(valor)
    if texto[:1] in CSV_PREFIXOS_PERIGOSOS:
        return "'" + texto
    return texto


def _dinheiro_csv(valor):
    """Formata um valor monetário no formato português/brasileiro (vírgula decimal)."""
    try:
        return f"{float(valor or 0):.2f}".replace('.', ',')
    except (TypeError, ValueError):
        return "0,00"


def _data_local_csv(created_at_iso, local_tz):
    """
    Converte a data guardada (UTC) para o fuso do painel.

    Sem isto, o relatório mostrava horas em UTC enquanto o dashboard mostrava as
    mesmas transações na hora local — três horas de diferença no Brasil.
    """
    try:
        dt = datetime.fromisoformat(created_at_iso)
    except (TypeError, ValueError):
        return _csv_seguro(created_at_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(local_tz).strftime('%Y-%m-%d %H:%M:%S')

# ==========================================
# PROCESSAMENTO DE PAGAMENTOS EM BACKGROUND
# ==========================================

def _avisar_administrador(titulo, mensagem, link=None):
    """Manda ao celular do administrador o que acabou de acontecer no caixa.

    O sino do painel já registava estes avisos, mas só os vê quem tem a página
    aberta: um pagamento confirmado de madrugada esperava por alguém abrir o
    painel. Aqui o mesmo texto vai por notificação push.

    ⚠️ **Nunca derruba o processamento do pagamento.** Um erro a avisar seria,
    sem isto, um pagamento marcado como 'FALHOU' depois de a assinatura já ter
    sido renovada.
    """
    try:
        extensions.push_manager.enviar_ao_administrador(
            'pagamento', titulo, mensagem, url=link, tag='pagamento')
    except Exception as e:
        logger.warning(f"Não foi possível avisar o administrador por push: {e}")


def _processar_indicacoes_apos_pagamento(media_user_id, *, premiar_indicador=True):
    """Executado depois que o pagamento confirmado já aparece no histórico."""
    if not load_or_create_config().get('REFERRAL_ENABLED'):
        return True
    gestor = extensions.referral_manager
    if premiar_indicador:
        resultado = gestor.reward_referrer_on_payment(media_user_id)
        if not resultado.get('success'):
            return False
    return gestor.liberar_recompensas_retidas(media_user_id).get('success', False)


def recuperar_efeito(tipo, alvo):
    """Cada efeito tem sua própria confirmação. Nenhum deles renova a assinatura."""
    dados = extensions.data_manager
    try:
        with trava_por_chave(tipo, alvo, timeout=0):
            if not pendencias.iniciar(tipo, alvo):
                return
            if tipo == 'telas':
                with trava_por_chave('acesso', alvo):
                    extensions.db.session.expire_all()
                    perfil = dados.get_user_profile(alvo)
                    if perfil and perfil.get('screen_limit') is not None:
                        if perfil.get('pending_invite_link') or perfil['status'] != 'active':
                            return
                        # Um plano mais recente pode ter substituído o do recibo.
                        resultado = extensions.media_server.update_screen_limit(alvo, perfil['screen_limit'])
                        if resultado is False or (isinstance(resultado, dict) and not resultado.get('success')):
                            return
                    pendencias.concluir(tipo, alvo)
                    extensions.db.session.commit()
                return

            pagamento = dados.get_pix_payment(alvo)
            if not pagamento or pagamento['status'] != 'CONCLUIDA':
                return
            uid = pagamento['media_user_id']
            if tipo == 'pix_token':
                with trava_por_chave('acesso', uid):
                    dados.rodar_payment_token(uid, txid=alvo)
                return
            if tipo == 'pix_indicacoes':
                premiar = not pagamento['is_proration'] and pagamento['value'] > 0
                if _processar_indicacoes_apos_pagamento(uid, premiar_indicador=premiar):
                    pendencias.concluir(tipo, alvo)
                    extensions.db.session.commit()
    except Timeout:
        return
    except Exception as erro:
        extensions.db.session.rollback()
        logger.warning("Efeito %s pendente para %s (%s).", tipo, mask_token(alvo), type(erro).__name__)


def _run_payment_processing_in_thread(app, txid):
    """PROCESSANDO já foi pago. Só retomamos operações com registro recuperável."""
    with app.test_request_context('/'):
        try:
            with trava_por_chave('pix', txid, timeout=0):
                if not pendencias.iniciar('pix', txid):
                    return
                payment = extensions.data_manager.get_pix_payment(txid)
                if not payment or payment['status'] != 'PROCESSANDO':
                    return
                with trava_por_chave('cobranca', payment['media_user_id']):
                    _aplicar_pagamento(payment)
        except Timeout:
            return
        except Exception as erro:
            extensions.db.session.rollback()
            logger.error("Falha no processamento do pagamento %s (%s).", mask_token(txid), type(erro).__name__)


def _aplicar_pagamento(payment):
    dados = extensions.data_manager
    servidor = extensions.media_server
    uid, txid = payment['media_user_id'], payment['txid']
    if _bloqueio_manual(uid):
        raise ValueError("Acesso bloqueado pelo administrador.")
    if payment.get('coupon_code'):
        coupon = dados.get_coupon_by_code(payment['coupon_code'])
        if coupon and coupon.get('owner_id') and (
                coupon['owner_id'] != normalize_user_id(uid) or coupon['use_count'] or not coupon['is_active']):
            raise ValueError('Cupom indisponível.')
    if payment.get('referral_credit_used'):
        dados.garantir_reserva_pix(txid, uid, payment['referral_credit_used'])
    profile = dados.get_user_profile(uid)
    if not profile:
        raise ValueError("Perfil do pagamento ainda indisponível.")
    if payment.get('is_proration'):
        with trava_por_chave('acesso', uid):
            extensions.db.session.expire_all()
            profile = dados.get_user_profile(uid)
            limite = int(payment['screens'])
            anterior = profile.get('screen_limit')
            if anterior is None or limite < int(anterior) or profile.get('status') == 'inactive':
                raise ValueError("Upgrade incompatível com o perfil atual.")
            if not dados.concluir_upgrade_pix(txid, uid, limite):
                return
        recuperar_efeito('telas', uid)
        recuperar_efeito('pix_indicacoes', txid)
        _avisar_upgrade(payment, uid, profile, limite)
        return

    config = load_or_create_config()
    reativando = profile.get('status') == 'inactive'
    hora = config.get("UNIVERSAL_EXPIRATION_TIME", "23:59") if config.get("UNIVERSAL_EXPIRATION_ENABLED") else None
    vencimento = servidor.renew_subscription(
        uid, 1, screens=payment.get('screens'), base_mode='expiry_date',
        expiration_time_str=hora, is_reactivation=reativando, pagamento_pix=txid,
    )
    # A recriação pelo Jellyfin pode transferir a cobrança para outro identificador.
    pagamento = dados.get_pix_payment(txid)
    if not pagamento or pagamento['status'] != 'CONCLUIDA':
        raise RuntimeError("Renovação ainda não aplicada.")
    uid = pagamento['media_user_id']
    recuperar_efeito('pix_token', txid)
    recuperar_efeito('telas', uid)
    recuperar_efeito('pix_indicacoes', txid)
    atualizado = dados.get_user_profile(uid)
    try:
        usuario = servidor.get_user_by_id(uid) or dict(id=uid, username=atualizado['username'], email=atualizado.get('email'))
        servidor.notifier_manager.send_renewal_notification(usuario, vencimento, atualizado)
    except Exception:
        logger.exception("Falha ao notificar a renovação concluída.")
    _avisar_renovacao(payment, uid, atualizado, reativando)
    if extensions.socketio:
        texto = _("Pagamento confirmado.")
        extensions.socketio.emit('user_list_updated', {'message': texto}, namespace='/dashboard')


def _avisar_upgrade(payment, media_user_id, profile_upgrade, novo_limite):
    aviso_pessoa = _("O seu plano foi atualizado para %(screens)d tela(s)!", screens=int(novo_limite))
    extensions.data_manager.create_notification(
        message=aviso_pessoa, category='success',
        link=url_for('main.account_page'), media_user_id=media_user_id
    )
    # O upgrade pró-rata é o único pagamento que não passa
    # pelo notificador (não é uma renovação): sem isto, quem
    # paga é o único a não receber aviso nenhum.
    try:
        extensions.push_manager.enviar(
            media_user_id, _("Plano atualizado"), aviso_pessoa,
            url='/account', tag='plano')
    except Exception as e:
        logger.warning(f"Não foi possível avisar por push o upgrade de plano: {e}")
    aviso_admin = _("%(username)s fez upgrade para %(screens)d tela(s). Pagamento de %(value)s confirmado.",
                    username=profile_upgrade.get('username'), screens=int(novo_limite),
                    value=f"R$ {payment['value']:.2f}")
    extensions.data_manager.create_notification(
        message=aviso_admin, category='success', link=url_for('main.users_page')
    )
    _avisar_administrador(_("Upgrade de plano"), aviso_admin, '/users')
    if extensions.socketio:
        extensions.socketio.emit('new_notification', namespace='/')


def _avisar_renovacao(payment, media_user_id, profile, is_reactivation):
    if profile.get('pending_invite_link'):
        extensions.data_manager.create_notification(
            message=_("Pagamento confirmado. Aceite o convite para concluir a reativação."),
            category='success', link=url_for('main.account_page'), media_user_id=media_user_id)
        if extensions.socketio:
            extensions.socketio.emit('new_notification', namespace='/')
    elif is_reactivation:
        aviso_admin = _("O usuário %(username)s reativou a conta. Pagamento de %(value)s confirmado.", username=profile['username'], value=f"R$ {payment['value']:.2f}")
        extensions.data_manager.create_notification(
            message=aviso_admin, category='success', link=url_for('main.users_page')
        )
        _avisar_administrador(_("Conta reativada"), aviso_admin, '/users')
        extensions.data_manager.create_notification(
            message=_("Sua conta foi reativada com sucesso! Pagamento de %(value)s confirmado.", value=f"R$ {payment['value']:.2f}"),
            category='success', link=url_for('main.account_page'), media_user_id=media_user_id
        )
        if extensions.socketio:
            extensions.socketio.emit('new_notification', namespace='/')
    else:
        aviso_admin = _("Pagamento de %(username)s (%(value)s) confirmado.", username=profile['username'], value=f"R$ {payment['value']:.2f}")
        extensions.data_manager.create_notification(
            message=aviso_admin, category='success', link=url_for('main.users_page')
        )
        _avisar_administrador(_("Pagamento confirmado"), aviso_admin, '/users')
        extensions.data_manager.create_notification(
            message=_("A sua renovação de %(value)s foi confirmada.", value=f"R$ {payment['value']:.2f}"),
            category='success', link=url_for('main.account_page'), media_user_id=media_user_id
        )
        if extensions.socketio:
            extensions.socketio.emit('new_notification', namespace='/')


def _process_successful_payment(txid):
    """Inicia o processamento verificando atomicamente o estado."""
    app = current_app._get_current_object()
    try:
        if not extensions.data_manager.confirmar_recebimento_pix(txid):
            return False
        audit.registar('pagamento.confirmar', alvo_tipo='pagamento', alvo_id=txid)

    except Exception as e:
        logger.error("Erro ao atualizar o pagamento %s (%s).", mask_token(txid), type(e).__name__)
        extensions.db.session.rollback()
        return

    thread = threading.Thread(target=_run_payment_processing_in_thread, args=(app, txid))
    thread.daemon = True
    thread.start()
    return True

# ==========================================
# ROTAS DE GERAÇÃO E ESTADO DE COBRANÇAS
# ==========================================

def _bloqueio_manual(uid):
    bloqueio = extensions.data_manager.get_blocked_user(uid)
    return bool(bloqueio and bloqueio.get('block_reason') not in ('expired', 'trial_expired'))


def _acesso_bloqueado():
    return jsonify(success=False, code='blocked', message=_("Conta bloqueada. Entre em contato com o administrador.")), 403


def _impedimento(perfil, publico):
    from ...services.xp.store import reactivation_pending
    uid = perfil['media_user_id']
    if perfil.get('pending_invite_link') or reactivation_pending(uid, perfil.get('expiration_job_id')):
        return jsonify(success=False, code='reactivation_pending',
                       message=_("A reativação ainda está em andamento.")), 409
    if publico and perfil.get('status') != 'inactive' and perfil.get('expiration_date'):
        config = load_or_create_config()
        try:
            dias = dias_ate_vencimento(perfil['expiration_date'])
            if -int(config.get("PAYMENT_LINK_GRACE_PERIOD_DAYS", 7)) <= dias <= int(config.get("DAYS_TO_NOTIFY_EXPIRATION", 7)):
                return None
        except (TypeError, ValueError):
            pass
        return jsonify(success=False, code='outside_window',
                       message=_("Renovação indisponível por este link. Acesse Minha Conta.")), 403


def _token_do_pedido(data):
    if 'token' in data or 'token' in request.args:
        return data.get('token', request.args.get('token')) or ''
    if request.referrer and '/pay/' in request.referrer:
        return request.referrer.split('/pay/')[-1].split('?')[0].split('/')[0]
    return None


@payments_api_bp.route('/options')
@limiter.limit("20 per minute")
def get_payment_options():
    token = request.args.get('token')
    is_public_request = token is not None
    user_profile = None
    if is_public_request:
        profile_from_token, erro = extensions.data_manager.validar_payment_token(token)
        if erro:
            return jsonify(success=False, code=erro,
                           message=_("Link inválido ou expirado. Solicite um novo link.")), 410 if erro == 'expired_token' else 400
        user_profile = extensions.data_manager._row_to_dict(profile_from_token)
    elif current_user.is_authenticated:
        user_profile = extensions.data_manager.get_user_profile(normalize_user_id(current_user.id))

        # 🐛 O ADMINISTRADOR NÃO TEM PERFIL LOCAL (ver `/account/details`), e
        # também não tem assinatura para renovar. Isto respondia 400, que a
        # página da conta tratava como falha de todo o carregamento — o
        # administrador não conseguia abrir a "Minha Conta". Não ter planos não
        # é um erro do pedido: é a resposta certa para quem não compra nada.
        if not user_profile and not current_user.is_admin():
            return jsonify(success=False, code='missing_profile', message=_("Perfil não encontrado.")), 404
        if not user_profile:
            return jsonify({"success": True, "prices": {}, "providers": {},
                            "can_downgrade": False,
                            "requires_proration_for_upgrade": False}), 200

    if not user_profile:
        # Aqui sim: ou veio um token que não existe, ou não veio ninguém.
        return jsonify({"success": False, "message": _("Usuário não especificado ou token inválido.")}), 400

    config = load_or_create_config()
    if _bloqueio_manual(user_profile['media_user_id']):
        return _acesso_bloqueado()
    if anterior := pix.pendente(user_profile['media_user_id']):
        if pix.permitido(anterior, user_profile, is_public_request):
            return jsonify(success=True, prices={}, providers={}, pending=pix.resumo(anterior))
        return jsonify(success=False, code='other_payment',
                       message=_("Existe outra operação em andamento. Acesse Minha Conta.")), 409
    if user_profile.get('pending_invite_link'):
        return jsonify(success=True, prices={}, providers={}, reactivation=_acesso(user_profile))
    if impedimento := _impedimento(user_profile, is_public_request):
        return impedimento
    available_prices = extensions.pricing_manager.get_available_plans(user_profile, is_public_request)
    
    if not available_prices:
        if not config.get('SCREEN_PRICES') and not config.get('RENEWAL_PRICE'):
            return jsonify(success=False, code='no_prices', message=_("Nenhum preço configurado. Fale com o administrador.")), 404
        return jsonify(success=False, code='plan_unavailable',
                       message=_("O plano contratado está indisponível. Acesse Minha Conta ou fale com o administrador.")), 404

    enabled_providers = {
        "efi": config.get("EFI_ENABLED"), 
        "mercadopago": config.get("MERCADOPAGO_ENABLED"),
        "gates2b": config.get("GATES2B_ENABLED")
    }
    credit = 0
    if config.get("REFERRAL_ENABLED"):
        owner_id = profile_from_token.media_user_id if is_public_request else normalize_user_id(current_user.id)
        credit = extensions.data_manager.get_available_referral_credit(owner_id)
    # O link público mostra só o abatimento aplicável ao plano, nunca o saldo total.
    amounts = {"available_credit": credit}
    if is_public_request:
        amounts = {"payable_prices": {
            plan: float(max(0, dinheiro(price) - dinheiro(credit)))
            for plan, price in available_prices.items()
        }}
    return jsonify({
        **amounts, "quote_revision": pix.versao(user_profile), "gateway_available": any(enabled_providers.values()),
        "success": True, "prices": available_prices, "providers": enabled_providers,
        "can_downgrade": True,
        # Indica que subir de plano agora exige o pro-rata (renovação a preço
        # cheio com mais telas está bloqueada até perto do vencimento).
        "requires_proration_for_upgrade": extensions.pricing_manager.requires_proration_for_upgrade(user_profile)
    })

@payments_api_bp.route('/validate-coupon', methods=['POST'])
@limiter.limit("5 per minute", override_defaults=False)
def validate_coupon_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(success=False, message=_("Dados inválidos.")), 400

    token = _token_do_pedido(data)
        
    media_user_id = None
    
    if token is not None:
        profile = extensions.data_manager.perfil_por_payment_token(token)
        if profile:
            media_user_id = profile.media_user_id
    elif current_user.is_authenticated:
        media_user_id = normalize_user_id(current_user.id)
        
    if not media_user_id:
        return jsonify({"success": False, "message": _("Usuário não autorizado ou token inválido.")}), 404

    if not data.get('code') or data.get('screens') is None:
        return jsonify({"success": False, "message": "Código e plano são obrigatórios."}), 400

    if not _plano_valido(data):
        return jsonify(success=False, message=_("Plano inválido.")), 400
    prorata = data.get('proration') is True
    if token and (prorata or str(data['screens']) not in extensions.pricing_manager.get_available_plans(
            extensions.data_manager._row_to_dict(profile), True)):
        return jsonify(success=False, message=_("Plano indisponível.")), 400
    calculation = extensions.pricing_manager.calculate_price(
        screens=str(data['screens']), coupon_code=normalize_coupon_code(data.get('code')), media_user_id=media_user_id,
        apply_referral_credit=not prorata
    )
    if token:
        calculation.pop('referral_credit_available', None)
    if calculation.get('success') and not prorata:
        calculation['discounted_price'] = round(calculation['discounted_price'], 2)
    if prorata and calculation.get('success'):
        try:
            screens = int(data['screens'])
        except (ValueError, TypeError):
            return jsonify(success=False, message=_("Número de telas inválido.")), 400
        quote = extensions.pricing_manager.calculate_upgrade_proration(media_user_id, screens)
        if not quote.get('eligible'):
            return jsonify(success=False, message=quote.get('reason') or _("Upgrade não disponível.")), 400
        calculation['discounted_price'] = _valor_upgrade(quote, calculation)
        calculation['original_price'] = quote['amount']
    return jsonify(calculation)


def _plano_valido(data):
    telas = str(data.get('screens'))
    return (telas.isascii() and telas.isdecimal() and len(telas) <= 6
            and str(int(telas)) == telas and isinstance(data.get('proration', False), bool))


def _valor_upgrade(quote, calculation):
    """Mesma proporção de desconto na prévia da conta e na cobrança."""
    if quote.get('is_free'):
        return 0.0
    original = calculation.get('original_price') or 0
    if not calculation.get('coupon_applied') or original <= 0:
        return round(quote['amount'], 2)
    liquido = Decimal(str(quote['amount'])) * Decimal(str(calculation['discounted_price'])) / Decimal(str(original))
    return float(max(Decimal(0), liquido).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))


@payments_api_bp.route('/upgrade-quote', methods=['POST'])
@login_required
def get_upgrade_quote():
    """
    Devolve quanto custaria fazer upgrade de plano agora (pro-rata), sem criar
    qualquer cobrança. Serve para a interface mostrar o valor antes de o
    utilizador confirmar.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not _plano_valido(data):
        return jsonify(success=False, message=_("Número de telas inválido.")), 400
    new_screens = int(data['screens'])

    quote = extensions.pricing_manager.calculate_upgrade_proration(normalize_user_id(current_user.id), new_screens)
    return jsonify({"success": True, **quote})


@payments_api_bp.route('/create-charge', methods=['POST'])
@limiter.limit("3 per minute", override_defaults=False)
def create_charge_route():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(success=False, message=_("Dados inválidos.")), 400

    token = _token_do_pedido(data)

    media_user_id, username = None, None

    if token is not None:
        profile_model = extensions.data_manager.perfil_por_payment_token(token)
        if profile_model:
            media_user_id, username = profile_model.media_user_id, profile_model.username
    elif current_user.is_authenticated:
        media_user_id, username = normalize_user_id(current_user.id), current_user.username
    
    if not media_user_id:
        return jsonify({"success": False, "message": _("Usuário não especificado ou token inválido.")}), 400

    # O saldo cotado fica reservado até a cobrança ser gravada, inclusive quando
    # o crédito cobre o valor inteiro e a renovação termina neste mesmo pedido.
    if not _plano_valido(data):
        return jsonify(success=False, message=_("Plano inválido.")), 400
    codigo = normalize_coupon_code(data.get('coupon_code'))
    try:
        with trava_por_chave('cobranca', media_user_id, 0), (
            trava_por_chave('cupom', codigo, 0) if codigo else nullcontext()
        ):
            extensions.db.session.expire_all()
            if token is not None:
                perfil = extensions.data_manager.perfil_por_payment_token(token)
                if not perfil or perfil.media_user_id != media_user_id:
                    return jsonify(success=False, message=_("Link inválido ou expirado.")), 400
            return _criar_cobranca_do_usuario(data, media_user_id, username, publico=bool(token))
    except Timeout:
        return jsonify(success=False, message=_("Você já tem uma cobrança em processamento. Tente novamente em instantes.")), 409


def _criar_cobranca_do_usuario(data, media_user_id, username, *, publico=False):
    provider = data.get('provider')
    screens_str = str(data['screens'])
    # Forma canónica (maiúsculas, sem espaços) para que o código guardado na
    # cobrança seja o mesmo que a validação e o relatório vêem.
    coupon_code = normalize_coupon_code(data.get('coupon_code')) or None
    try:
        screens = int(screens_str) if screens_str is not None else 0
    except (ValueError, TypeError):
        return jsonify({"success": False, "message": _("Número de telas inválido.")}), 400

    profile = extensions.data_manager.get_user_profile(media_user_id)
    if not profile:
        return jsonify({"success": False, "message": _("Perfil não encontrado.")}), 404

    if _bloqueio_manual(media_user_id):
        return _acesso_bloqueado()
    chave = pix.chave_pedido(media_user_id, publico)
    anterior = PixPayment.query.filter_by(request_key=chave).first() if chave else None
    anterior = anterior or pix.pendente(media_user_id)
    if anterior:
        if (anterior.deleted_at is None and anterior.media_user_id == media_user_id
                and pix.permitido(anterior, profile, publico)):
            compativel = (anterior.screens == screens and anterior.coupon_code == coupon_code
                          and anterior.is_proration == data.get('proration', False)
                          and (anterior.provider == provider or (not anterior.value and not provider))
                          and data.get('expected_cents', int(dinheiro(anterior.value) * 100)) == int(dinheiro(anterior.value) * 100))
            if chave and chave == anterior.request_key and compativel:
                if not anterior.value:
                    return jsonify(success=True, free_renewal=True, **_acesso(profile))
                return jsonify(success=True, **pix.resumo(anterior))
            if anterior.status != 'CONCLUIDA':
                return jsonify(success=False, pending=pix.resumo(anterior),
                               message=_("Confira a cobrança anterior antes de continuar.")), 409
        return jsonify(success=False, message=_("Verifique a operação anterior em Minha Conta.")), 409
    if impedimento := _impedimento(profile, publico):
        return impedimento
    if 'quote_revision' in data and data['quote_revision'] != pix.versao(profile):
        return jsonify(success=False, code='subscription_changed',
                       message=_("A assinatura mudou. Confira os dados atualizados antes de continuar.")), 409
    planos = extensions.pricing_manager.get_available_plans(profile, publico)
    if screens_str not in planos or (publico and data.get('proration')):
        return jsonify(success=False, message=_("Plano indisponível.")), 400

    user_email = profile.get('email')
    user_info = {
        "media_user_id": media_user_id, "username": username,
        "name": profile.get('name', username), "email": user_email
    }

    # 🔼 UPGRADE PRO-RATA: se o pedido vier marcado como upgrade e o utilizador for
    # elegível, cobramos apenas a DIFERENÇA proporcional aos dias restantes, em vez
    # do preço cheio de um novo ciclo.
    is_proration_request = bool(data.get('proration'))
    proration_quote = None
    if is_proration_request:
        proration_quote = extensions.pricing_manager.calculate_upgrade_proration(media_user_id, screens)
        if not proration_quote.get('eligible'):
            return jsonify({"success": False, "message": proration_quote.get('reason') or _("Upgrade não disponível.")}), 400

    # 🔒 Bloqueio do upgrade a preço cheio a meio do ciclo: sem isto, renovar
    # normalmente com mais telas dava ao utilizador os dias restantes já com o plano
    # superior sem pagar a diferença — tornando o pro-rata sempre desvantajoso e,
    # na prática, inútil.
    if not is_proration_request and screens > int(profile.get('screen_limit') or 0):
        if extensions.pricing_manager.requires_proration_for_upgrade(profile):
            # 🐛 Só bloqueamos se o pro-rata for MESMO uma alternativa viável para
            # este plano. Sem esta verificação, um utilizador cujo pro-rata não
            # fosse elegível (valor abaixo do mínimo sem oferta gratuita, dias
            # insuficientes, preço em falta...) ficava sem qualquer forma de subir
            # de plano: a renovação normal bloqueada e o pro-rata indisponível.
            alternativa = extensions.pricing_manager.calculate_upgrade_proration(media_user_id, screens)
            if alternativa.get('eligible'):
                return jsonify({
                    "success": False,
                    "requires_proration": True,
                    "message": _("Para aumentar o número de telas agora, use a opção de pagar apenas a diferença. A troca de plano em uma renovação completa fica disponível perto do vencimento.")
                }), 400

    price_calculation = extensions.pricing_manager.calculate_price(
        screens_str, coupon_code, media_user_id, apply_referral_credit=not is_proration_request
    )
    if not price_calculation.get("success"):
        return jsonify(price_calculation), 400

    final_price = price_calculation.get("discounted_price")
    # Crédito que ESTA cobrança pretende usar. Ainda não foi debitado: fica apenas
    # registado no pagamento e só sai do saldo quando o pagamento for confirmado.
    referral_credit_to_use = float(price_calculation.get("referral_credit_applied") or 0)

    if is_proration_request and proration_quote:
        final_price = _valor_upgrade(proration_quote, price_calculation)
        # Crédito de indicações não se acumula aqui (o valor já é reduzido).
        referral_credit_to_use = 0.0

    # O saldo reservado e os preços podem mudar entre abrir o link e confirmar.
    # O valor do navegador nunca define a cobrança: apenas impede uma divergência.
    final_price = float(dinheiro(final_price))
    if 'expected_cents' in data:
        if type(data['expected_cents']) is not int or data['expected_cents'] != int(dinheiro(final_price) * 100):
            return jsonify(success=False, price_changed=True,
                           message=_("O total mudou. Atualize os valores e confira o total antes de continuar.")), 409

    # 🔼 UPGRADE PRO-RATA COM VALOR ZERO (ex: cupão de 100%, ou diferença abaixo do
    # mínimo). Este ramo TEM de vir antes do bloco de renovação gratuita: sem ele, um
    # pedido de upgrade acabava tratado como renovação normal e o utilizador ganhava
    # um mês inteiro em vez de apenas trocar de plano — que foi exatamente o que
    # acontecia ao usar um cupão de 100% para subir de telas.
    if is_proration_request and final_price <= 0:
        try:
            with trava_por_chave('acesso', media_user_id):
                extensions.data_manager.aplicar_upgrade_gratuito(media_user_id, screens, coupon_code)
            recuperar_efeito('telas', media_user_id)

            extensions.data_manager.create_notification(
                message=_("O seu plano foi atualizado para %(screens)d tela(s)!", screens=screens),
                category='success', link=url_for('main.account_page'), media_user_id=media_user_id
            )
            if extensions.socketio:
                extensions.socketio.emit('new_notification', namespace='/')

            return jsonify({
                "success": True, "free_upgrade": True,
                **_acesso(extensions.data_manager.get_user_profile(media_user_id)),
                "message": _("Plano atualizado para %(screens)d tela(s)! O seu vencimento não foi alterado.", screens=screens)
            })
        except Exception as e:
            logger.error("Falha no upgrade gratuito (%s).", type(e).__name__)
            return jsonify(success=False, message=_("Não foi possível confirmar o upgrade agora.")), 500

    if final_price <= 0:
        try:
            is_reactivation = (profile.get('status') == 'inactive')

            if is_reactivation and not profile.get('email'):
                plex_user = extensions.media_server.get_user_by_id(media_user_id) or {}
                profile['email'] = plex_user.get('email') or profile.get('username')
                extensions.data_manager.set_user_profile(media_user_id, {'email': profile['email']})

            renewal_base_mode = 'today' if is_reactivation else 'expiry_date'
            config = load_or_create_config()
            expiration_time = config.get("UNIVERSAL_EXPIRATION_TIME", "23:59") if config.get("UNIVERSAL_EXPIRATION_ENABLED") else None
            
            pagamento_com_credito = {
                'txid': f"manual_{secrets.token_hex(12)}",
                'credito': referral_credit_to_use,
                'request_key': chave,
                'original_cents': int(dinheiro(price_calculation['original_price']) * 100),
                'coupon_code': coupon_code,
            }
            new_expiration_date = extensions.media_server.renew_subscription(
                media_user_id, 1, screens=screens, base_mode=renewal_base_mode,
                expiration_time_str=expiration_time, is_reactivation=is_reactivation,
                pagamento_com_credito=pagamento_com_credito,
            )
            recibo = extensions.data_manager.get_pix_payment(pagamento_com_credito['txid'])
            media_user_id = recibo['media_user_id']

            recuperar_efeito('pix_indicacoes', recibo['txid'])
            recuperar_efeito('pix_token', recibo['txid'])

            refreshed_profile = extensions.data_manager.get_user_profile(media_user_id)
            try:
                if is_reactivation:
                    aviso_admin = _("O usuário %(username)s reativou a conta sem custo.", username=username)
                    aviso_usuario = _("Sua conta foi reativada gratuitamente com sucesso!")
                else:
                    aviso_admin = _("Renovação sem custo de %(username)s confirmada.", username=username)
                    aviso_usuario = _("Sua renovação sem custo foi confirmada.")
                extensions.data_manager.create_notification(
                    message=aviso_admin, category='success', link=url_for('main.users_page'))
                extensions.data_manager.create_notification(
                    message=aviso_usuario, category='success', link=url_for('main.account_page'),
                    media_user_id=media_user_id)
                if extensions.socketio:
                    extensions.socketio.emit('new_notification', namespace='/')
                    extensions.socketio.emit('user_list_updated', {'message': aviso_admin}, namespace='/dashboard')
                user_info['media_user_id'] = media_user_id
                extensions.media_server.notifier_manager.send_renewal_notification(
                    user_info, new_expiration_date, refreshed_profile)
            except Exception:
                logger.exception("Falha ao notificar a renovação sem custo já concluída.")

            return jsonify({
                "success": True, 
                "free_renewal": True, 
                **_acesso(refreshed_profile),
                "message": _("Renovação gratuita confirmada.")
            })
            
        except Exception as e:
            logger.error("Falha na renovação gratuita (%s).", type(e).__name__)
            extensions.db.session.rollback()
            return jsonify({"success": False, "message": _("Ocorreu um erro interno ao ativar.")}), 500

    config = load_or_create_config()
    
    provider_map = {
        'EFI': ('EFI_ENABLED', extensions.efi_manager.create_pix_charge if hasattr(extensions, 'efi_manager') else None),
        'MERCADOPAGO': ('MERCADOPAGO_ENABLED', extensions.mercado_pago_manager.create_pix_payment if hasattr(extensions, 'mercado_pago_manager') else None),
        'GATES2B': ('GATES2B_ENABLED', extensions.gates2b_manager.create_pix_charge if hasattr(extensions, 'gates2b_manager') else None)
    }

    config_key, charge_func = provider_map.get(provider, (None, None)) if isinstance(provider, str) else (None, None)

    if not charge_func or not config.get(config_key):
        return jsonify(success=False, code='provider_unavailable',
                       message=_("Escolha um provedor de pagamento disponível."))

    original = proration_quote['amount'] if is_proration_request else price_calculation['original_price']
    try:
        operacao = pix.reservar(user_info, final_price, provider, screens, coupon_code,
                               referral_credit_to_use, is_proration_request, original, chave)
    except ValueError:
        return jsonify(success=False, code='reservation_changed',
                       message=_("A reserva mudou. Confira as opções de pagamento novamente.")), 409
    user_info['operation_id'] = operacao
    try:
        result = charge_func(
            user_info, final_price, screens, coupon_code,
            referral_credit_used=referral_credit_to_use, is_proration=is_proration_request,
        )
        if result.get('not_sent') or result.get('rejected'):
            if extensions.data_manager.update_pix_payment_status(operacao, 'FALHOU'):
                return jsonify(success=False, message=result.get('message') or _("O provedor recusou a cobrança."))
        if result.get('success'):
            pix.vincular(operacao, result.get('txid') or result.get('payment_id'),
                         result.get('pix_copy_paste'), result.get('expires_at'))
    except Exception as erro:
        extensions.db.session.rollback()
        logger.warning("Criação de PIX inconclusiva em %s (%s).", provider, type(erro).__name__)
    linha = PixPayment.query.filter_by(operation_id=operacao).populate_existing().one()
    resposta = pix.resumo(linha)
    if linha.status == 'ATIVA' and not resposta['requires_review']:
        resposta.update(pix.codigo_pix(linha))
    if provider == 'MERCADOPAGO':
        resposta['payment_id'] = linha.txid
    return jsonify(success=True, **resposta)


def _acesso(profile):
    from ...services.xp.screens import effective_limit
    from ...services.resumo_da_conta import vencimento_local
    if not profile:
        return dict(user_status='unknown', invite_link=None)
    uid = profile['media_user_id']
    convite = profile.get('pending_invite_link')
    bloqueio = extensions.data_manager.get_blocked_user(uid)
    status = 'inactive' if convite or bloqueio else profile.get('status', 'unknown')
    try:
        fim = vencimento_local(profile.get('expiration_date')).strftime('%d/%m/%Y')
    except (TypeError, ValueError):
        fim = None
    if bloqueio and bloqueio.get('block_reason') not in ('expired', 'trial_expired'):
        convite = None
    return dict(user_status=status, invite_link=convite, expiration_date_formatted=fim,
                effective_screens=effective_limit(uid, profile.get('screen_limit')),
                access_pending=bool(bloqueio or pendencias.existe('telas', uid)))


@payments_api_bp.route('/status/<string:txid>')
@limiter.limit("60 per minute")
def get_payment_status_route(txid):
    extensions.db.session.expire_all()
    payment = extensions.data_manager.get_pix_payment(txid)
    linha = PixPayment.query.filter_by(operation_id=txid, deleted_at=None).first()
    if linha and not payment:
        payment = extensions.data_manager.get_pix_payment(linha.txid)
    if not linha:
        linha = extensions.db.session.get(PixPayment, txid)
    autorizado = linha and pix.titular(linha)
    if not payment or (linha and linha.operation_id and not autorizado):
        return jsonify(success=False, status="NOT_FOUND"), 404
    indisponivel = False
    if payment['status'] == 'ATIVA':
        indisponivel = _consultar_gateway(payment) is None
        extensions.db.session.expire_all()
        if linha:
            linha = PixPayment.query.filter_by(operation_id=txid).first() or extensions.db.session.get(PixPayment, txid)
            payment = extensions.data_manager.get_pix_payment(linha.txid) if linha else None
            if not payment:
                return jsonify(success=False, status='NOT_FOUND'), 404
    status = payment['status']
    chave = payment.get('txid', txid)
    revisao = status in _LEGADOS and pendencias.existe('pix_revisao', chave)
    confirmado = status in ('PROCESSANDO', 'CONCLUIDA') or revisao
    revisao = revisao or pendencias.existe('pix_divergencia', chave) or (
        autorizado and status != 'CONCLUIDA' and _bloqueio_manual(payment['media_user_id']))
    extra = {}
    if autorizado and status == 'PROCESSANDO':
        tarefa = extensions.db.session.get(Task, pendencias.chave('pix', chave))
        extra['integration_delayed'] = bool(tarefa and (tarefa.progress_current or 0) > 1)
    if autorizado and status == 'CONCLUIDA':
        extra = _acesso(extensions.data_manager.get_user_profile(payment['media_user_id']))
        extra['is_proration'] = payment.get('is_proration', False)
    if autorizado and status == 'ATIVA' and not revisao:
        extra.update(expires_at=linha.expires_at, uncertain=not linha.pix_code)
        if request.headers.get('X-Resume-Pix') == '1' and not indisponivel:
            extra.update(pix.codigo_pix(linha))
    return jsonify(success=True, status=status, financial_confirmed=confirmado,
                   applied=None if revisao else status == 'CONCLUIDA', requires_review=revisao,
                   unavailable=indisponivel and not (confirmado or revisao), can_retry=(not revisao and status in ('EXPIRADA','CANCELADA','FALHOU')),
                   **extra)


_LEGADOS = ('FALHOU', 'PROCESSANDO', 'EXPIRADA', 'CANCELADA')
_GATEWAYS = ('EFI', 'MERCADOPAGO', 'GATES2B', 'BPIX')


def _confirmar_retorno(payment, provider, valor, moeda='BRL'):
    if not payment or payment['provider'] != provider or payment['status'] not in ('ATIVA', *_LEGADOS):
        return False
    try:
        recebido = Decimal(str(valor))
        if moeda != 'BRL' or not recebido.is_finite() or recebido != Decimal(str(payment['value'])):
            raise ValueError
    except (InvalidOperation, ValueError):
        extensions.data_manager.registrar_divergencia_pix(payment['txid'])
        logger.warning("Valor divergente ou ausente no retorno %s.", mask_token(payment['txid']))
        return False
    if payment['status'] in _LEGADOS:
        # Versões anteriores podiam falhar depois de já prorrogar a assinatura.
        # O comprovante do banco, sozinho, não prova que falta a renovação.
        extensions.data_manager.registrar_revisao_pix(payment['txid'], payment['status'])
        return False
    return _process_successful_payment(payment['txid'])


def _confirmar_gates(pagamento, dados):
    if not isinstance(dados, dict):
        return False
    estado = str(dados.get('international_status') or dados.get('status') or '').strip().upper()
    if estado not in {'PAID', 'PAYMENT_RECEIVED', 'PAGAMENTO REALIZADO', 'APPROVED', 'COMPLETED'}:
        return False
    try:
        if Decimal(str(dados.get('refundedAmount', 0))) != 0:
            return False
    except InvalidOperation:
        return False
    tentativa = dados.get('lastConfirmedAttempt') or {}
    if (not isinstance(tentativa, dict) or tentativa.get('paymentMethod', 'PIX') != 'PIX'
            or tentativa.get('status', 'CONFIRMED') != 'CONFIRMED'):
        return False
    if pagamento['provider'] == 'GATES2B':
        referencia = dados.get('externalReference')
        if referencia and pagamento.get('external_reference') and referencia != pagamento['external_reference']:
            return False
    return _confirmar_retorno(pagamento, pagamento['provider'],
                              dados.get('grossAmount', dados.get('amount')), dados.get('currency', 'BRL'))


def _recuperar_codigo(linha, dados):
    """Alguns bancos fornecem o código apenas na consulta de detalhes."""
    if linha.provider == 'EFI':
        codigo = dados.get('pixCopiaECola')
        if not codigo and (dados.get('loc') or {}).get('id'):
            codigo = extensions.efi_manager.pix_copia_e_cola(dados['loc']['id'])
    elif linha.provider == 'MERCADOPAGO':
        if (dados.get('external_reference') != linha.operation_id or dados.get('currency_id') != 'BRL'
                or dados.get('payment_method_id') != 'pix'
                or Decimal(str(dados.get('transaction_amount'))) != Decimal(str(linha.value))):
            return
        codigo = ((dados.get('point_of_interaction') or {}).get('transaction_data') or {}).get('qr_code')
    elif linha.provider == 'GATES2B':
        if (dados.get('externalReference') != linha.operation_id or dados.get('currency') != 'BRL'
                or Decimal(str(dados.get('grossAmount'))) != Decimal(str(linha.value))):
            return
        info = dados.get('checkoutMeta') or (dados.get('attempt') or {}).get('checkoutMeta') or {}
        codigo = info.get('qr_text') or (info.get('pix') or {}).get('brCode')
    else:
        return
    if codigo:
        pix.vincular(linha.operation_id, linha.txid, codigo, pix.validade(dados))


def _consultar_gateway(payment):
    """Somente uma resposta conclusiva libera a reserva. None indica consulta inconclusiva."""
    provider, txid = payment['provider'], payment['txid']
    try:
        referencia = payment.get('external_reference')
        provisoria = referencia == txid and provider in ('MERCADOPAGO', 'GATES2B') and (
            PixPayment.query.filter_by(operation_id=txid, txid=txid).first() is not None)
        if provider in ('GATES2B', 'BPIX'):
            if provisoria:
                # Sem id da charge o vínculo depende do retorno assinado da Gates2b.
                return None
            resposta = extensions.gates2b_manager.detail_pix_charge(txid)
        elif provider == 'EFI':
            resposta = extensions.efi_manager.detail_pix_charge(txid)
        elif provider == 'MERCADOPAGO':
            remote = extensions.mercado_pago_manager.localizar_pix(txid) if provisoria else txid
            if not remote:
                return None
            resposta = extensions.mercado_pago_manager.get_payment_details(remote)
        else:
            return None
        dados = resposta.get('data') or {}
        if not resposta.get('success') or not isinstance(dados, dict):
            return None
        estado = str(dados.get('international_status') or dados.get('status') or '').strip().upper()
        if provider == 'MERCADOPAGO':
            if str(dados.get('id', remote)) != str(remote) or dados.get('payment_method_id', 'pix') != 'pix':
                return None
            if dados.get('external_reference') and dados['external_reference'] != referencia:
                return None
            if provisoria:
                if (dados.get('external_reference') != referencia or str(dados.get('id')) != str(remote)
                        or dados.get('currency_id') != 'BRL' or dados.get('payment_method_id') != 'pix'
                        or Decimal(str(dados.get('transaction_amount'))) != Decimal(str(payment['value']))):
                    return None
                info = (dados.get('point_of_interaction') or {}).get('transaction_data') or {}
                payment = pix.vincular(referencia, remote, info.get('qr_code'), pix.validade(dados))
                if not payment:
                    return None
                txid = str(remote)
            if estado == 'APPROVED':
                return _confirmar_retorno(payment, provider, dados.get('transaction_amount'), dados.get('currency_id'))
        elif provider == 'EFI':
            if dados.get('txid', txid) != txid:
                return None
            if estado == 'CONCLUIDA':
                pagamentos = dados.get('pix') or []
                valor = sum(Decimal(str(p['valor'])) for p in pagamentos) if pagamentos else dados.get('valor', {}).get('original')
                return _confirmar_retorno(payment, provider, valor)
            if estado == 'ATIVA':
                if dados.get('pix'):
                    # Existe um recebimento, mas o banco ainda não encerrou a cobrança.
                    return None
                # A Efí pode continuar respondendo ATIVA após o fim do calendário.
                fim = pix.validade(dados)
                if fim and datetime.fromisoformat(fim) <= datetime.now(timezone.utc):
                    estado = 'EXPIRADA'
        elif dados.get('externalReference') and referencia and dados['externalReference'] != referencia:
            return None
        elif _confirmar_gates(payment, dados):
            return True

        if estado in ('CANCELLED', 'CANCELED') and dados.get('status_detail') == 'expired':
            estado = 'EXPIRADA'
        terminal = {'EXPIRADA': 'EXPIRADA', 'EXPIRED': 'EXPIRADA', 'CANCELLED': 'CANCELADA',
                    'CANCELED': 'CANCELADA', 'CANCELADA': 'CANCELADA', 'REJECTED': 'FALHOU',
                    'FAILED': 'FALHOU', 'REMOVIDA_PELO_USUARIO_RECEBEDOR': 'CANCELADA',
                    'REMOVIDA_PELO_PSP': 'CANCELADA'}
        if estado in terminal and payment['status'] == 'ATIVA':
            extensions.data_manager.update_pix_payment_status(txid, terminal[estado])
            return False
        if estado in ('ATIVA', 'PENDING', 'WAITING_PAYMENT', 'OPEN', 'ACTIVE'):
            linha = extensions.db.session.get(PixPayment, txid)
            if linha and linha.operation_id and linha.status == 'ATIVA' and not linha.pix_code:
                _recuperar_codigo(linha, dados)
            return False
    except Exception as erro:
        extensions.db.session.rollback()
        logger.warning("Falha ao consultar pagamento %s no gateway %s (%s).", mask_token(txid), provider, type(erro).__name__)
    return None


_cursor_conciliacao = ''
_cursor_legados = ''


def conciliar_cobrancas():
    """Prioriza as ativas. Até oito consultas por lote, incluindo retornos tardios."""
    global _cursor_conciliacao, _cursor_legados
    consulta = extensions.db.session.query(PixPayment.txid).filter(
        PixPayment.deleted_at.is_(None), PixPayment.provider.in_(_GATEWAYS),
        ~extensions.db.session.query(Task.id).filter(
            Task.name.in_(('pix', 'pix_revisao')), Task.payload == PixPayment.txid
        ).exists(),
    ).order_by(PixPayment.txid)
    ativas = consulta.filter(PixPayment.status == 'ATIVA', PixPayment.txid > _cursor_conciliacao).limit(8).all()
    vagas = max(2, 8 - len(ativas))
    antigas = consulta.filter(PixPayment.status.in_(_LEGADOS), PixPayment.txid > _cursor_legados).limit(vagas).all()
    ativas = ativas[:8 - len(antigas)]
    # O vínculo com o id definitivo pode mudar a chave primária durante o lote.
    # Guardar as chaves antes da primeira consulta evita acessar uma linha expirada.
    for (txid,) in ativas + antigas:
        pagamento = extensions.data_manager.get_pix_payment(txid)
        if pagamento:
            _consultar_gateway(pagamento)
    _cursor_conciliacao = ativas[-1][0] if ativas and len(ativas) + len(antigas) == 8 else ''
    _cursor_legados = antigas[-1][0] if len(antigas) == vagas else ''


# ==========================================
# WEBHOOKS (ISENTOS DE LIMITES DE REDE)
# ==========================================

@payments_api_bp.route('/webhook/efi', methods=['POST', 'PUT', 'GET', 'OPTIONS'], strict_slashes=False)
@limiter.exempt
def efi_webhook():
    if request.method == 'OPTIONS':
        return '', 200

    config = load_or_create_config()
    
    if not config.get("EFI_USE_MTLS", True):
        hmac_secret = config.get("EFI_WEBHOOK_HMAC_SECRET")
        received_hmac = request.args.get('hmac')
        
        # 🔒 A comparação TEM de ser feita com 'compare_digest'. Um simples '!='
        # compara caractere a caractere e para no primeiro que difere — a
        # diferença no tempo de resposta é mensurável e permite descobrir o
        # segredo byte a byte (timing attack). O 'compare_digest' demora sempre
        # o mesmo tempo, independentemente de onde está a diferença.
        if not hmac_secret or not received_hmac or not hmac.compare_digest(str(hmac_secret), str(received_hmac)):
            logger.warning(f"Webhook Efí bloqueado: HMAC inválido ou ausente. IP: {request.remote_addr}")
            return jsonify(status="error", message="Invalid HMAC"), 403

    try:
        raw_data = request.get_data(as_text=True)
        if not raw_data:
            return jsonify(status="received"), 200
            
        notification_data = json.loads(raw_data)
    except Exception as e:
        logger.error(f"Formato JSON inválido recebido no Webhook Efí: {e}")
        return jsonify(status="error", message="Invalid JSON format"), 400

    try:
        if notification_data.get('evento') == 'teste_webhook': 
            logger.info("Webhook Efí: Evento de validação concluído.")
            return jsonify(status="received"), 200

        pix_array = notification_data.get('pix', [])
        for pix_notification in pix_array:
            txid = pix_notification.get('txid')
            
            if txid:
                payment = extensions.data_manager.get_pix_payment(txid)
                if payment and payment['provider'] == 'EFI' and payment['status'] in ('ATIVA', 'FALHOU', 'EXPIRADA', 'CANCELADA'):
                    _consultar_gateway(payment)

    except Exception as e:
        logger.error("Falha no webhook Efí (%s).", type(e).__name__)
        return jsonify(status="error", message="Server Error"), 500
        
    return jsonify(status="received"), 200

@payments_api_bp.route('/webhook/mercadopago', methods=['POST'])
@limiter.exempt
def mercadopago_webhook():
    data = request.json or {}
    try:
        if data.get("type") != "payment":
            return jsonify(status="ignored"), 200

        payment_id = str(data.get("data", {}).get("id"))

        # 🔒 Valida a assinatura HMAC antes de qualquer trabalho. Sem isto, um
        # atacante podia disparar pedidos em massa nesta rota (que é pública e
        # isenta de rate limit) e cada um provocaria uma chamada à API do Mercado
        # Pago, esgotando o rate limit da conta. Se não houver segredo configurado,
        # a validação é ignorada para não quebrar instalações existentes.
        valido, motivo = extensions.mercado_pago_manager.validate_webhook_signature(
            request.headers.get('x-signature'),
            request.headers.get('x-request-id'),
            payment_id
        )
        if not valido:
            logger.warning(f"Webhook do Mercado Pago rejeitado ({motivo}). IP: {request.remote_addr}")
            return jsonify(status="error", message="Invalid signature"), 401

        # A confirmação NUNCA se baseia no corpo recebido: consultamos sempre a API
        # para saber o estado real do pagamento.
        payment = extensions.data_manager.get_pix_payment(str(payment_id))
        if not payment or payment['provider'] != 'MERCADOPAGO':
            return jsonify(status="received"), 200
        mp_status_result = extensions.mercado_pago_manager.get_payment_details(payment_id)
        if not mp_status_result.get("success"):
            return jsonify(status="received"), 200

        detalhes = mp_status_result.get('data') or {}
        if (str(detalhes.get('id', payment_id)) != str(payment_id)
                or detalhes.get('payment_method_id', 'pix') != 'pix'
                or (detalhes.get('external_reference')
                    and detalhes['external_reference'] != payment.get('external_reference'))):
            return jsonify(status='received'), 200
        status = detalhes.get('status')

        if status == "approved":
            logger.info(f"Pagamento {mask_token(payment_id)} confirmado via Webhook Mercado Pago. A iniciar renovação.")
            dados = mp_status_result['data']
            _confirmar_retorno(payment, 'MERCADOPAGO', dados.get('transaction_amount'), dados.get('currency_id'))

        # 💸 REEMBOLSOS E ESTORNOS: antes só se tratava 'approved'. Um pagamento
        # devolvido ou contestado passava despercebido e o utilizador ficava com
        # acesso já pago de volta. Não revogamos o acesso automaticamente (pode ser
        # um reembolso parcial ou acordado), mas registamos e avisamos o
        # administrador para que decida.
        elif status == "cancelled" and payment['status'] == 'ATIVA':
            estado = 'EXPIRADA' if mp_status_result['data'].get('status_detail') == 'expired' else 'CANCELADA'
            extensions.data_manager.update_pix_payment_status(str(payment_id), estado)
        elif status in ("refunded", "charged_back") or (
                status == "cancelled" and payment['status'] in ('PROCESSANDO', 'CONCLUIDA')):
            _handle_mercadopago_reversal(payment_id, status)

    except Exception as e:
        logger.error("Falha no webhook Mercado Pago (%s).", type(e).__name__)
        return jsonify(status="error", message="Server Error"), 500
    return jsonify(status="received"), 200


def _handle_mercadopago_reversal(payment_id, status):
    """Regista um reembolso/estorno e notifica o administrador."""
    try:
        payment = extensions.data_manager.get_pix_payment(payment_id)
        if not payment:
            logger.warning(f"Reversão recebida para o pagamento {mask_token(payment_id)}, que não existe localmente.")
            return

        rotulos = {
            "refunded": _("reembolsado"),
            "charged_back": _("contestado (chargeback)"),
            "cancelled": _("cancelado"),
        }
        rotulo = rotulos.get(status, status)

        if not extensions.data_manager.update_pix_payment_status(payment_id, 'REVERTIDO'):
            return
        logger.warning("Reversão de pagamento %s (%s). Acesso mantido para revisão.",
                       mask_token(payment_id), rotulo)

        extensions.data_manager.create_notification(
            message=_("Pagamento de %(username)s foi %(estado)s (R$ %(valor).2f). Verifique se o acesso deve ser revogado.",
                      username=payment.get('username'), estado=rotulo, valor=payment.get('value', 0)),
            category='error', link=url_for('main.users_page')
        )
        if extensions.socketio:
            extensions.socketio.emit('new_notification', namespace='/')
    except Exception as e:
        logger.error(f"Erro ao processar a reversão do pagamento {mask_token(payment_id)}: {e}", exc_info=True)

@payments_api_bp.route('/webhook/gates2b', methods=['POST'])
# Rota antiga mantida para não quebrar integrações já configuradas no painel
# do gateway antes da mudança de marca (BPIX -> Gates2b).
@payments_api_bp.route('/webhook/bpix', methods=['POST'])
@limiter.exempt
def gates2b_webhook():
    data = request.json or {}
    try:
        # 🔀 Aceita o formato NOVO (/charge) e o ANTIGO (/payments), porque durante
        # a transição podem existir cobranças criadas pelos dois endpoints ainda
        # por pagar. Procuramos o identificador em todos os campos conhecidos.
        txid = (
            data.get("chargeId")
            or data.get("charge_id")
            or data.get("transaction_pix_id")
            or data.get("id")   # /payments (formato antigo)
        )

        # Alguns webhooks encapsulam a cobrança num objeto 'charge'/'data'.
        if not txid:
            interno = data.get("charge") or data.get("data") or {}
            if isinstance(interno, dict):
                txid = interno.get("transaction_pix_id") or interno.get("id")

        if txid:
            from ...services.gates2b_manager import assinatura_retorno
            pagamento = extensions.data_manager.get_pix_payment(str(txid))
            corpo = data.get('charge') or data.get('data') or data
            if not pagamento and isinstance(corpo, dict):
                ref = corpo.get('externalReference') or data.get('externalReference')
                assinatura = request.args.get('assinatura', '')
                if (isinstance(ref, str) and ref and assinatura.isascii()
                        and hmac.compare_digest(assinatura_retorno(ref), assinatura)
                        and PixPayment.query.filter_by(provider='GATES2B', operation_id=ref, txid=ref).first()):
                    pagamento = pix.vincular(ref, txid, vencimento=pix.validade(corpo))
            if not pagamento or pagamento['provider'] not in ('GATES2B', 'BPIX'):
                return jsonify(status="received"), 200
            referencia = pagamento.get('external_reference')
            assinatura = request.args.get('assinatura', '')
            if not referencia or not assinatura.isascii() or not hmac.compare_digest(
                    assinatura_retorno(referencia), assinatura):
                return jsonify(status="error"), 403
            corpo = data.get('charge') or data.get('data') or data
            if isinstance(corpo, dict):
                _confirmar_gates(pagamento, {**data, **corpo})
        else:
            # Sem identificador não há nada a fazer — registamos para diagnóstico.
            logger.warning(f"Webhook Gates2b sem identificador reconhecível. Campos recebidos: {list(data.keys())}")
    except Exception as e:
        logger.error("Falha no webhook Gates2b (%s).", type(e).__name__)
        return jsonify(status="error", message="Server Error"), 500
    return jsonify(status="received"), 200

# ==========================================
# ROTAS FINANCEIRAS E RELATÓRIOS
# ==========================================

@payments_api_bp.route('/financial/summary')
@login_required
@admin_required
def get_financial_summary_route():
    try:
        year = request.args.get('year', datetime.now().year, type=int)
        month = request.args.get('month', datetime.now().month, type=int)
        renewal_days = request.args.get('renewal_days', 7, type=int)
    # ⚠️ Estreitado de um `except:` nu: sob gevent ele apanhava o GreenletExit.
    except (ValueError, TypeError):
        year, month, renewal_days = datetime.now().year, datetime.now().month, 7
    def tarefa(tipo):
        return extensions.db.session.query(Task.id).filter(Task.name == tipo, Task.payload == PixPayment.txid).exists()

    revisao = tarefa('pix_revisao')
    divergencia = tarefa('pix_divergencia')
    return jsonify({
        "success": True,
        "summary": extensions.data_manager.get_financial_summary(year, month, renewal_days=renewal_days),
        "pending_review": [
            dict(txid=p.txid, username=p.username, value=p.value, status=p.status, created_at=p.created_at,
                 confirmed_for_review=bool(confirmado), amount_mismatch=bool(divergente))
            for p, confirmado, divergente in extensions.db.session.query(PixPayment, revisao, divergencia).filter(
                PixPayment.deleted_at.is_(None),
                PixPayment.status.in_(('FALHOU', 'PROCESSANDO')) | revisao | divergencia,
            ).order_by(revisao.desc(), divergencia.desc(), PixPayment.created_at).limit(100)
        ],
        "query_date": {"year": year, "month": month}
    })

@payments_api_bp.route('/financial/add-manual', methods=['POST'])
@login_required
@admin_required
def add_manual_payment_route():
    data = request.json
    media_user_id, value, desc, payment_date = data.get('media_user_id'), data.get('value'), data.get('description'), data.get('payment_date')
    
    if not all([media_user_id, value, desc, payment_date]):
        return jsonify({"success": False, "message": _("Todos os campos são obrigatórios.")}), 400
        
    try:
        user = extensions.media_server.get_user_by_id(media_user_id)
        if not user: return jsonify({"success": False, "message": "Usuário não encontrado."}), 404
        
        current_time_str = datetime.now(timezone.utc).strftime('%H:%M:%S')
        try:
            payment_datetime_str = datetime.fromisoformat(f"{payment_date}T{current_time_str}+00:00").isoformat()
        # ⚠️ Estreitado de um `except:` nu, como acima. É o que a `fromisoformat`
        # levanta com uma data que o administrador escreveu mal.
        except (ValueError, TypeError):
            payment_datetime_str = datetime.now(timezone.utc).isoformat()

        payment = extensions.data_manager.add_manual_payment(media_user_id, user['username'], value, desc, payment_datetime_str)
        pendencias.registrar('pix_indicacoes', payment['txid'])
        extensions.db.session.commit()
        recuperar_efeito('pix_indicacoes', payment['txid'])
        logger.info("Pagamento manual adicionado pelo administrador.")
        audit.registar('pagamento.adicionar_manual', alvo_tipo='pagamento',
                       alvo_id=payment.get('txid') if isinstance(payment, dict) else None,
                       detalhes={'media_user_id': media_user_id, 'username': user['username'],
                                 'valor': value, 'descricao': desc, 'data': payment_date})
        return jsonify({"success": True, "message": _("Pagamento registrado."), "payment": payment})
    except Exception as e:
        extensions.db.session.rollback()
        logger.error(f"Erro ao adicionar pagamento manual: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível registrar o pagamento manual.")}), 500

@payments_api_bp.route('/financial/delete/<string:txid>', methods=['POST'])
@login_required
@admin_required
def delete_payment_route(txid):
    try:
        # Registado ANTES: é a última oportunidade de guardar o que a linha
        # dizia. Apagar um pagamento é a ação com mais impacto no relatório
        # financeiro, e era a que menos rasto deixava.
        anterior = extensions.data_manager.get_pix_payment(txid)
        if extensions.data_manager.delete_pix_payment(txid):
            logger.info(f"Transação {mask_token(txid)} apagada manualmente pelo Admin.")
            audit.registar('pagamento.apagar', alvo_tipo='pagamento', alvo_id=txid,
                           detalhes={'pagamento': anterior})
            return jsonify({"success": True, "message": _(
                "Transação removida do relatório. Ela continua guardada e pode "
                "ser restaurada.")})
        return jsonify({"success": False, "message": _("Transação não encontrada.")}), 404
    except Exception as e:
        logger.error(f"Erro ao apagar a transação {mask_token(txid)}: {e}")
        return jsonify({"success": False, "message": _("Falha ao excluir.")}), 500

@payments_api_bp.route('/financial/restore/<string:txid>', methods=['POST'])
@login_required
@admin_required
def restore_payment_route(txid):
    """Devolve às contas uma transação apagada por engano.

    🛡️ É a outra metade da remoção suave. Sem uma forma de voltar atrás, a
    coluna `deleted_at` era só um DELETE mais lento — e o clique enganado na
    página financeira continuava a não ter solução tirando restaurar o backup
    da noite anterior, que traz tudo o resto junto.
    """
    try:
        if extensions.data_manager.restaurar_pix_payment(txid):
            logger.info(f"Transação {mask_token(txid)} restaurada pelo Admin.")
            audit.registar('pagamento.restaurar', alvo_tipo='pagamento', alvo_id=txid)
            return jsonify({"success": True, "message": _("Transação restaurada.")})
        return jsonify({
            "success": False,
            "message": _("Transação não encontrada ou já estava ativa."),
        }), 404
    except Exception as e:
        logger.error(f"Erro ao restaurar a transação {mask_token(txid)}: {e}")
        return jsonify({"success": False, "message": _("Falha ao restaurar.")}), 500


@payments_api_bp.route('/financial/export-csv')
@login_required
@admin_required
def export_financial_csv():
    start_str, end_str = request.args.get('start_date'), request.args.get('end_date')
    if not start_str or not end_str:
        return jsonify({"success": False, "message": _("Datas são obrigatórias.")}), 400

    # As datas eram coladas diretamente no filtro e no nome do ficheiro. Como o
    # filtro compara TEXTO, uma data malformada não dava erro: devolvia em
    # silêncio um relatório vazio ou errado.
    try:
        dia_inicio = datetime.strptime(start_str, '%Y-%m-%d').date()
        dia_fim = datetime.strptime(end_str, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return jsonify({"success": False, "message": _("Datas inválidas. Use o formato AAAA-MM-DD.")}), 400

    if dia_fim < dia_inicio:
        return jsonify({"success": False, "message": _("A data de fim não pode ser anterior à data de início.")}), 400

    if (dia_fim - dia_inicio).days > CSV_MAX_INTERVALO_DIAS:
        return jsonify({
            "success": False,
            "message": _("O período não pode exceder %(dias)d dias. Exporte por partes.", dias=CSV_MAX_INTERVALO_DIAS)
        }), 400

    try:
        # 🕓 O mesmo fuso horário usado pelo dashboard. Antes, o CSV assumia UTC:
        # num fuso como o do Brasil, o total do relatório de um mês não batia
        # certo com o cartão "Receita do Mês" do próprio painel.
        local_tz = get_app_timezone()
        inicio_utc = local_tz.localize(
            datetime.combine(dia_inicio, datetime.min.time())
        ).astimezone(timezone.utc).isoformat()
        fim_utc = local_tz.localize(
            datetime.combine(dia_fim, datetime.max.time())
        ).astimezone(timezone.utc).isoformat()

        # 'stream_with_context' é essencial: sem ele o gerador só é consumido
        # DEPOIS de o Flask desmontar o contexto do pedido, o que deixava as
        # traduções inertes e tornava impossível ler seja o que for da base de
        # dados enquanto o ficheiro é escrito.
        @stream_with_context
        def generate():
            si = StringIO()
            si.write('\ufeff')
            cw = csv.writer(si, delimiter=';')

            def despejar():
                valor = si.getvalue()
                si.seek(0)
                si.truncate(0)
                return valor

            cw.writerow([
                'Data', 'Utilizador', 'Descricao', 'Valor (R$)',
                'Credito Indicacoes (R$)', 'Tipo', 'Provedor', 'Cupao', 'TXID'
            ])
            yield despejar()

            total_value = 0.0
            total_credito = 0.0
            total_transacoes = 0

            # ⚠️ A resposta já começou a ser enviada, por isso um erro aqui não
            # pode virar um 500: sem esta marca, o ficheiro terminava a meio e
            # parecia completo a quem o abrisse na contabilidade.
            try:
                # Iterador por lotes: o relatório começa a ser enviado sem ter de
                # carregar o período inteiro para memória.
                for p in extensions.data_manager.iter_payments_for_export(inicio_utc, fim_utc):
                    valor = float(p.get('value') or 0)
                    credito = float(p.get('referral_credit_used') or 0)
                    total_value += valor
                    total_credito += credito
                    total_transacoes += 1

                    cw.writerow([
                        _data_local_csv(p.get('created_at'), local_tz),
                        _csv_seguro(p.get('username')),
                        _csv_seguro(p.get('description') or f"{p.get('screens', 'N/A')} Telas"),
                        _dinheiro_csv(valor),
                        _dinheiro_csv(credito),
                        _('Upgrade pro-rata') if p.get('is_proration') else _('Renovação'),
                        _csv_seguro(p.get('provider')),
                        _csv_seguro(p.get('coupon_code') or ''),
                        _csv_seguro(p.get('txid')),
                    ])
                    yield despejar()
            except Exception as e:
                logger.error(f"Erro a meio da geração do CSV: {e}", exc_info=True)
                cw.writerow([])
                cw.writerow(['', '', _('RELATÓRIO INCOMPLETO: ocorreu um erro. Repita a exportação.')])
                yield despejar()
                return

            cw.writerow([])
            cw.writerow(['', '', _('RESUMO DO PERÍODO')])
            cw.writerow(['', '', _('Total Arrecadado'), _dinheiro_csv(total_value)])
            cw.writerow(['', '', _('Crédito de Indicações Usado'), _dinheiro_csv(total_credito)])
            cw.writerow(['', '', _('Total de Transações'), total_transacoes])
            yield despejar()

        # O nome do ficheiro usa as datas já validadas, e nunca o texto cru que
        # veio no pedido.
        nome_ficheiro = f"relatorio_{dia_inicio.isoformat()}_a_{dia_fim.isoformat()}.csv"
        return Response(
            generate(),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename={nome_ficheiro}",
                "Content-Type": "text/csv; charset=utf-8",
            }
        )
    except Exception as e:
        logger.error(f"Erro ao gerar CSV: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Erro ao gerar."}), 500