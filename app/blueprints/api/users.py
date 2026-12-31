# app/blueprints/api/users.py

import hmac
import logging
import secrets
from functools import wraps
from hashlib import sha256
from time import monotonic
from filelock import Timeout
import json
from datetime import date, datetime, timezone, timedelta 

from flask import Blueprint, jsonify, request, url_for, current_app, session
from flask_login import current_user
from flask_babel import gettext as _, format_date
from tzlocal import get_localzone
from pydantic import ValidationError, BaseModel, Field
from sqlalchemy.exc import IntegrityError
from apscheduler.jobstores.base import JobLookupError

from ... import extensions
from ...models import TelegramVinculo
from ...services.telegram_vinculo import situacao
from ...services.resumo_da_conta import estado_do_vencimento, vencimento_local
from ...config import load_or_create_config
from ..auth import admin_required, login_required
from .decorators import user_lookup_by_id, validate_json
from .schemas import RenewSubscriptionSchema, UpdateProfileSchema, UpdateAccountProfileSchema
from ...models import UserProfile
from ...extensions import limiter
from ...services.password_reset import servidor_repoe_palavras_passe
from ...services import audit, telegram_vinculo
from ...locks import trava_por_chave
from ...services.media_server.administracao import (AssinaturaAlterada, ConfirmacaoNecessaria, agendar_vencimento,
                                                     administrador, atualizar_limite, executar_lote,
                                                     persistir_bibliotecas, selecionar, tempo_de_lote, versao_perfil)
from ...services.media_server.listagem import FalhaListagem, consultar, consultar_pagina, identidade_servidor, validar_lista
from ...services.media_server.reativacao import confirmar_retorno, reimportar_no_seerr
from ...utils.identity import normalize_user_id, same_user
from ...services.data_manager import get_app_timezone
from ...utils.periodo_de_teste import estado_do_teste, fim_do_teste, teste_a_decorrer
from ..auth import MAX_PALAVRA_PASSE, MIN_PALAVRA_PASSE

logger = logging.getLogger(__name__)
users_api_bp = Blueprint('users_api', __name__)

class ExtendTrialSchema(BaseModel):
    extend_minutes: int = Field(..., gt=0, description="Duração da extensão em minutos (deve ser maior que zero).")

# ==========================================
# ROTAS PÚBLICAS
# ==========================================

@users_api_bp.route('/public-profile-by-token/<string:token>')
@limiter.limit("30 per minute", override_defaults=False)
def get_public_user_profile_by_token(token):
    """O nome, o avatar e o vencimento de quem é dono deste link de pagamento.

    🔒 Rota PÚBLICA, e era a única do fluxo de pagamento sem limite nenhum —
    as irmãs `/api/payments/options` e `/api/invites/details` já o tinham. Ela
    responde 200 para um token válido e 404 para um inválido, ou seja, é um
    oráculo que diz se um token existe, e devolve dados pessoais quando
    acerta. 30/min chega para qualquer utilização legítima: a página de
    pagamento chama-a uma vez ao abrir.
    """
    profile = extensions.data_manager.perfil_por_payment_token(token)
    if not profile:
        return jsonify({"success": False, "message": _("Link de pagamento inválido ou usuário não encontrado.")}), 404

    user_thumb = None
    username = profile.username

    essencial = request.args.get('part') == 'essential'
    if not essencial and profile.status == 'active':
        try:
            user = extensions.media_server.get_user_by_id(profile.media_user_id)
            user_thumb = (user or {}).get('thumb')
        except Exception as error:
            logger.warning("Avatar indisponível no pagamento público (%s).", type(error).__name__)
            if request.args.get('part') == 'avatar':
                return jsonify(success=False, message=_("Avatar temporariamente indisponível.")), 503

    expiration_date_formatted = None
    expiration_date_iso = None
    if profile.expiration_date:
        try:
            exp_date = datetime.fromisoformat(profile.expiration_date)
            if exp_date.tzinfo is None:
                exp_date = exp_date.replace(tzinfo=timezone.utc)
            expiration_date_iso = exp_date.isoformat()
            expiration_date_formatted = exp_date.astimezone(get_app_timezone()).strftime('%d/%m/%Y')
        except (ValueError, TypeError):
            logger.warning("Vencimento inválido no perfil de pagamento.")

    from ...services.xp.screens import effective_limit
    teste = fim_do_teste(profile) if estado_do_teste(profile) == 'a_decorrer' else None
    public_data = {
        "trial_until": teste.astimezone(get_app_timezone()).strftime('%d/%m/%Y às %H:%M') if teste else None,
        "deferred_avatar": essencial and profile.status == 'active',
        "screens": profile.screen_limit or 0,
        "effective_screens": effective_limit(profile.media_user_id, profile.screen_limit),
        "expiration_info": _get_expiration_details({'expiration_date': profile.expiration_date}, load_or_create_config()),
        "username": username,
        "thumb": user_thumb,
        "expiration_date_formatted": expiration_date_formatted,
        "expiration_date_iso": expiration_date_iso
    }
    return jsonify({"success": True, "profile": public_data})

@users_api_bp.route('/public/finalize-reactivation', methods=['POST'])
def finalize_reactivation_route():
    """Rota pública chamada pela página de pagamento para aceitar convite via Token."""
    data = request.json
    plex_token = data.get('plex_token')
    payment_token = data.get('payment_token')
    if 'payment_token' not in data and data.get('account') is True and current_user.is_authenticated:
        atual = extensions.data_manager.get_user_profile(normalize_user_id(current_user.id))
        if atual and atual.get('pending_invite_link'):
            payment_token = extensions.data_manager.garantir_payment_token(current_user.id)

    if not plex_token or not payment_token:
        return jsonify({"success": False, "message": _("Dados incompletos.")}), 400

    perfil = extensions.data_manager.perfil_por_payment_token(payment_token)
    if not perfil:
        return jsonify(success=False, message=_("Perfil local não encontrado.")), 404
    with trava_por_chave('acesso', perfil.media_user_id):
        extensions.db.session.expire_all()
        perfil = extensions.data_manager.perfil_por_payment_token(payment_token)
        if not perfil:
            return jsonify(success=False, message=_("Perfil local não encontrado.")), 404
        bloqueio = extensions.data_manager.get_blocked_user(perfil.media_user_id)
        if bloqueio and bloqueio.get('block_reason') not in ('expired', 'trial_expired'):
            return jsonify(success=False, message=_("Acesso bloqueado. Fale com o administrador.")), 403
        if perfil.status == 'active' and not perfil.pending_invite_link:
            return jsonify(success=True, redirect_url=url_for('main.account_page'))
        return _aceitar_convite(plex_token, payment_token, perfil.media_user_id)


def _aceitar_convite(plex_token, payment_token, uid):
    result = extensions.media_server.invites.accept_invite_via_token(plex_token, expected_id=uid)
    if not result.get('success'):
        return jsonify(success=False, message=_("Não foi possível confirmar o convite. Verifique a conta Plex e tente novamente.")), 400

    plex_user_obj = result.get('user')
    
    try:
        profile = extensions.data_manager.perfil_por_payment_token(payment_token)
        if not profile:
             return jsonify({"success": False, "message": _("Perfil local não encontrado.")}), 404

        # Segurança: Verifica se o ID do Plex que aceitou o convite é o mesmo do perfil local
        if not same_user(profile.media_user_id, plex_user_obj.id):
             logger.warning(f"Tentativa de reativação com conta incorreta. Token: {profile.media_user_id}, Login: {plex_user_obj.id}")
             return jsonify({
                "success": False, 
                "message": _("A conta Plex utilizada ('%(plex_user)s') não corresponde à conta original deste perfil. Saia do Plex e entre com a conta original (%(local_user)s).", plex_user=plex_user_obj.username, local_user=profile.username)
             }), 409

        # Verifica mudança de username/email (Evita colisões na DB)
        if profile.username != plex_user_obj.username or profile.email != plex_user_obj.email:
            existing_collision = UserProfile.query.filter_by(username=plex_user_obj.username).first()
            if existing_collision and existing_collision.media_user_id != profile.media_user_id:
                 return jsonify({
                    "success": False, 
                    "message": _("Alterou o seu nome no Plex para '%(new_name)s', mas este já existe no sistema. Contacte o suporte.", new_name=plex_user_obj.username)
                 }), 409
            
            profile.username = plex_user_obj.username
            profile.email = plex_user_obj.email

        perfil_atual = extensions.data_manager.set_user_profile(profile.media_user_id, {
            'status': 'active', 'pending_invite_link': None,
        }, reimportar=True)
        extensions.media_server.invalidate_user_cache()
        reimportar_no_seerr(extensions.media_server, perfil_atual)

        logger.info("Reativação concluída.")
        from .payments import _acesso
        return jsonify(success=True, message=_("Convite confirmado."), redirect_url=url_for('main.account_page'),
                       **_acesso(perfil_atual))

    except IntegrityError:
        extensions.db.session.rollback()
        return jsonify({"success": False, "message": _("Erro de integridade ao sincronizar nome de usuário.")}), 409
    except Exception as e:
        extensions.db.session.rollback()
        logger.error(f"Erro ao finalizar reativação local: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Erro ao atualizar sistema local.")}), 500

# ==========================================
# ROTAS DO UTILIZADOR (MINHA CONTA)
# ==========================================

@users_api_bp.route('/account/details')
@login_required
def get_account_details():
    config = load_or_create_config()
    media_user_id = normalize_user_id(current_user.id)

    # 🐛 O ADMINISTRADOR NÃO TEM PERFIL LOCAL. O login dele devolve logo na
    # primeira ramificação de `_autorizar_e_iniciar_sessao`, antes da parte que
    # cria e sincroniza perfis — isso é para quem é utilizador do servidor, e o
    # administrador não é (no Plex nem aparece na lista de amigos). Toda esta
    # rota assumia um dicionário e rebentava com AttributeError assim que o
    # administrador abria a "Minha Conta".
    profile = extensions.data_manager.get_user_profile(media_user_id) or {}

    parte = request.args.get('part')
    if parte == 'benefits':
        from ...models import Coupon, RewardRedemption, agora_utc
        from ...services.xp.screens import active_screens
        from ...models import PixPayment
        agora = agora_utc()
        reservados = extensions.db.select(PixPayment.coupon_code).where(
            PixPayment.coupon_code.isnot(None), PixPayment.media_user_id == media_user_id,
            PixPayment.status.in_(('ATIVA', 'PROCESSANDO')), PixPayment.deleted_at.is_(None))
        cupons = Coupon.query.filter(
            Coupon.owner_id == media_user_id, Coupon.deleted_at.is_(None), Coupon.is_active.is_(True),
            Coupon.use_count == 0, Coupon.code.not_in(reservados),
            (Coupon.expires_at.is_(None) | (Coupon.expires_at > agora))).count()
        telas = RewardRedemption.query.filter(RewardRedemption.user_id == media_user_id,
                                              *active_screens(agora)).order_by(RewardRedemption.expires_at)
        return jsonify(success=True, coupons=cupons, screens=[
            row.expires_at.replace(tzinfo=timezone.utc).astimezone(get_app_timezone()).strftime('%d/%m/%Y às %H:%M')
            for row in telas])
    if parte in ('libraries', 'stats', 'avatar'):
        try:
            if parte == 'avatar':
                return jsonify(success=True, thumb=_avatar_atualizado(media_user_id, estrito=True))
            if parte == 'stats':
                stats = extensions.stats_manager.get_user_watch_details(media_user_id=media_user_id) or {}
                if stats.get('success', 'details' in stats):
                    return jsonify(success=True, watch_stats=stats.get('details', {}))
            else:
                dados = extensions.media_server.get_user_libraries(media_user_id) or {}
                if dados.get('success', 'libraries' in dados):
                    return jsonify(success=True, libraries=dados.get('libraries', []))
        except Exception as erro:
            logger.warning("Seção %s indisponível (%s).", parte, type(erro).__name__)
        return jsonify(success=False, message=_("Seção temporariamente indisponível.")), 503
    is_blocked_info = extensions.data_manager.get_blocked_user(media_user_id)

    expiration_info = _get_expiration_details(profile, config)
    
    join_date = _("Não disponível")
    if join_date_str := extensions.data_manager.get_user_claim_date(media_user_id):
        try: 
            local_tz = get_localzone()
            join_date = format_date(datetime.fromisoformat(join_date_str).astimezone(local_tz), 'd \'de\' MMMM \'de\' yyyy')
        except (ValueError, TypeError): 
            pass

    # Falhas nos serviços opcionais não devem impedir o acesso ao perfil e à renovação.
    # Sem parâmetro, mantém a resposta completa para clientes anteriores.
    libraries_data, watch_data, thumb = {}, {}, current_user.thumb
    if parte != 'essential':
        try:
            libraries_data = extensions.media_server.get_user_libraries(media_user_id) or {}
        except Exception as erro:
            logger.warning("Bibliotecas indisponíveis na página da conta: %s", erro)
            libraries_data = {}
        try:
            watch_data = extensions.stats_manager.get_user_watch_details(media_user_id=media_user_id) or {}
        except Exception as erro:
            logger.warning("Estatísticas indisponíveis na página da conta: %s", erro)
            watch_data = {}

        # 🐛 O avatar da sessão é uma FOTOGRAFIA do momento do login: quem colocasse
        # uma imagem de perfil no servidor depois de entrar continuava a ver o "?"
        # até voltar a autenticar-se. Esta rota já fala com o servidor, por isso
        # aproveita-se para trazer o avatar atual — e para o gravar na sessão, que é
        # de onde o cabeçalho (base.html) o lê em todas as outras páginas.
        thumb = _avatar_atualizado(media_user_id)

    trial_end = fim_do_teste(profile)

    # A "Minha Conta" do administrador não tem assinatura, nem vencimento, nem
    # limite de telas — ele é o dono do servidor. Em vez de mostrar campos
    # vazios ou um "Não disponível", a interface identifica-o e esconde o que
    # não se lhe aplica.
    e_administrador = current_user.is_admin()
    from ...services.xp.screens import effective_limit
    from ...services.xp.store import reactivation_pending
    screens = profile.get('screen_limit') or 0
    effective = effective_limit(media_user_id, screens)
    from ...services.pix import pendente
    pagamento = pendente(media_user_id) if not e_administrador and profile else None

    return jsonify({
        "success": True, 
        "username": current_user.username, 
        "email": current_user.email, 
        "thumb": thumb,
        "is_admin": e_administrador,
        "join_date": join_date, 
        "screen_limit": _("%(num)d Tela(s)", num=effective) if effective > 0 else _("Ilimitado"),
        "screens": screens,
        "effective_screens": effective,
        "deferred": parte == 'essential',
        "pending_payment": bool(pagamento),
        "invite_pending": bool(profile.get('pending_invite_link')),
        "trial_ended": estado_do_teste(profile) == 'terminado',
        "trial_formatted": trial_end.astimezone(get_app_timezone()).strftime('%d/%m/%Y às %H:%M') if trial_end else None,
        "reactivation_pending": reactivation_pending(media_user_id, profile.get('expiration_job_id')),
        "inactive": profile.get('status') == 'inactive',
        "libraries_available": libraries_data.get('success', 'libraries' in libraries_data),
        "libraries": libraries_data.get('libraries', []),
        "watch_stats": watch_data.get('details', {}),
        "expiration_info": expiration_info, 
        "is_blocked": is_blocked_info is not None, 
        "block_reason": is_blocked_info.get('block_reason') if is_blocked_info else None,
        "trial_end_date": trial_end.isoformat() if trial_end else None,
        "is_on_trial": not e_administrador and estado_do_teste(profile) == "a_decorrer",
        "hide_from_leaderboard": profile.get('hide_from_leaderboard', False),
        "notification_settings": {
            "telegram_enabled": config.get("TELEGRAM_ENABLED", False),
            "discord_enabled": config.get("DISCORD_ENABLED", False),
            "webhook_enabled": config.get("WEBHOOK_ENABLED", False),
            "whatsapp_enabled": config.get("WHATSAPP_ENABLED", False)
        },
        "profile_details": { 
            "name": profile.get("name"), 
            "telegram_user": profile.get("telegram_user") if e_administrador else None,
            "discord_user_id": profile.get("discord_user_id"), 
            "phone_number": profile.get("phone_number"), 
            "overseerr_access": profile.get("overseerr_access", False) 
        }
    })

@users_api_bp.route('/account/profile', methods=['POST'])
@login_required
@validate_json(UpdateAccountProfileSchema)
def update_account_profile(validated_data):
    # Compatibilidade com Pydantic v1 e v2
    data = validated_data.dict(exclude_unset=True) if hasattr(validated_data, 'dict') else validated_data.model_dump(exclude_unset=True)
    media_user_id = normalize_user_id(current_user.id)
    # Sem perfil (o caso do administrador), grava-se um novo em vez de rebentar:
    # o `username` faz falta para o perfil ser reconhecível na base de dados.
    if not extensions.data_manager.get_user_profile(media_user_id):
        data.update(username=current_user.username, email=current_user.email)
    extensions.data_manager.set_user_profile(media_user_id, data)
    return jsonify({"success": True, "message": _("Perfil atualizado com sucesso.")})

@users_api_bp.route('/account/privacy', methods=['POST'])
@login_required
def update_privacy_settings():
    body = request.get_json(silent=True)
    hide_setting = body.get('hide') if isinstance(body, dict) else None
    if not isinstance(hide_setting, bool):
        return jsonify({"success": False, "message": _("Valor inválido.")}), 400

    media_user_id = normalize_user_id(current_user.id)
    profile = extensions.data_manager.get_user_profile(media_user_id)
    mudou = bool((profile or {}).get('hide_from_leaderboard')) != hide_setting
    # Não regravar uma cópia antiga do perfil se os contatos mudaram em outra aba.
    changes = {'hide_from_leaderboard': hide_setting}
    if not profile:
        changes.update(username=current_user.username, email=current_user.email)
    extensions.data_manager.set_user_profile(media_user_id, changes)
    if mudou:
        extensions.stats_manager.invalidate_recommendations_cache()
    return jsonify({"success": True, "message": _("Configuração de privacidade atualizada com sucesso.")})

@users_api_bp.route('/account/password', methods=['POST'])
@login_required
@limiter.limit("10 per minute", override_defaults=False)
def alterar_palavra_passe():
    """Muda a palavra-passe de quem está autenticado.

    ⚠️ **Não há duas palavras-passe.** A que aqui se grava é a do próprio
    servidor de média: é com ela que a pessoa entra na aplicação do servidor E
    neste painel, porque o painel autentica contra ele (ver `authenticate`).
    O painel não guarda palavra-passe nenhuma, em sítio nenhum.

    🛡️ **Pede-se a ATUAL, e confirma-se contra o servidor.** Uma sessão do
    painel esquecida aberta num computador partilhado não pode bastar para
    tomar a conta — e quem pede a mudança tem de provar que é quem diz ser. É a
    mesma verificação do login, o que também fecha a sessão que ela abre no
    servidor.
    """
    if not servidor_repoe_palavras_passe(extensions.media_server):
        return jsonify({
            "success": False,
            "message": _("Este servidor usa autenticação externa: a senha é gerenciada lá."),
        }), 400

    dados = request.get_json(silent=True) or {}
    atual = dados.get('current_password') or ''
    nova = dados.get('new_password') or ''

    if not atual or not nova:
        return jsonify({"success": False, "message": _("Preencha todos os campos.")}), 400

    if len(nova) < MIN_PALAVRA_PASSE:
        return jsonify({
            "success": False,
            "message": _("A nova senha precisa ter pelo menos %(minimo)d caracteres.",
                         minimo=MIN_PALAVRA_PASSE),
        }), 400

    # O mesmo limite do login: o pedido para aqui, antes de ir à rede.
    if len(atual) > MAX_PALAVRA_PASSE or len(nova) > MAX_PALAVRA_PASSE:
        return jsonify({"success": False, "message": _("A senha é longa demais.")}), 400

    if extensions.media_server.authenticate(current_user.username, atual) is None:
        logger.warning(f"'{current_user.username}' falhou a confirmação da palavra-passe atual.")
        return jsonify({"success": False, "message": _("A senha atual não está correta.")}), 403

    resultado = extensions.media_server.definir_palavra_passe(normalize_user_id(current_user.id), nova)
    if not resultado.get('success'):
        return jsonify({
            "success": False,
            "message": resultado.get('message') or _("Não foi possível alterar a senha."),
        }), 400

    # ⚠️ A sessão do painel NÃO cai com isto: ela é um cookie assinado pelo
    # painel e não guarda a palavra-passe. Quem está a ler esta resposta
    # continua a entrar — é na aplicação do servidor que terá de usar a nova.
    logger.info(f"'{current_user.username}' alterou a sua palavra-passe.")
    return jsonify({"success": True, "message": _("Senha alterada. Use a nova da próxima vez que entrar.")})


@users_api_bp.route('/account/requests')
@login_required
def get_account_requests():
    filter_status = request.args.get('filter', 'all', type=str)
    # ⚠️ Estes valores TÊM de corresponder aos aceites pelo Seerr. Enviar um valor
    # fora da lista faz a API responder HTTP 500 com
    # "filter must be equal to one of the allowed values".
    # 'declined' NÃO é aceite pelo Seerr — o equivalente é 'unavailable'.
    FILTROS_VALIDOS = [
        'all', 'approved', 'available', 'pending', 'processing',
        'unavailable', 'failed', 'deleted', 'completed'
    ]
    if filter_status not in FILTROS_VALIDOS: 
        filter_status = 'all'
    if not extensions.overseerr_manager.enabled: 
        return jsonify({"success": True, "requests": [], "overseerr_disabled": True})
    # Paginação: permite ao frontend oferecer "ver mais" em vez de ficar preso aos
    # primeiros 20 pedidos.
    limit = min(request.args.get('limit', 20, type=int), 50)
    skip = max(0, request.args.get('skip', 0, type=int))
    # ⚠️ O nome vai junto porque o EMAIL não é obrigatório em toda a parte: num
    # painel Jellyfin o convite pede-o como opcional, e quem não o preencheu via
    # esta aba vazia para sempre — sem erro nenhum, como se nunca tivesse pedido
    # nada. A pesquisa do Seerr cobre `jellyfinUsername`, por isso o nome chega.
    return jsonify(extensions.overseerr_manager.get_user_requests(
        current_user.email, limit=limit, filter=filter_status, skip=skip,
        username=current_user.username,
    ))

@users_api_bp.route('/account/devices')
@login_required
def get_account_devices():
    # Quem responde é o backend do servidor de média: no Plex os aparelhos são
    # deduzidos do histórico do Tautulli, no Jellyfin vêm da lista de aparelhos
    # REGISTADOS na conta. A rota não precisa de saber qual é qual.
    return jsonify(extensions.media_server.get_user_devices(normalize_user_id(current_user.id)))

# ==========================================
# ROTAS ADMIN (GERENCIAMENTO)
# ==========================================

@users_api_bp.errorhandler(FalhaListagem)
def _erro_listagem(erro):
    return jsonify(success=False, reason=erro.motivo,
                   message=_("Não foi possível confirmar a lista de usuários. Tente novamente.")), erro.http


_CAMPOS_AUSENCIA = ('expiration_date', 'last_reactivation_time', 'pending_invite_link',
                    'screen_limit', 'libraries', 'allow_downloads', 'media_server_type')


@users_api_bp.route('/status')
@login_required
@admin_required
def get_status():
    """Rota principal do Dashboard Administrativo. Sincroniza dados e retorna a lista de utilizadores."""
    if not extensions.media_server or not extensions.media_server.is_connected():
        raise FalhaListagem('comunicacao')

    force_refresh = request.args.get('force', 'false').lower() == 'true'
    # Não desativar uma conta que voltou enquanto o servidor enviava a lista.
    versoes = {
        linha[0]: tuple(linha[1:])
        for linha in extensions.db.session.query(
            UserProfile.media_user_id, *(getattr(UserProfile, c) for c in _CAMPOS_AUSENCIA)
        ).filter(UserProfile.status == 'active')
    }
    config = load_or_create_config()
    with consultar_pagina(extensions.media_server, config, force_refresh) as (usuarios, nova, instante):
        extensions.db.session.expire_all()
        all_users_to_return = _sync_plex_and_local_profiles(
            usuarios, config.get('ADMIN_USER'), versoes, reconciliar=nova)

    informar = getattr(extensions.media_server, 'informar_limites', None)
    if informar:
        informar(all_users_to_return)

    if config.get('TELEGRAM_ENABLED'):
        estados = {p.media_user_id: situacao(p, v) for p, v in
                   extensions.db.session.query(UserProfile, TelegramVinculo).outerjoin(TelegramVinculo)}
        for usuario in all_users_to_return:
            usuario['telegram_estado'] = estados.get(str(usuario['id']), 'disponivel')

    return jsonify({
        'directory_synced_at': instante,
        'users': sorted(all_users_to_return, key=lambda u: (u.get('username') or '').lower()),
        'libraries': extensions.media_server.get_libraries(),
        # Que canais de contacto podem ser pré-atribuídos a um convite. A
        # interface esconde o campo do canal que não está ligado: pedir um
        # Discord ID num painel sem Discord configurado é pedir um dado que
        # nunca vai ser usado.
        'telegram_enabled': config.get("TELEGRAM_ENABLED", False),
        'discord_enabled': config.get("DISCORD_ENABLED", False),
    })


@users_api_bp.route('/payment-link/<media_user_id>', methods=['POST'])
@login_required
@admin_required
def payment_link(media_user_id):
    """Confere a validade ao copiar, inclusive para perfis inativos."""
    token = extensions.data_manager.garantir_payment_token(media_user_id)
    if not token:
        return jsonify(success=False, message=_("Usuário não encontrado.")), 404
    response = jsonify(success=True, token=token)
    response.headers['Cache-Control'] = 'no-store'
    return response


@users_api_bp.route('/list')
@login_required
@admin_required
def get_user_list():
    """Retorna lista simplificada para Dropdowns (apenas utilizadores com contactos)."""
    try:
        plex_users = consultar(extensions.media_server)
        user_profiles = extensions.data_manager.get_all_user_profiles()
        # 🐛 As chaves vêm da base de dados como TEXTO e o `user['id']` vem do
        # servidor de média como INTEIRO: sem normalizar, este `.get()` devolvia
        # sempre {} e a lista de contactos aparecia vazia, sem erro nenhum.
        profiles_map = {normalize_user_id(p['media_user_id']): p for p in user_profiles}

        filtered_users = []
        for user in plex_users:
            profile = profiles_map.get(normalize_user_id(user['id']), {})
            if profile.get('telegram_user') or profile.get('discord_user_id') or profile.get('phone_number'):
                filtered_users.append({
                    'id': user['id'],
                    'username': user.get('username', user.get('title', 'N/A')),
                    'email': (user.get('email') or '').strip() or profile.get('email') or ''
                })

        return jsonify({"success": True, "users": sorted(filtered_users, key=lambda x: str(x['username']).lower())})
    except FalhaListagem:
        raise
    except Exception:
        logger.error("Erro ao listar usuários para seleção.")
        return jsonify({"success": False, "message": _("Erro interno ao obter lista.")}), 500

@users_api_bp.route('/profile/<media_user_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def user_profile_route(media_user_id):
    """Consulta ou edita diretamente as informações de um utilizador específico (Admin)."""
    user_info = extensions.media_server.get_user_by_id(media_user_id)
    if not user_info:
        return jsonify({"success": False, "message": _("Usuário não encontrado no Plex.")}), 404

    username = user_info['username']

    if request.method == 'GET':
        profile = extensions.data_manager.get_user_profile(media_user_id)
        config = load_or_create_config()
        
        is_on_trial = teste_a_decorrer(profile)
        politica = _politica_telas() if request.args.get('limit_policy') == 'true' else None
        vinculo = extensions.db.session.get(TelegramVinculo, media_user_id)
        confirmado = vinculo.confirmado_em if vinculo else None
        return jsonify({
            "telegram_revisao": telegram_vinculo.revisao(media_user_id, (profile or {}).get("telegram_user"), vinculo),
            "telegram_versao": telegram_vinculo.referencia(vinculo),
            "telegram_confirmado_em": confirmado.isoformat() + 'Z' if confirmado else None,
            "success": True, "profile": profile, "is_on_trial": is_on_trial,
            "renewal_version": _versao_edicao(media_user_id, profile, finalidade='renovar') if profile else None,
            "expiration_version": _versao_edicao(media_user_id, profile, finalidade='vencimento') if profile else None,
            "stream_policy": politica,
            "removal_version": _versao_edicao(media_user_id, profile, politica=politica) if profile else None,
            "limit_version": _versao_edicao(media_user_id, profile) if profile else None,
            "notification_settings": {
                "telegram_enabled": config.get("TELEGRAM_ENABLED", False), 
                "discord_enabled": config.get("DISCORD_ENABLED", False), 
                "webhook_enabled": config.get("WEBHOOK_ENABLED", False),
                "whatsapp_enabled": config.get("WHATSAPP_ENABLED", False)
            },
            "universal_expiration_settings": {
                "enabled": config.get("UNIVERSAL_EXPIRATION_ENABLED", False), 
                "time": config.get("UNIVERSAL_EXPIRATION_TIME", "23:59")
            }
        })

    config = load_or_create_config()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify(success=False, message=_("Dados inválidos.")), 400
    payload = dict(payload)
    for campo, habilitado in {
        'telegram_user': config.get('TELEGRAM_ENABLED'),
        'discord_user_id': config.get('DISCORD_ENABLED'),
        'phone_number': config.get('WHATSAPP_ENABLED') or config.get('WEBHOOK_ENABLED'),
    }.items():
        if not habilitado:
            payload.pop(campo, None)
    try:
        validated_data = UpdateProfileSchema(**payload)
    except ValidationError as e:
        return jsonify({"success": False, "message": _("Dados inválidos."), "errors": {err['loc'][0]: err['msg'] for err in e.errors()}}), 400

    data = validated_data.model_dump(exclude_unset=True) if hasattr(validated_data, 'model_dump') else validated_data.dict(exclude_unset=True)
    local_datetime_str = data.pop('expiration_datetime_local', None)
    with trava_por_chave('acesso', media_user_id):
        extensions.db.session.expire_all()
        return _editar_perfil(media_user_id, username, payload, data, local_datetime_str)


def _editar_perfil(media_user_id, username, payload, data, local_datetime_str):
    perfil_antes = extensions.data_manager.get_user_profile(media_user_id) or {}
    profile_to_update = dict(perfil_antes)
    if 'expiration_datetime_local' in payload:
        _preparar_vencimento_manual(profile_to_update, local_datetime_str)
        mudou = profile_to_update.get('expiration_date') != perfil_antes.get('expiration_date')
        if mudou or 'version' in payload:
            versao = _versao_edicao(media_user_id, perfil_antes, finalidade='vencimento')
            if not _versao_confere(payload.get('version'), versao):
                return _conflito_assinatura()
        if mudou:
            try:
                _exigir_confirmacao(perfil_antes, payload)
            except ConfirmacaoNecessaria:
                return _confirmar_substituicao()

    if 'telegram_user' in data and data['telegram_user'] != perfil_antes.get('telegram_user'):
        try:
            telegram_vinculo.validar_formulario(media_user_id, payload)
            data['telegram_user'] = telegram_vinculo.validar_edicao(media_user_id, data['telegram_user'])
        except telegram_vinculo.ConflitoTelegram:
            extensions.db.session.rollback()
            return jsonify(success=False, message=_("Telegram em uso ou alterado em outra sessão. Recarregue o perfil.")), 409
        except ValueError:
            extensions.db.session.rollback()
            return jsonify(success=False, message=_("Informe um ID numérico de chat privado do Telegram.")), 400
    for campo, valor in data.items():
        if (valor or '') != (perfil_antes.get(campo) or ''):
            profile_to_update[campo] = valor

    alteracoes = {k: v for k, v in profile_to_update.items() if v != perfil_antes.get(k)}
    if not alteracoes:
        return jsonify(success=True, message=_("Nenhuma alteração no perfil."))
    if not perfil_antes:
        alteracoes['username'] = username
    if 'expiration_date' in alteracoes:
        data_nova = alteracoes['expiration_date']
        instante = datetime.fromisoformat(data_nova) if data_nova else None
        try:
            with agendar_vencimento(extensions.scheduler, media_user_id, perfil_antes, alteracoes, instante):
                extensions.data_manager.set_user_profile(media_user_id, alteracoes)
        except Exception:
            logger.error("Não foi possível confirmar a edição do vencimento.")
            return jsonify(success=False, reason='unknown',
                           message=_("Confira o vencimento antes de editar novamente.")), 500
        profile_to_update.update(alteracoes)
        _enforce_user_status_by_date(media_user_id, username, profile_to_update)
    else:
        extensions.data_manager.set_user_profile(media_user_id, alteracoes)

    logger.info(f"Admin '{current_user.username}' atualizou o perfil de '{username}'.")
    audit.registar('utilizador.editar_perfil', alvo_tipo='utilizador', alvo_id=media_user_id,
                   detalhes={'username': username,
                             'campos': audit.diferenca(perfil_antes, profile_to_update)})
    return jsonify({"success": True, "message": _("Perfil do usuário atualizado com sucesso.")})

@users_api_bp.route('/extend-trial/<media_user_id>', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@validate_json(ExtendTrialSchema)
def extend_trial_route(user, validated_data):
    with trava_por_chave('acesso', user['id']):
        extensions.db.session.expire_all()
        return _estender_teste(user, validated_data)


def _estender_teste(user, validated_data):
    from ...extensions import scheduler
    from ...scheduler import end_trial_job

    media_user_id = user['id']
    username = user['username']
    extend_minutes = validated_data.extend_minutes
    profile = extensions.data_manager.get_user_profile(media_user_id)
    
    try:
        now_utc = datetime.now(timezone.utc)
        current_trial_end_utc = now_utc

        if trial_end_date_str := profile.get('trial_end_date'):
            try:
                current_trial_end_utc = datetime.fromisoformat(trial_end_date_str)
            except (ValueError, TypeError):
                current_trial_end_utc = now_utc

        base_time = max(current_trial_end_utc, now_utc)
        new_trial_end_utc = base_time + timedelta(minutes=extend_minutes)

        if old_job_id := profile.get('trial_job_id'):
            try: scheduler.remove_job(old_job_id)
            except JobLookupError: pass

        new_job_id = f"trial_end_{media_user_id}_{secrets.token_hex(4)}"
        naive_run_date = new_trial_end_utc.astimezone(scheduler.timezone).replace(tzinfo=None)
        scheduler.add_job(id=new_job_id, func=end_trial_job, args=[media_user_id], trigger='date', run_date=naive_run_date, replace_existing=True, misfire_grace_time=3600)

        profile['trial_end_date'] = new_trial_end_utc.isoformat()
        profile['trial_job_id'] = new_job_id
        
        # Limpa expiração regular
        if profile.get('expiration_date'):
             profile['expiration_date'] = None
        if old_exp_job := profile.get('expiration_job_id'):
            try: scheduler.remove_job(old_exp_job)
            except JobLookupError: pass
            profile['expiration_job_id'] = None

        campos = ('trial_end_date', 'trial_job_id', 'expiration_date', 'expiration_job_id')
        extensions.data_manager.set_user_profile(media_user_id, {c: profile[c] for c in campos if c in profile})

        blocked_info = extensions.data_manager.get_blocked_user(media_user_id)
        if blocked_info and blocked_info.get('block_reason') in ['trial_expired', 'expired']:
            extensions.media_server.unblock_user(media_user_id)

        logger.info(f"Admin '{current_user.username}' estendeu/iniciou o período de teste de '{username}' por {extend_minutes} minutos.")

        # 🔔 Do outro lado, isto era uma mudança silenciosa: a pessoa continuava
        # a contar com a data antiga, e o único aviso que o painel lhe mandava
        # sobre o teste era o do FIM. Avisar aqui é a metade que faltava.
        #
        # ⚠️ E nunca derruba a rota: o teste já está estendido e a tarefa já foi
        # remarcada quando isto corre. Um canal fora do ar não pode fazer o
        # administrador pensar que a extensão falhou — e, por isso mesmo, a
        # mensagem dele diz se o aviso saiu ou não.
        entrega = {'sent': [], 'failed': []}
        try:
            entrega = extensions.notifier_manager.send_trial_extended_notification(
                user, profile, new_trial_end_utc) or entrega
        except Exception as e:
            logger.warning(f"Não foi possível avisar '{username}' da extensão do teste: {e}")
            entrega = {'sent': [], 'failed': [('', str(e))]}

        fim = naive_run_date.strftime('%d/%m/%Y %H:%M')
        if entrega['sent']:
            mensagem = _("Período de teste estendido/definido. Fim a %(date)s. O usuário foi avisado.", date=fim)
        elif entrega['failed']:
            mensagem = _("Período de teste estendido/definido. Fim a %(date)s. Não foi possível avisar o usuário.", date=fim)
        else:
            mensagem = _("Período de teste estendido/definido. Fim a %(date)s. O usuário não tem contato para ser avisado.", date=fim)

        return jsonify({"success": True, "message": mensagem, "notificado": bool(entrega['sent'])})
    except Exception as e:
        logger.error(f"Erro ao estender teste para '{username}': {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Ocorreu um erro interno ao estender o teste.")}), 500

@users_api_bp.route('/reactivate', methods=['POST'])
@login_required
@admin_required
def reactivate_user_route():
    media_user_id = request.json.get('media_user_id')
    libraries = request.json.get('libraries')

    if not media_user_id or not libraries:
        return jsonify({"success": False, "message": _("Dados incompletos fornecidos.")}), 400

    with trava_por_chave('acesso', media_user_id):
        extensions.db.session.expire_all()
        return _reativar_usuario(media_user_id, libraries)


def _reativar_usuario(media_user_id, libraries):
    profile = extensions.data_manager.get_user_profile(media_user_id)
    if not profile or profile.get('status') != 'inactive':
        return jsonify({"success": False, "message": _("Apenas usuários inativos podem ser reativados.")}), 404

    username = profile.get('username')

    try:
        logger.info(f"Admin '{current_user.username}' a iniciar reativação manual de '{username}'.")

        # ⚠️ Repor o acesso NÃO é "enviar um convite": é o que esta rota chamava,
        # e num servidor de contas locais "enviar convite" quer dizer CRIAR uma
        # conta — com o email por nome, e com uma palavra-passe que ninguém veria.
        # Quem sabe o que é preciso fazer é o backend (ver `restaurar_acesso`).
        restauro = extensions.media_server.restaurar_acesso(media_user_id, profile, libraries=libraries)

        if not restauro.get('success'):
            logger.error(f"Falha ao repor o acesso de '{username}': {restauro.get('message')}")
            return jsonify({"success": False, "message": restauro.get('message') or _("Erro ao restaurar o acesso.")})

        # ⚠️ A identidade pode ter MUDADO: num servidor de contas locais, uma
        # conta apagada e recriada volta com um identificador novo, e o perfil
        # foi migrado para ele. Gravar no antigo criaria um perfil fantasma.
        media_user_id = restauro.get('media_user_id') or media_user_id

        perfil_atual = extensions.data_manager.set_user_profile(media_user_id, {
            'status': 'active',
            'libraries': json.dumps(libraries),
            'pending_invite_link': restauro.get('link_pendente'),
        }, reimportar=True)
        extensions.data_manager.remove_blocked_user(media_user_id)
        reimportar_no_seerr(extensions.media_server, perfil_atual)

        mensagem = _("Usuário reativado com sucesso.")

        # 🛡️ A conta teve de ser criada de novo: a palavra-passe é outra e só o
        # painel a conhece. Sai por notificação e não fica no log nem na
        # resposta desta rota.
        if credenciais := restauro.get('credenciais'):
            extensions.media_server.notifier_manager.send_credentials_notification(
                {'id': media_user_id, 'username': username}, perfil_atual,
                credenciais, link=restauro.get('link'),
            )
            mensagem = _("Conta criada de novo no servidor. As credenciais foram enviadas ao usuário.")

        if extensions.socketio:
            extensions.socketio.emit('user_list_updated', {'message': _("O usuário %(username)s foi reativado.", username=username)}, namespace='/dashboard')

        return jsonify({"success": True, "message": mensagem})

    except Exception as e:
        logger.error(f"Erro interno ao reativar {media_user_id}: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Erro interno ao processar reativação.")}), 500

def _valor_renovacao_manual(profile, data):
    config = load_or_create_config()
    # --- LÓGICA DE FALLBACK INTELIGENTE DE PREÇO ---
    current_screens = profile.get('screen_limit', 0)
    screen_prices = config.get("SCREEN_PRICES", {})
    renewal_price = config.get("RENEWAL_PRICE")

    # 1. Tenta o preço exato do limite atual
    monthly_price_str = screen_prices.get(str(current_screens))

    # 2. Tenta o fallback geral
    if not monthly_price_str or not str(monthly_price_str).strip():
        monthly_price_str = renewal_price

    # 3. Fallback inteligente (procura o menor valor ativo)
    if not monthly_price_str or not str(monthly_price_str).strip():
        valid_prices = []
        for v in screen_prices.values():
            try:
                if v and str(v).strip():
                    valid_prices.append(float(str(v).replace(',', '.')))
            except ValueError:
                continue
        monthly_price_str = str(min(valid_prices)) if valid_prices else "0.00"

    # 4. Conversão à prova de falhas
    try:
        clean_price = str(monthly_price_str).replace(',', '.').strip()
        base_price = float(clean_price) if clean_price else 0.0
    except (ValueError, TypeError):
        base_price = 0.0

    return base_price * data.months


def _exigir_confirmacao(perfil, corpo):
    if perfil.get('expiration_date') and corpo.get('confirm_replace') is not True:
        anterior = datetime.fromisoformat(perfil['expiration_date'])
        if anterior.tzinfo is None:
            anterior = anterior.replace(tzinfo=timezone.utc)
        if anterior > datetime.now(timezone.utc):
            raise ConfirmacaoNecessaria()


def _conflito_assinatura():
    return jsonify(success=False, reason='profile_changed',
                   message=_("A assinatura mudou durante a edição. Recarregue os dados antes de continuar.")), 409


def _confirmar_substituicao():
    return jsonify(success=False, reason='confirm_replace',
                   message=_("Confirme a substituição do vencimento atual.")), 409


@users_api_bp.route('/renew/<media_user_id>', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@validate_json(RenewSubscriptionSchema)
def renew_user_subscription_route(user, validated_data):
    data = validated_data
    corpo = _corpo()
    uid = user['id']
    if administrador(user, load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403

    def preparar(perfil):
        # Executada dentro de serializar_por_conta, antes de qualquer efeito.
        versao = _versao_edicao(uid, perfil, finalidade='renovar')
        if not _versao_confere(corpo.get('version'), versao):
            raise AssinaturaAlterada()
        if (data.base == 'custom') != (data.base_date is not None) or 'base' not in corpo:
            raise AssinaturaAlterada()
        if data.base != 'expiry_date':
            _exigir_confirmacao(perfil, corpo)
        valor = _valor_renovacao_manual(perfil, data)
        # Cada renovação troca o ID da tarefa e invalida a versão anterior.
        # Sem tarefa, a remoção explícita pode recriar o mesmo estado inicial.
        # Nesse caso, mantenha o ID aleatório habitual para um novo recibo.
        txid = 'manual_' + sha256(versao.encode()).hexdigest() if perfil.get('expiration_job_id') else None
        return dict(txid=txid, nome=user['username'], valor=valor,
                    descricao=f"Renovação Admin (+{data.months} mês/meses)",
                    mensagem=_("Renovação manual de %(username)s (%(value)s) registrada.",
                               username=user['username'], value=f"R$ {valor:.2f}"),
                    link=url_for('main.users_page'))

    try:
        vencimento, perfil, pendente = extensions.media_server.renew_subscription(
            uid, data.months, base_mode=data.base, base_date_str=data.base_date,
            expiration_time_str=data.expiration_time, manual=preparar)
    except AssinaturaAlterada:
        return _conflito_assinatura()
    except ConfirmacaoNecessaria:
        return _confirmar_substituicao()
    except Timeout:
        return jsonify(success=False, reason='busy', message=_("Outra atualização está em andamento.")), 409
    except Exception:
        extensions.db.session.rollback()
        logger.error("Não foi possível confirmar a renovação administrativa.")
        return jsonify(success=False, reason='unknown',
                       message=_("Confira o vencimento e o histórico antes de renovar novamente.")), 500

    audit.registar('utilizador.renovar', alvo_tipo='utilizador', alvo_id=uid,
                   detalhes={'meses': data.months, 'base': data.base, 'acesso_pendente': pendente})
    try:
        if extensions.socketio:
            extensions.socketio.emit('new_notification', namespace='/')
    except Exception:
        logger.warning("Não foi possível atualizar o sino em tempo real.")
    try:
        extensions.media_server.notifier_manager.send_renewal_notification(user, vencimento, perfil)
    except Exception:
        logger.warning("Renovação concluída, sem confirmação da notificação externa.")
    mensagem = _("Assinatura renovada. Novo vencimento em %(date)s.", date=vencimento.strftime('%d/%m/%Y'))
    if pendente:
        mensagem += ' ' + _("Confira o acesso no servidor de mídia. Não repita a renovação.")
    return jsonify(success=True, pending=pendente, message=mensagem)


@users_api_bp.route('/delete-permanently', methods=['POST'])
@login_required
@admin_required
def delete_permanently_route():
    media_user_id = request.json.get('media_user_id')
    profile = extensions.data_manager.get_user_profile(media_user_id)
    if administrador(dict(id=media_user_id, username=(profile or {}).get('username')), load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403
    if not profile or profile.get('status') != 'inactive':
        return jsonify({"success": False, "message": _("Apenas usuários inativos podem ser apagados permanentemente.")}), 400

    try:
        username = profile.get('username', 'Desconhecido')
        # Registado ANTES de apagar: depois já não há perfil de onde tirar o
        # nome, e a auditoria sem nome não serve a quem a for ler.
        audit.registar('utilizador.apagar_permanentemente', alvo_tipo='utilizador',
                       alvo_id=media_user_id, detalhes={'perfil': profile})
        extensions.data_manager.delete_user_profile(media_user_id)
        logger.info(f"Admin '{current_user.username}' apagou permanentemente o utilizador '{username}' (ID: {media_user_id}).")
        return jsonify({"success": True, "message": _("Usuário apagado permanentemente.")})
    except Exception as e:
        logger.error(f"Erro ao apagar utilizador {media_user_id}: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Erro interno ao excluir o usuário.")}), 500

@users_api_bp.route('/notify/<media_user_id>', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
def notify_user_route(user):
    profile = extensions.data_manager.get_user_profile(user['id'])
    if not profile.get('expiration_date'):
        return jsonify({"success": False, "message": _("Usuário sem data de vencimento.")})
    
    local_tz = get_localzone()
    exp_date = datetime.fromisoformat(profile['expiration_date']).astimezone(local_tz).date()
    days_left = (exp_date - datetime.now(local_tz).date()).days
    extensions.media_server.notifier_manager.send_expiration_notification(user, days_left, profile)
    
    logger.info(f"Admin '{current_user.username}' disparou uma notificação manual de vencimento para '{user['username']}'.")
    return jsonify({"success": True, "message": _("Notificação de vencimento enviada.")})

def _politica_telas():
    informar = getattr(extensions.media_server, 'informar_limites', None)
    return informar([]) if informar else None


def _versao_edicao(uid, perfil, acessos=None, *, finalidade='limite', servidor=None, politica=None):
    """Assinar o estado exibido sem devolver campos internos no identificador."""
    # A reconciliação também pode ocorrer fora de uma sessão administrativa.
    if not current_user or not current_user.is_authenticated or not current_user.is_admin():
        return None
    servidor = servidor or identidade_servidor(extensions.media_server, load_or_create_config())
    campos = ['edicao-usuarios', finalidade, servidor, str(current_user.id), normalize_user_id(uid),
              versao_perfil(perfil, acessos is not None)]
    if politica is not None:
        campos.extend(['remover', politica.get('plugin'), politica.get('default')])
    if finalidade in ('renovar', 'vencimento'):
        campos.extend([perfil.get('billing_day'), perfil.get('expiration_job_id'), perfil.get('trial_job_id')])
    if acessos is not None:
        titulos = acessos.get('libraries')
        if (not acessos.get('success') or acessos.get('stale') or type(acessos.get('allow_sync')) is not bool
                or not isinstance(titulos, list) or not all(isinstance(t, str) and t.strip() for t in titulos)
                or len(set(titulos)) != len(titulos)):
            return None
        campos.extend([sorted(titulos), acessos['allow_sync']])
    segredo = current_app.secret_key
    if isinstance(segredo, str):
        segredo = segredo.encode()
    return hmac.digest(segredo, json.dumps(campos).encode(), 'sha256').hex()


def _versao_confere(versao, atual):
    return bool(atual and isinstance(versao, str) and versao.isascii() and secrets.compare_digest(versao, atual))


def _edicao_desatualizada():
    return jsonify(success=False, reason='profile_changed',
                   message=_("Este usuário foi atualizado durante a edição. Confira os dados atuais antes de continuar.")), 409


@users_api_bp.route('/libraries/<media_user_id>')
@login_required
@admin_required
@user_lookup_by_id
def get_user_libraries_route(user):
    uid = user['id']
    # Uma consulta lenta nunca deve receber a versão de um perfil mais novo.
    perfil = extensions.data_manager.get_user_profile(uid)
    acessos = extensions.media_server.get_user_libraries(uid)
    if not isinstance(acessos, dict):
        return jsonify(success=False, reason='communication', message=_("Não foi possível conferir os acessos.")), 503
    return jsonify(dict(acessos, version=_versao_edicao(uid, perfil, acessos) if perfil else None))


def _exclusiva(func):
    """Bibliotecas e limites não podem se sobrepor a outra edição em lote."""
    @wraps(func)
    def executar(*args, **kwargs):
        try:
            with trava_por_chave('administracao', 'usuarios', timeout=0):
                return func(*args, **kwargs)
        except Timeout:
            return jsonify(success=False, message=_("Outra atualização está em andamento.")), 409
    return executar


def _corpo():
    corpo = request.get_json(silent=True)
    return corpo if isinstance(corpo, dict) else {}


def _bibliotecas_validas(titulos):
    if (not isinstance(titulos, list) or not titulos or
            not all(isinstance(t, str) and t.strip() for t in titulos) or len(set(titulos)) != len(titulos)):
        return False
    try:
        servidor = extensions.media_server
        catalogo = getattr(servidor, 'atualizar_catalogo', servidor.get_libraries)()
        nomes = {b['title'] for b in catalogo}
        return len(nomes) == len(catalogo) and set(titulos) <= nomes
    except Exception:
        return False


@users_api_bp.route('/update-libraries', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@_exclusiva
def update_libraries_route(user):
    corpo = _corpo()
    libs, permitir = corpo.get('libraries'), corpo.get('allow_sync')
    if administrador(user, load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403
    if (permitir is not None and type(permitir) is not bool) or not _bibliotecas_validas(libs):
        return jsonify(success=False, message=_("Confira as bibliotecas e permissões.")), 400
    uid = user['id']
    with trava_por_chave('acesso', uid, timeout=0):
        extensions.db.session.expire_all()
        perfil = extensions.data_manager.get_user_profile(uid)
        if not perfil:
            return jsonify(success=False, reason='missing_profile', message=_("Perfil não encontrado.")), 404
        atual = extensions.media_server.get_user_libraries(uid)
        versao = _versao_edicao(uid, perfil, atual) if isinstance(atual, dict) else None
        if not versao:
            return jsonify(success=False, reason='communication', message=_("Não foi possível conferir os acessos.")), 503
        if not _versao_confere(corpo.get('version'), versao):
            return _edicao_desatualizada()
        if corpo.get('reconcile') is True:
            # Salvar a seleção já vigente apenas no painel. Conferir novamente
            # sob a trava, inclusive downloads, sem reenviar a operação remota.
            if atual['allow_sync'] is not permitir or sorted(atual['libraries']) != sorted(libs):
                return _edicao_desatualizada()
            res = persistir_bibliotecas(extensions.data_manager, uid, libs, permitir)
        else:
            res = extensions.media_server.update_user_libraries(uid, libs, allow_sync=permitir)
    motivo = res.get('reason', 'applied' if res.get('success') else 'rejected')
    audit.registar('utilizador.bibliotecas', alvo_tipo='utilizador', alvo_id=uid,
                   detalhes={'bibliotecas': libs, 'downloads': permitir, 'estado': motivo})
    if motivo in ('local_pending', 'remote_unknown'):
        return jsonify(success=False, reason=motivo, pending=True), 202
    if not res.get('success'):
        return jsonify(success=False, reason=motivo, message=_("Não foi possível atualizar as bibliotecas.")), 502
    return jsonify(success=True, message=_("Bibliotecas atualizadas."))


def _nova_confirmacao():
    return jsonify(success=False, reason='new_preview',
                   message=_("Confirmação inválida, usada ou desatualizada. Confira a operação novamente.")), 409


def _repeticao_invalida():
    return jsonify(success=False, reason='invalid_retry',
                   message=_("Repetição indisponível. Inicie uma nova operação e confira os dados atuais.")), 409


def _registrar_conflitos(resultado, conflitos):
    if not conflitos:
        return
    resultado['conflicts'] += len(conflitos)
    resultado['skipped'] -= len(conflitos)
    resultado['issues'].extend(dict(id=uid, reason='profile_changed') for uid in sorted(conflitos))
    resultado['reasons']['profile_changed'] = resultado['conflicts']
    resultado.update(success=False, partial=bool(resultado['updated']))


@tempo_de_lote()
def _lote(*, bibliotecas=False):
    inicio = monotonic()
    corpo = _corpo()
    servidor, dados = extensions.media_server, extensions.data_manager
    config = load_or_create_config()
    tipo = getattr(servidor, 'SERVER_TYPE', config.get('MEDIA_SERVER_TYPE', 'plex'))
    if bibliotecas:
        valor = corpo.get('libraries')
        if 'allow_sync' in corpo or not _bibliotecas_validas(valor):
            return jsonify(success=False, message=_("Confira as bibliotecas disponíveis.")), 400
        acao = 'utilizador.bibliotecas_global'
    else:
        valor = corpo.get('screens')
        if type(valor) is not int or not -1 <= valor <= 6:
            return jsonify(success=False, message=_("Limite de telas inválido.")), 400
        valor = 0 if valor == -1 else valor
        acao = 'utilizador.limite_de_telas_global'

    vinculo = [identidade_servidor(servidor, config), str(current_user.id), acao, valor]
    operacao = sha256(json.dumps(vinculo).encode()).hexdigest()
    referencia = corpo.get('retry_ref')
    originais = None
    if 'retry_ids' in corpo or 'retry_ref' in corpo:
        alvos = corpo.get('retry_ids')
        if not isinstance(alvos, list) or not alvos or not all(
            type(uid) in (int, str) and normalize_user_id(uid) for uid in alvos
        ):
            return jsonify(success=False, message=_("Seleção inválida.")), 400
        if not isinstance(referencia, str) or len(referencia) != 43:
            return _repeticao_invalida()
        origem = extensions.cache.get('repeticao:' + referencia)
        if not origem or origem[0] != operacao or sorted(map(normalize_user_id, alvos)) != sorted(origem[1]):
            return _repeticao_invalida()
        originais = origem[1]
    if type(corpo.get('preview', False)) is not bool:
        return jsonify(success=False, message=_("Operação inválida.")), 400
    previa = corpo.get('preview')
    chave = corpo.get('scope')
    if not previa and (not isinstance(chave, str) or len(chave) != 43):
        return _nova_confirmacao()
    usuarios = consultar(servidor, force_refresh=True)
    extensions.db.session.expire_all()
    atuais, ignorados, conflitos = selecionar(usuarios, dados, config, current_user.id, tipo, originais,
                                               bibliotecas=bibliotecas)
    informar = getattr(servidor, 'informar_limites', None)
    padrao = informar([]) if valor == 0 and informar else None
    # Na repetição o conjunto máximo já está na referência de origem. Quem
    # perdeu elegibilidade nunca entra de volta em uma prévia confirmada.
    vinculo = [operacao, padrao, referencia, None if originais else sorted(atuais)]
    assinatura = sha256(json.dumps(vinculo).encode()).hexdigest()
    if previa:
        resumo = dict(success=True, eligible=len(atuais), skipped=ignorados, stream_policy=padrao)
        if originais:
            resumo.update(original_failed=len(originais), excluded=len(originais) - len(atuais),
                          conflicts=len(conflitos), issues=[dict(id=u, reason='profile_changed')
                                                           for u in sorted(conflitos)])
            if not atuais:
                extensions.cache.delete('repeticao:' + referencia)
                return jsonify(resumo)
        chave = secrets.token_urlsafe(32)
        registro = (assinatura, atuais, conflitos)
        if not extensions.cache.set('previa:' + chave, registro, timeout=180):
            return jsonify(success=False, message=_("Prévia indisponível. Tente novamente.")), 503
        return jsonify(**resumo, scope=chave)
    registro = extensions.cache.get('previa:' + chave)
    if not registro or not extensions.cache.delete('previa:' + chave) or registro[0] != assinatura:
        return _nova_confirmacao()
    versoes = registro[1]
    ids = list(versoes)
    if originais:
        # _exclusiva serializa o consumo entre workers, inclusive se duas
        # abas tiverem solicitado prévias diferentes da mesma repetição.
        if not extensions.cache.delete('repeticao:' + referencia):
            return _repeticao_invalida()
        conflitos = registro[2] | (conflitos & versoes.keys())
        ids = [uid for uid in versoes if uid in atuais]
        ignorados = len(originais) - len(ids)
    if bibliotecas:
        resultado = servidor.update_all_users_libraries(valor, ids=ids, ignorados=ignorados, versoes=versoes)
    else:
        resultado = executar_lote(ids, ignorados, dados, tipo,
                                  lambda uid: atualizar_limite(servidor, dados, uid, valor), versoes=versoes)
    _registrar_conflitos(resultado, conflitos)
    if resultado['retry_ids']:
        nova = secrets.token_urlsafe(32)
        falhas = {uid: versoes[uid] for uid in resultado['retry_ids']}
        if extensions.cache.set('repeticao:' + nova, (operacao, falhas), timeout=600):
            resultado['retry_ref'] = nova
    resultado['duration_ms'] = round((monotonic() - inicio) * 1000)
    nomes = {normalize_user_id(u['id']): u['username'] for u in usuarios}
    resultado['usernames'] = {p['id']: nomes.get(p['id']) for p in resultado['issues']}
    contagens = {k: v for k, v in resultado.items() if type(v) is int}
    audit.registar(acao, alvo_tipo='utilizador', detalhes={'depois': valor, **contagens, 'motivos': resultado['reasons']})
    # Lote concluído, inclusive quando todos os itens falharam. O cliente
    # precisa do resumo e dos IDs para repetir somente as falhas.
    return jsonify(resultado)


@users_api_bp.route('/update-all-libraries', methods=['POST'])
@login_required
@admin_required
@_exclusiva
def update_all_libraries_route():
    return _lote(bibliotecas=True)


@users_api_bp.route('/remove', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@_exclusiva
def remove_user_route(user):
    media_user_id = user['id']
    if administrador(user, load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403
    with trava_por_chave('acesso', media_user_id, timeout=0):
        res = extensions.media_server.remove_user(media_user_id)
    if res.get('success'):
        logger.info(f"Admin '{current_user.username}' removeu/inativou um utilizador com sucesso.")
        audit.registar('utilizador.remover', alvo_tipo='utilizador', alvo_id=media_user_id)
    return jsonify(res)

@users_api_bp.route('/block', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@_exclusiva
def block_user_route(user):
    if administrador(user, load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403
    with trava_por_chave('acesso', user['id'], timeout=0):
        res = extensions.media_server.block_user(user['id'], reason='manual')
    if res.get('success'):
        logger.info(f"Admin '{current_user.username}' bloqueou manualmente '{user['username']}'.")
        audit.registar('utilizador.bloquear', alvo_tipo='utilizador', alvo_id=user['id'],
                       detalhes={'username': user['username'], 'motivo': 'manual'})
    return jsonify(res)

@users_api_bp.route('/unblock', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@_exclusiva
def unblock_user_route(user):
    if administrador(user, load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403
    with trava_por_chave('acesso', user['id'], timeout=0):
        res = extensions.media_server.unblock_user(user['id'])
    if res.get('success'):
        logger.info(f"Admin '{current_user.username}' desbloqueou manualmente '{user['username']}'.")
        audit.registar('utilizador.desbloquear', alvo_tipo='utilizador', alvo_id=user['id'],
                       detalhes={'username': user['username']})
    return jsonify(res)

@users_api_bp.route('/update-limit', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
@_exclusiva
def update_limit_route(user):
    screens = _corpo().get('screens')
    if type(screens) is not int or not 0 <= screens <= 6:
        return jsonify(success=False, message=_("Limite de telas inválido.")), 400
    if administrador(user, load_or_create_config(), current_user.id):
        return jsonify(success=False, message=_("Conta protegida.")), 403
    uid = user['id']
    with trava_por_chave('acesso', uid, timeout=0):
        extensions.db.session.expire_all()
        dados = extensions.data_manager
        perfil = dados.get_user_profile(uid)
        if not perfil:
            return jsonify(success=False, reason='missing_profile', message=_("Perfil não encontrado.")), 404
        politica = _politica_telas() if screens == 0 else None
        if not _versao_confere(_corpo().get('version'), _versao_edicao(uid, perfil, politica=politica)):
            return _edicao_desatualizada()
        resultado = atualizar_limite(extensions.media_server, dados, uid, screens)
    if not resultado.get('success') and not resultado.get('pending'):
        return jsonify(success=False, reason='persistence', message=_("Não foi possível salvar o limite.")), 500
    audit.registar('utilizador.limite_de_telas', alvo_tipo='utilizador', alvo_id=uid,
                   detalhes={'username': user['username'], 'antes': perfil.get('screen_limit'),
                             'depois': screens, 'estado': resultado.get('reason')})
    mensagem = _("Limite aplicado.")
    if resultado.get('pending'):
        mensagem = _("Limite salvo no painel. Sincronização com o StreamLimiter pendente.")
    elif resultado.get('reason') == 'plugin_absent':
        mensagem = _("Limite aplicado pelo painel. StreamLimiter ausente.")
    return jsonify(**resultado, message=mensagem), 202 if resultado.get('pending') else 200


@users_api_bp.route('/update-all-limits', methods=['POST'])
@login_required
@admin_required
@_exclusiva
def update_all_limits_route():
    return _lote()


@users_api_bp.route('/toggle-overseerr', methods=['POST'])
@login_required
@admin_required
@user_lookup_by_id
def toggle_overseerr_access_route(user): 
    access = request.json.get('access', False)
    res = extensions.media_server.toggle_overseerr_access(user['id'], access)
    if res.get('success'):
        logger.info(f"Admin '{current_user.username}' alterou acesso Overseerr de '{user['username']}' para {access}.")
        audit.registar('utilizador.acesso_pedidos', alvo_tipo='utilizador', alvo_id=user['id'],
                       detalhes={'username': user['username'], 'depois': access})
    return jsonify(res)

@users_api_bp.route('/payments/<media_user_id>')
@login_required
def get_user_payments_history(media_user_id):
    # 🐛 CORREÇÃO DE SEGURANÇA: a verificação anterior era `not current_user.is_admin`.
    # Como `is_admin` é um MÉTODO, a expressão avaliava o objeto do método — sempre
    # verdadeiro — e a condição nunca era satisfeita. Na prática, qualquer utilizador
    # autenticado conseguia ler o histórico de pagamentos de qualquer outra pessoa.
    if not current_user.is_admin() and str(current_user.id) != str(media_user_id):
        return jsonify({"success": False, "message": _("Acesso não autorizado.")}), 403
    page = request.args.get('page', 1, type=int)
    size = request.args.get('limit', 10, type=int)
    if not 1 <= size <= 50 or not 1 <= page <= 1000000:
        return jsonify(success=False, message=_("Página inválida.")), 400
    paginar = 'page' in request.args or 'limit' in request.args
    try:
        rows = extensions.data_manager.get_payments_by_user(
            media_user_id, offset=(page - 1) * size, limit=size + 1 if paginar else None)
    except Exception as erro:
        extensions.db.session.rollback()
        logger.warning("Histórico de pagamentos indisponível (%s).", type(erro).__name__)
        return jsonify(success=False, message=_("Histórico de pagamentos temporariamente indisponível.")), 503
    campos = ('txid', 'created_at', 'screens', 'description', 'value', 'status', 'provider', 'is_proration',
              'referral_credit_used', 'coupon_code', 'original_cents')
    pagamentos = [{k: p.get(k) for k in campos} for p in (rows[:size] if paginar else rows)]
    return jsonify(success=True, payments=pagamentos, pagination=dict(page=page, has_more=paginar and len(rows) > size))

# ==========================================
# FUNÇÕES AUXILIARES (HELPERS PRIVADOS)
# ==========================================

def _avatar_atualizado(media_user_id, *, estrito=False):
    """O avatar que o servidor tem AGORA, e atualiza a sessão se tiver mudado.

    Devolve o da sessão quando o servidor não sabe responder — é melhor um
    avatar antigo do que nenhum.
    """
    atual = current_user.thumb
    try:
        utilizador = extensions.media_server.get_user_by_id(media_user_id)
    except Exception as e:
        if estrito:
            raise
        logger.debug("Avatar indisponível (%s).", type(e).__name__)
        return atual

    novo = (utilizador or {}).get('thumb')
    if not utilizador or novo == atual:
        return atual

    # A sessão é a fonte do cabeçalho em TODAS as páginas: sem a atualizar, a
    # "Minha Conta" mostrava a imagem nova e o resto do painel a antiga.
    detalhes = dict(session.get('user_details') or {})
    if detalhes:
        detalhes['thumb'] = novo
        session['user_details'] = detalhes

    return novo


def _get_expiration_details(profile, config):
    expiration_info = {"date": None, "days_left": None, "status": "active"}
    if exp_str := profile.get('expiration_date'):
        try:
            local_tz = get_app_timezone()
            exp_dt_local = vencimento_local(exp_str)
            expiration_info["date"] = format_date(exp_dt_local.date(), 'd \'de\' MMMM \'de\' yyyy')
            
            expiration_info["status"], expiration_info["days_left"] = estado_do_vencimento(
                exp_dt_local, datetime.now(local_tz), config)
        except (ValueError, TypeError): 
            pass
    return expiration_info

def _perfil_ausente(uid, versao):
    with trava_por_chave('acesso', uid):
        extensions.db.session.expire_all()
        atual = extensions.data_manager.get_user_profile(uid)
        if not atual or atual.get('status') != 'active':
            return atual
        if tuple(atual.get(c) for c in _CAMPOS_AUSENCIA) != versao:
            return atual
        return extensions.data_manager.set_user_profile(uid, {'status': 'inactive'})


def _sync_plex_and_local_profiles(all_plex_users_list, admin_username, versoes=None, *, reconciliar=True):
    """Junta a lista do servidor de média aos perfis locais, para os cartões.

    ⚠️ **As duas metades falam da mesma pessoa em formatos diferentes**: o Plex
    identifica as contas por um inteiro e a base de dados devolve a identidade
    sempre como texto (o tipo `UserId`). Juntá-las sem normalizar dá sempre
    falso, e sem erro nenhum: o painel conclui que cada utilizador do servidor é
    NOVO (cartão sem nome, sem vencimento, com zero telas e sem link de
    pagamento) e que cada perfil guardado já não está no servidor (marca-o
    `inactive` e reescreve-lhe o limite de telas). É o que se vê depois de
    restaurar o backup de um painel só-Plex, em que os IDs eram inteiros dos
    dois lados.

    A fachada já normaliza o que devolve; aqui normaliza-se outra vez porque é
    esta função que decide desativar perfis, e isso não pode depender de o
    backend se portar bem.
    """
    plex_user_details = {}
    for u in validar_lista(all_plex_users_list):
        if (media_user_id := normalize_user_id(u.get('id'))) is None:
            continue
        plex_user_details[media_user_id] = {**u, 'id': media_user_id}

    administradores = {uid for uid, dados in plex_user_details.items() if dados.get('is_admin')}
    admin_id = normalize_user_id(load_or_create_config().get('ADMIN_USER_ID'))
    administradores.add(admin_id)
    media_user_ids = set(plex_user_details.keys())
    all_profiles_from_db = extensions.data_manager.get_all_user_profiles()
    blocked_users_data = {normalize_user_id(k): v
                          for k, v in extensions.data_manager.get_blocked_users_dict().items()}
    local_profile_ids = {normalize_user_id(p.get('media_user_id')) for p in all_profiles_from_db}

    all_users_to_return = []
    servidor = identidade_servidor(extensions.media_server, load_or_create_config())

    # O cartão novo usa o mesmo perfil que acabamos de salvar, inclusive o link
    # de pagamento e as permissões. Não é preciso recarregar a página.
    for plex_id, plex_data in plex_user_details.items():
        if reconciliar and plex_id not in administradores and plex_id not in local_profile_ids and plex_data['username'] != admin_username:
            with trava_por_chave('acesso', plex_id):
                profile = extensions.data_manager.get_user_profile(plex_id)
                if not profile:
                    profile = extensions.data_manager.set_user_profile(plex_id, {
                        'username': plex_data['username'], 'email': plex_data.get('email'),
                        'screen_limit': 0, 'status': 'active', 'hide_from_leaderboard': False, 'overseerr_access': False
                    })
            all_profiles_from_db.append(profile)

    for profile in all_profiles_from_db:
        media_user_id = normalize_user_id(profile.get('media_user_id'))
        username = profile.get('username')

        # O administrador pode ter perfil local sem fazer parte da lista de amigos.
        if not media_user_id or media_user_id in administradores or username == admin_username:
            continue
        # Perfis legados sem tipo continuam visíveis. Um perfil de outro
        # backend não pode fornecer dados ou token ao cartão, mesmo com ID igual.
        tipo = profile.get('media_server_type')
        if tipo and tipo != getattr(extensions.media_server, 'SERVER_TYPE', tipo):
            continue
        if media_user_id not in media_user_ids:
            if reconciliar and profile.get('status') == 'active':
                if versoes is None:
                    versao = tuple(profile.get(c) for c in _CAMPOS_AUSENCIA)
                else:
                    versao = versoes.get(media_user_id)
                if versao is not None:
                    profile = _perfil_ausente(media_user_id, versao)
            if not profile:
                continue
            all_users_to_return.append({
                'renewal_version': _versao_edicao(media_user_id, profile, finalidade='renovar', servidor=servidor),
                'id': media_user_id, 'username': username, 'name': profile.get('name'),
                'email': profile.get('email'), 'thumb': None, 'is_blocked': media_user_id in blocked_users_data,
                'status': profile.get('status', 'inactive'), 'screen_limit': profile.get('screen_limit', 0),
                'expiration_date': profile.get('expiration_date'), 'trial_end_date': profile.get('trial_end_date'),
                'is_on_trial': False, 'payment_token': profile.get('payment_token')
            })
            continue

        plex_data = plex_user_details.get(media_user_id, {})
        if reconciliar and profile.get('username') != plex_data.get('username'):
              profile['username'] = plex_data.get('username')
              extensions.data_manager.set_user_profile(media_user_id, {'username': plex_data.get('username')})
              username = plex_data.get('username')

        is_blocked = media_user_id in blocked_users_data
        if reconciliar and not is_blocked and not plex_data.get('is_disabled'):
            profile = confirmar_retorno(extensions.media_server, extensions.data_manager, profile)
            if not profile:
                continue
        final_status = profile.get('status', 'inactive')

        is_on_trial = teste_a_decorrer(profile)

        # 🐛 Um perfil vindo de um painel antigo pode não ter `payment_token`: a
        # coluna nasceu depois dele e só é preenchida quando o perfil é gravado.
        # Sem ele, o "copiar link de pagamento" responde que a pessoa não tem
        # link nenhum. Gravar o perfil gera-o (é o `set_user_profile` que o faz),
        # e isto acontece uma vez só — na visita seguinte já lá está.
        payment_token = profile.get('payment_token')
        if reconciliar and not payment_token:
            atualizado = extensions.data_manager.set_user_profile(media_user_id, {}) or {}
            payment_token = atualizado.get('payment_token')

        user_data = {
            'renewal_version': _versao_edicao(media_user_id, profile, finalidade='renovar', servidor=servidor),
            'id': media_user_id, 'username': username, 'name': profile.get('name'),
            'email': (plex_data.get('email') or '').strip() or profile.get('email'), 'thumb': plex_data.get('thumb'),
            'is_blocked': is_blocked, 'status': final_status, 'screen_limit': profile.get('screen_limit', 0),
            'expiration_date': profile.get('expiration_date'), 'trial_end_date': profile.get('trial_end_date'),
            'is_on_trial': is_on_trial, 'payment_token': payment_token
        }
        
        all_users_to_return.append(user_data)

    from ...services.xp.screens import extras, effective_limit
    counts = extras([u['id'] for u in all_users_to_return])
    for user in all_users_to_return:
        user['effective_screens'] = effective_limit(user['id'], user['screen_limit'], counts)
    return all_users_to_return

def _momento_do_vencimento(local_datetime_str, config):
    """O instante que o administrador escolheu, lido no fuso DELE.

    🐛 **O fuso de quem escolhe não é o do servidor.** O formulário manda a
    hora de parede (`2026-09-05T23:59`) e isto fazia
    `datetime.fromisoformat(...)`, que devolve uma data INGÉNUA: o
    `astimezone(timezone.utc)` que vinha a seguir assume o fuso do SISTEMA.
    Num contentor sem `TZ` definido — o padrão do Docker — isso é UTC, e um
    administrador no Brasil que escolhesse as 23:59 ficava com o vencimento
    às 20:59 dele.

    E deslizava a cada gravação, sempre no mesmo sentido: ao reabrir, o modal
    faz `new Date(expiration_date)` e mostra as 20:59 (o navegador lê o
    `+00:00` e converte para o fuso de quem olha); gravar outra vez sem tocar
    em nada escrevia as 17:59. Medido, com o servidor em UTC e o painel aberto
    no Brasil:

        volta 1: guardado 23:59Z  ->  o campo mostra 20:59
        volta 2: guardado 20:59Z  ->  o campo mostra 17:59
        volta 3: guardado 17:59Z  ->  o campo mostra 14:59

    Hoje o navegador manda o deslocamento (`comDeslocamentoLocal`, em
    `utils.js`) e o instante é inequívoco — deixa de depender de o `TZ` do
    contentor coincidir com o de quem está a clicar.

    ⚠️ **Uma data SEM deslocamento continua a ser aceite**, e continua a ser
    lida no fuso do painel: é o que chega de um navegador com o JavaScript
    antigo em cache, e recusá-la trocaria um erro de três horas por um erro
    a gravar.
    """
    fuso_do_painel = get_app_timezone()
    escolhido = datetime.fromisoformat(local_datetime_str)

    if escolhido.tzinfo is None:
        # ⚠️ `pytz` não se usa com `tzinfo=`: ali ele dá o deslocamento da
        # ÉPOCA (LMT), que em São Paulo são -03:06. `localize` é a porta.
        escolhido = fuso_do_painel.localize(escolhido)

    if config.get("UNIVERSAL_EXPIRATION_ENABLED"):
        try:
            hora, minuto = (int(p) for p in config.get("UNIVERSAL_EXPIRATION_TIME", "23:59").split(':'))
        except (ValueError, IndexError):
            pass
        else:
            # ⚠️ A hora universal é do PAINEL, não de quem está a clicar: é a
            # mesma que os `CronTrigger` do agendador usam, e a definição é
            # "bloquear toda a gente às 23:59" — uma hora só, não uma por
            # administrador. O DIA continua a ser o escolhido, que é a única
            # coisa que o formulário deixa escolher quando isto está ligado
            # (o campo da hora aparece desativado).
            escolhido = fuso_do_painel.localize(
                datetime(escolhido.year, escolhido.month, escolhido.day, hora, minuto))

    return escolhido


def _preparar_vencimento_manual(profile_to_update, local_datetime_str):
    """Só calcula os campos. A troca das tarefas depende da versão e do commit."""
    if local_datetime_str:
        escolhido = _momento_do_vencimento(local_datetime_str, load_or_create_config())
        instante_utc = escolhido.astimezone(timezone.utc)
        anterior = profile_to_update.get('expiration_date')
        if anterior:
            try:
                if _momento_do_vencimento(anterior, {}).astimezone(timezone.utc) == instante_utc:
                    return
            except (ValueError, TypeError):
                pass  # Uma data antiga inválida pode ser corrigida pelo administrador.
        profile_to_update['expiration_date'] = instante_utc.isoformat()

        # 🐛 CORREÇÃO: ao definir a data de vencimento MANUALMENTE, é preciso mover
        # também a âncora do dia de faturação. Caso contrário, a âncora antiga
        # continuava a mandar nas renovações seguintes e "puxava" o vencimento de
        # volta para o dia antigo — por exemplo, definir 05/09 e, ao renovar, obter
        # 26/10 em vez de 05/10, porque o billing_day ainda era 26.
        # Uma data definida à mão pelo administrador é uma decisão explícita e deve
        # passar a ser a nova referência.
        #
        # ⚠️ O dia é o que a PESSOA escolheu, não o que dá no fuso do painel.
        # Um vencimento a 05/09 às 23:59 no Brasil é 06/09 às 02:59 em UTC:
        # ancorar a faturação no 6 mudava o dia da cobrança de toda a gente que
        # escolhesse uma hora depois das 21:00.
        profile_to_update['billing_day'] = escolhido.day
    else:
        profile_to_update['expiration_date'] = None

def _enforce_user_status_by_date(media_user_id, username, profile_to_update):
    is_blocked = extensions.data_manager.get_blocked_user(media_user_id) is not None
    now_utc = datetime.now(timezone.utc)
    new_status = 'active'

    if exp_date_str := profile_to_update.get('expiration_date'):
        exp_date_utc = datetime.fromisoformat(exp_date_str).astimezone(timezone.utc)
        if exp_date_utc <= now_utc: new_status = 'expired'
    elif trial_end_str := profile_to_update.get('trial_end_date'):
        trial_end_utc = datetime.fromisoformat(trial_end_str).astimezone(timezone.utc)
        if trial_end_utc <= now_utc: new_status = 'trial_expired'

    if new_status != 'active':
        current_block_info = extensions.data_manager.get_blocked_user(media_user_id)
        if not current_block_info or current_block_info.get('block_reason') != new_status:
            extensions.media_server.block_user(media_user_id, reason=new_status)
    elif is_blocked:
        block_reason = extensions.data_manager.get_blocked_user(media_user_id).get('block_reason')
        if block_reason in ['expired', 'trial_expired']:
            extensions.media_server.unblock_user(media_user_id)


# ==========================================
# SISTEMA DE REFERÊNCIA ("INDIQUE E GANHE")
# ==========================================

@users_api_bp.route('/referral/me', methods=['GET'])
@login_required
def get_my_referral_info():
    """
    Devolve o código, o link e as estatísticas de indicação do utilizador
    autenticado. O código é gerado na primeira vez que esta rota é chamada.
    """
    config = load_or_create_config()
    if not config.get("REFERRAL_ENABLED", False):
        return jsonify({"success": True, "enabled": False})

    try:
        media_user_id = normalize_user_id(current_user.id)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": _("Usuário inválido.")}), 400

    stats = extensions.referral_manager.get_referral_stats(media_user_id)
    code = stats['code']
    if stats['pode_indicar'] and not code:
        code = stats['code'] = extensions.referral_manager.get_or_create_code(media_user_id)

    # O link aponta para a página pública de convite, com o código anexado.
    base_url = (config.get("APP_BASE_URL") or request.host_url).rstrip('/')
    stats['link'] = f"{base_url}/r/{code}" if code else None

    response = jsonify({"success": True, **stats})
    response.cache_control.no_store = True
    return response


@users_api_bp.route('/referral/claim', methods=['POST'])
@login_required
@limiter.limit("10 per hour", override_defaults=False)
def claim_referral_code():
    """
    Regista que o utilizador autenticado foi indicado por alguém. Só tem efeito
    uma vez por utilizador; a recompensa só é paga quando ele efetuar a primeira
    compra (ver ReferralManager.reward_referrer_on_payment).
    """
    data = request.get_json(silent=True)
    code = data.get('code') if isinstance(data, dict) else None

    try:
        media_user_id = normalize_user_id(current_user.id)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": _("Usuário inválido.")}), 400

    result = extensions.referral_manager.register_referral(media_user_id, code)
    return jsonify(result), (200 if result.get('success') else 400)
