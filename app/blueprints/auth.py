# app/blueprints/auth.py

import uuid
import hmac
import secrets
import logging
import requests
import time
from functools import wraps
from datetime import datetime, timezone, timedelta

from flask import Blueprint, render_template, redirect, url_for, flash, session, jsonify, request, current_app
from flask_login import login_user, logout_user, login_required, current_user
from plexapi.myplex import MyPlexAccount
from flask_babel import gettext as _

from ..models import User
from ..config import is_configured, load_or_create_config, save_app_config
from ..extensions import media_server, data_manager, limiter
from flask_limiter.util import get_remote_address

from ..services.password_reset import (
    aplicar_reposicao, pedir_reposicao, servidor_repoe_palavras_passe,
)
from ..services.media_server.reativacao import confirmar_retorno
from ..utils import tentativas_de_login
from ..utils.identity import normalize_user_id, same_user
from ..utils.navigation import endpoint_inicial_do_utilizador

# --- Configurações e Constantes ---
logger = logging.getLogger(__name__)
auth_bp = Blueprint('auth', __name__)

PLEX_API_BASE_URL = "https://plex.tv/api/v2"
REQUEST_TIMEOUT = 10  # Segundos

# 🔒 Chaves usadas para amarrar o PIN do Plex à sessão que o pediu.
# O 'client_id' é gerado pelo servidor em /plex/auth-context e guardado aqui; as
# rotas de verificação só aceitam PINs cujo client_id corresponda ao da sessão.
PLEX_CLIENT_ID_SESSION_KEY = 'plex_auth_client_id'
PLEX_CLIENT_ID_ISSUED_AT_KEY = 'plex_auth_client_id_issued_at'
# Um PIN do Plex vive ~15 minutos; passado esse tempo a ligação é descartada para
# que um client_id antigo não continue indefinidamente válido na sessão.
PLEX_AUTH_CONTEXT_MAX_AGE = 15 * 60

# -------------------------------------------------------------------------
# CACHE PARA DEBOUNCING DE LOGS (Evita spam em polling/redirecionamentos)
# -------------------------------------------------------------------------
access_log_cache = {}

def should_log_access(identifier, cooldown=5):
    """
    Verifica se deve logar o acesso ou se é um 'spam' de requisições rápidas.
    Útil para endpoints de polling ou redirects.
    """
    try:
        now = time.time()
        last_time = access_log_cache.get(identifier, 0)
        
        if len(access_log_cache) > 2000:
            access_log_cache.clear()
        
        if now - last_time > cooldown:
            access_log_cache[identifier] = now
            return True
        return False
    except Exception:
        return True

# --- Helpers ---
def safe_log_request_info(force=False, identifier=None):
    """
    Faz o log de informações da requisição de forma segura e controlada.
    Se force=False, aplica debounce baseado no IP ou identificador.
    """
    try:
        if not force:
            key = identifier or request.remote_addr
            if not should_log_access(key, cooldown=60):
                return

        user_agent = request.headers.get('User-Agent', 'unknown')
        logger.debug(f"Requisição recebida - endpoint: {request.endpoint} - UA: {user_agent}")
    except Exception:
        pass

def _remember_auth_client_id(client_id):
    """Guarda na sessão o client_id que o servidor acabou de emitir."""
    session[PLEX_CLIENT_ID_SESSION_KEY] = str(client_id)
    session[PLEX_CLIENT_ID_ISSUED_AT_KEY] = time.time()


def _client_id_belongs_to_session(client_id):
    """
    Confirma que este PIN pertence ao fluxo de autenticação iniciado NESTA sessão.

    🔒 Sem esta verificação, as rotas de verificação de PIN aceitavam qualquer par
    (client_id, pin_id) vindo do URL. Isso permitia dois abusos:

    1. **Login CSRF**: um atacante criava um PIN, autorizava-o com a SUA conta Plex
       e depois levava a vítima a abrir `/auth/plex/check-pin/<atacante>/<pin>`
       (basta um `<img>` ou um redirecionamento). A vítima ficava autenticada na
       conta do atacante e podia, por exemplo, pagar uma renovação para ela.
    2. **Proxy aberto para o plex.tv**: `/auth/plex/check-pin-for-token` devolvia o
       token Plex de qualquer PIN a quem o pedisse, sem qualquer relação com a sessão.

    Amarrar o client_id à sessão fecha ambos: só quem pediu o contexto de
    autenticação consegue trocar o PIN correspondente.
    """
    expected = session.get(PLEX_CLIENT_ID_SESSION_KEY)
    if not expected or not client_id:
        return False

    issued_at = session.get(PLEX_CLIENT_ID_ISSUED_AT_KEY) or 0
    try:
        if (time.time() - float(issued_at)) > PLEX_AUTH_CONTEXT_MAX_AGE:
            return False
    except (TypeError, ValueError):
        return False

    return hmac.compare_digest(str(expected), str(client_id))


def _reject_foreign_client_id():
    """Resposta padrão para um PIN que não pertence a esta sessão."""
    logger.warning(
        "Pedido de verificação de PIN rejeitado: o client_id não corresponde ao "
        f"da sessão (endpoint: {request.endpoint})."
    )
    return jsonify({
        "success": False,
        "message": "auth_denied",
        "error": _("Pedido de autenticação inválido. Recomece o processo de login.")
    }), 403


def _get_pin_status(pin_id, client_id):
    """
    Função auxiliar para verificar o status de um PIN do Plex.
    Centraliza a chamada à API para evitar duplicação de código.
    """
    url = f"{PLEX_API_BASE_URL}/pins/{pin_id}"
    headers = {
        'X-Plex-Client-Identifier': client_id,
        'Accept': 'application/json'
    }
    try:
        response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        return response.json()
    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 404:
            logger.warning(f"PIN {pin_id} não encontrado (provavelmente expirado).")
            return {"error": "expired", "message": _("O pedido de autenticação expirou ou é inválido.")}
        logger.error(f"Erro HTTP ao verificar o PIN {pin_id}: {e}")
        raise e
    except requests.exceptions.RequestException as e:
        logger.error(f"Erro de rede ao verificar o PIN {pin_id}: {e}")
        raise e

def _login_user_session(account, role, redirect_endpoint, from_settings=False, plex_token=None):
    """Helper para DRY na lógica de login e inicialização da sessão Flask."""
    # 🔒 RENOVAÇÃO DA SESSÃO: tudo o que existia na sessão ANTES da autenticação é
    # deitado fora (só o idioma escolhido e o código de indicação pendente
    # sobrevivem, por serem preferências sem valor de segurança). Sem isto, o
    # 'client_id' já usado, o sinalizador 'from_settings' e um eventual token Plex
    # de um fluxo anterior transitavam para a sessão autenticada — e uma sessão
    # preparada por terceiros continuava válida depois do login (fixação de sessão).
    preserved_language = session.get('language')
    pending_referral = session.get('pending_referral_code')
    session.clear()
    if preserved_language:
        session['language'] = preserved_language
    if pending_referral:
        session['pending_referral_code'] = pending_referral

    user_details = {
        'id': str(account.id), 'username': account.username, 'email': account.email,
        'thumb': account.thumb, 'role': role
    }
    user_obj = User(**user_details)
    login_user(user_obj, remember=True)
    session.permanent = True
    session['user_details'] = user_details

    # 🎁 INDIQUE E GANHE: quem chega por um link de indicação tem o código guardado
    # na sessão. A indicação NÃO é registada aqui, e sim no resgate do convite
    # (ver InvitationLifecycle.registrar_indicacao_pendente) — porque o programa premeia
    # trazer utilizadores NOVOS. Se registássemos no login, um utilizador que já
    # tem acesso podia abrir o link de um amigo e gerar-lhe uma recompensa
    # indevida na sua próxima renovação.
    #
    # Limpamos aqui o código pendente para que não fique "preso" na sessão e acabe
    # aplicado por engano a um resgate de convite posterior.
    discarded_ref = session.pop('pending_referral_code', None)
    if discarded_ref:
        logger.info(
            f"Indicação pendente descartada: '{account.username}' entrou por login "
            f"(o programa de indicações aplica-se apenas a novos utilizadores via convite)."
        )

    if from_settings:
        # Nota: 'from_settings' chega como argumento, lido da sessão ANTES da
        # renovação acima — a limpeza da sessão já removeu o sinalizador.
        session['plex_token'] = plex_token
        redirect_url = url_for('main.settings_page', _external=False)
    else:
        redirect_url = url_for(redirect_endpoint, _external=False)
    
    return jsonify({"success": True, "action": "login", "redirect_url": redirect_url})

def _session_matches_configured_admin():
    """
    Confirma que a sessão marcada como 'admin' continua a ser a do administrador
    definido no config.json.

    A comparação usa o ADMIN_USER_ID (o ID Plex, imutável) quando ele já foi
    registado; caso contrário recorre ao ADMIN_USER (username ou email), com a
    mesma normalização usada no login. Se a configuração ainda não tem
    administrador definido — instalação por concluir — não revogamos nada, para
    não trancar o assistente de instalação.
    """
    try:
        config = load_or_create_config()
    except Exception as e:
        # Falha a ler a configuração não deve deslogar toda a gente.
        logger.debug(f"Não foi possível validar o administrador da sessão: {e}")
        return True

    admin_user_id = str(config.get('ADMIN_USER_ID', '') or '').strip()
    admin_user = str(config.get('ADMIN_USER', '') or '').strip().lower()

    if not admin_user_id and not admin_user:
        return True

    if admin_user_id:
        return str(current_user.id or '').strip() == admin_user_id

    identifiers = {
        str(getattr(current_user, 'username', '') or '').strip().lower(),
        str(getattr(current_user, 'email', '') or '').strip().lower(),
    }
    identifiers.discard('')
    return admin_user in identifiers


# --- MIDDLEWARE: Verificação Global de Status ---
@auth_bp.before_app_request
def check_user_active_status():
    """
    Verifica a cada requisição se o utilizador logado ainda está ativo/válido.
    Se o utilizador for removido do banco de dados ou marcado como inativo
    enquanto navega, esta função força o logout imediato.
    """
    if not current_user.is_authenticated:
        return

    # Ignorar rotas de autenticação, estáticos e pagamentos para evitar loops de redirecionamento
    if request.endpoint and (
        'static' in request.endpoint or 
        request.endpoint.startswith('auth.') or
        request.endpoint in ['main.payment_page'] or
        request.endpoint.startswith('payments_api.')
    ):
        return

    if current_user.is_admin():
        # 🔒 O papel 'admin' fica gravado na sessão no momento do login e a sessão
        # dura 30 dias. Sem esta revalidação, quem deixasse de ser o administrador
        # (porque o ADMIN_USER foi alterado nas definições, ou porque o painel foi
        # reconfigurado para outra conta Plex) mantinha acesso total ao painel até
        # a sessão expirar. Aqui confirmamos, a cada pedido, que a sessão continua
        # a corresponder ao administrador definido na configuração.
        if not _session_matches_configured_admin():
            logger.warning(
                f"Sessão de administrador revogada: '{current_user.username}' já não corresponde "
                f"ao administrador configurado."
            )
            logout_user()
            session.clear()

            if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.path.startswith('/api/'):
                return jsonify({"success": False, "message": "unauthorized", "redirect_url": url_for('auth.login')}), 401

            flash(_("As permissões de administrador desta conta foram alteradas. Faça login novamente."), "warning")
            return redirect(url_for('auth.login'))
        return

    try:
        media_user_id = normalize_user_id(current_user.id)
        user_profile = data_manager.get_user_profile(media_user_id)
        is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.path.startswith('/api/')

        # CASO 1: Utilizador foi apagado do banco de dados
        if not user_profile:
            logger.warning(f"Sessão encerrada: Perfil do utilizador '{current_user.username}' (ID: {media_user_id}) não encontrado.")
            logout_user()
            session.clear()
            
            if is_ajax:
                return jsonify({"success": False, "message": "unauthorized", "redirect_url": url_for('auth.login')}), 401
                
            flash(_("Sua conta não foi encontrada ou foi removida."), "error")
            return redirect(url_for('auth.login'))

        # CASO 2: Utilizador ficou inativo (expirou enquanto navegava)
        if user_profile.get('status') == 'inactive':
            logger.info(f"Sessão encerrada: Utilizador '{current_user.username}' está marcado como inativo.")
            logout_user()
            session.clear()
            
            if is_ajax:
                return jsonify({"success": False, "message": "unauthorized", "redirect_url": url_for('auth.login')}), 401
                
            flash(_("Sua assinatura expirou. Por favor, faça login novamente para regularizar o acesso."), "warning")
            return redirect(url_for('auth.login'))

    except ValueError:
        logout_user()
        session.clear()
        return redirect(url_for('auth.login'))
    except Exception as e:
        logger.debug(f"Erro ao verificar status global do utilizador: {e}")

# --- Decorators de Autorização ---
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        safe_log_request_info(force=True) 
        if not current_user.is_authenticated or not current_user.is_admin():
            if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.path.startswith('/api/'):
                return jsonify({"success": False, "message": _("Acesso negado. Requer permissão de administrador.")}), 403
            flash(_("Acesso restrito a administradores."), "error")
            return redirect(url_for(endpoint_inicial_do_utilizador()))
        return f(*args, **kwargs)
    return decorated_function

# --- Rotas de Autenticação ---
@auth_bp.route('/login')
@limiter.limit("10 per minute")
def login():
    safe_log_request_info(force=True)
    # Só o caminho local da conta pode substituir a página inicial após o login.
    account_url = url_for('main.account_page')
    account_return = account_url if request.args.get('next') == account_url else None
    if current_user.is_authenticated:
        return redirect(account_return or url_for('main.index' if current_user.is_admin() else endpoint_inicial_do_utilizador()))

    # 🎁 Mantém o contexto da indicação visível para quem veio de um link de amigo
    # e escolheu "Já tenho acesso" na landing.
    from .main import get_pending_referrer_name
    return render_template('login.html', referrer_name=get_pending_referrer_name(), account_return=account_return)

@auth_bp.route('/logout')
@login_required
def logout():
    safe_log_request_info(force=True)
    logout_user()
    session.clear()
    flash(_("Você foi desconectado com sucesso."), "success")
    return redirect(url_for('auth.login'))

@auth_bp.route('/plex/auth-context', methods=['GET'])
@limiter.limit("15 per minute")
def get_plex_auth_context():
    """Fornece o contexto necessário para o cliente iniciar a autenticação Plex."""
    safe_log_request_info()
    
    if request.args.get('from_settings') == 'true':
        session['from_settings'] = True
        logger.info("Sinalizador 'from_settings' definido na sessão para re-autenticação.")
    else:
        session.pop('from_settings', None)

    try:
        config = load_or_create_config()
        product_name = config.get("APP_TITLE", _(current_app.config.get("DEFAULT_APP_TITLE", "Painel de Gestão Plex")))
        client_id = str(uuid.uuid4())

        # 🔒 Amarra este client_id à sessão. Só o PIN criado com ele poderá ser
        # trocado nas rotas de verificação abaixo.
        _remember_auth_client_id(client_id)

        return jsonify({
            "success": True,
            "product_name": product_name,
            "client_id": client_id
        })
    except Exception as e:
        logger.error(f"Falha ao obter o contexto de autenticação do Plex: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Erro interno ao obter contexto de autenticação."}), 500


# Limites do que se aceita escrever nos campos. Não são regras do servidor de
# média — são o ponto onde o pedido para: sem eles, uma palavra-passe de dez
# megabytes era lida para memória e reenviada ao Jellyfin a cada tentativa.
MAX_UTILIZADOR = 128
MAX_PALAVRA_PASSE = 256


def _texto_para_log(valor, limite=64):
    """Um nome escrito por quem tenta entrar, seguro para ir para o log.

    🛡️ O que vem do formulário chega inteiro ao ficheiro de log: com uma quebra
    de linha lá dentro, quem tenta entrar escreve as linhas que quiser no log
    do painel — inventando entradas que parecem do próprio sistema.
    """
    limpo = ''.join(c for c in str(valor or '') if c.isprintable())
    return limpo[:limite]


@auth_bp.route('/login/credentials', methods=['POST'])
@limiter.limit("10 per minute", override_defaults=False)
def login_with_credentials():
    """Login com utilizador e palavra-passe, para servidores de contas locais.

    🔒 É a única rota do painel onde se podem testar palavras-passe, e tem por
    isso três travões independentes:

    1. 10 por minuto por ENDEREÇO (o Flask-Limiter, acima);
    2. um travão por CONTA e outro, mais largo, por endereço
       (`utils/tentativas_de_login.py`) — porque o primeiro conta por IP e
       quem ataca uma conta concreta tinha as dez por minuto todas para ela;
    3. um limite ao TAMANHO do que se aceita, antes de tocar na rede.

    As credenciais NÃO passam por aqui para lado nenhum além do servidor de
    média: o painel não as guarda, nem guarda o token de sessão que o servidor
    devolve — fala com ele pela chave de API do administrador.
    """
    if media_server.capabilities.login_delegado:
        # Num servidor que delega a autenticação (o Plex), aceitar credenciais
        # aqui seria pedir a palavra-passe da conta plex.tv a quem entra — que é
        # exatamente o que o fluxo de PIN existe para evitar.
        return jsonify({
            "success": False,
            "message": _("Este servidor usa autenticação externa. Entre pelo botão do servidor."),
        }), 400

    safe_log_request_info()

    dados = request.get_json(silent=True) or {}
    username = (dados.get('username') or '').strip()
    password = dados.get('password') or ''

    if not username or not password:
        return jsonify({"success": False, "message": _("Informe o usuário e a senha.")}), 400

    # ⚠️ Antes de qualquer outra coisa: recusar o que é grande de mais em vez de
    # o mandar para o servidor de média.
    if len(username) > MAX_UTILIZADOR or len(password) > MAX_PALAVRA_PASSE:
        logger.warning("Tentativa de login recusada: credenciais acima do tamanho aceite.")
        return jsonify({"success": False, "message": _("Usuário ou senha incorretos.")}), 401

    endereco = get_remote_address()

    if espera := tentativas_de_login.segundos_de_espera(username, endereco):
        minutos = max(1, round(espera / 60))
        logger.warning(
            f"Tentativas de login bloqueadas para '{_texto_para_log(username)}' "
            f"(faltam {espera}s)."
        )
        return jsonify({
            "success": False,
            "message": _("Demasiadas tentativas falhadas. Tente de novo daqui a %(minutos)d minuto(s).",
                         minutos=minutos),
        }), 429

    conta = media_server.authenticate(username, password)
    if conta is None:
        # A mesma mensagem para utilizador inexistente e palavra-passe errada:
        # distinguir os dois casos diz a quem tenta adivinhar quais as contas
        # que existem neste servidor. Pela mesma razão, a falha é CONTADA
        # mesmo quando o nome não existe.
        tentativas_de_login.registar_falha(username, endereco)
        logger.warning(f"Tentativa de login falhada para '{_texto_para_log(username)}'.")
        return jsonify({"success": False, "message": _("Usuário ou senha incorretos.")}), 401

    tentativas_de_login.registar_sucesso(username, endereco)
    logger.info(f"Login bem-sucedido de '{_texto_para_log(conta.username)}'.")
    return _autorizar_e_iniciar_sessao(conta, load_or_create_config())


def _garantir_perfil_do_administrador(account):
    """Cria o perfil local do administrador, se ainda não existir.

    O administrador nunca teve perfil: o login dele devolve antes da parte que
    os cria, e `_sync_plex_and_local_profiles` salta-o de propósito (no Plex
    ele nem aparece na lista de amigos). Isso deixou de servir quando ele
    passou a contar nas estatísticas: o XP precisa de onde ficar guardado, e o
    perfil acabava por ser criado a meio de uma sincronização — com o nome em
    falta, que a tabela não aceita.

    Criá-lo AQUI é criá-lo inteiro, no único momento em que se sabe o nome, o
    email e que servidor é. Não se atualiza um perfil que já exista: o que lá
    está foi escolhido na "Minha Conta", e um login não é sítio para o desfazer.
    """
    media_user_id = normalize_user_id(account.id)
    if not media_user_id:
        return

    try:
        if data_manager.get_user_profile(media_user_id):
            return

        data_manager.set_user_profile(media_user_id, {
            'username': account.username,
            'email': getattr(account, 'email', None),
            'status': 'active',
        })
        logger.info(f"Perfil local do administrador '{account.username}' criado.")
    except Exception as e:
        # Um perfil em falta não pode impedir o dono de entrar no painel.
        logger.warning(f"Não foi possível criar o perfil do administrador: {e}")


def _autorizar_e_iniciar_sessao(account, config, plex_token=None):
    """Decide o que fazer com uma conta já autenticada, seja qual for o servidor.

    Recebe uma conta com `id`, `username`, `email` e `thumb` — a do plexapi ou um
    `OwnerAccount` do backend — e resolve o resto: é o administrador? tem acesso
    ao servidor? o perfil local existe e está ativo? é preciso mandá-lo pagar?

    Está separado da AUTENTICAÇÃO de propósito: o que muda entre servidores é
    apenas como se prova a identidade (PIN do plex.tv, palavra-passe do
    Jellyfin). Tudo o que vem a seguir é igual, e duplicá-lo por backend era a
    forma garantida de as duas cópias divergirem.
    """
    # Verificação robusta de administrador (Username ou Email ignorando cases)
    admin_username = str(config.get('ADMIN_USER', '')).strip().lower()
    nome_conta = str(account.username).strip().lower()
    email_conta = str(account.email or '').strip().lower()
    
    is_admin_login = admin_username != "" and admin_username in (nome_conta, email_conta)

    # 1. Login do Administrador
    if is_admin_login:
        # 🛡️ Grava o ID Plex do administrador na configuração. Isto permite que
        # tarefas automáticas (ex: 'removal_job') o identifiquem por ID — um
        # critério imune a mudanças de username/email e que funciona mesmo
        # quando o Plex não devolve dados do utilizador (o dono do servidor não
        # aparece na lista de amigos). Só grava quando o valor muda, para não
        # escrever no disco a cada login.
        try:
            if str(config.get('ADMIN_USER_ID', '') or '') != str(account.id):
                config['ADMIN_USER_ID'] = str(account.id)
                save_app_config(config)
                logger.info(f"ID do administrador ({account.id}) registado na configuração.")
        except Exception as e:
            logger.warning(f"Não foi possível registar o ADMIN_USER_ID: {e}")

        _garantir_perfil_do_administrador(account)

        return _login_user_session(
            account, 'admin', 'main.index', 
            from_settings=session.get('from_settings'), plex_token=plex_token
        )
    
    # --- LÓGICA DE LOGIN PARA UTILIZADORES NORMAIS ---
    from ..services.media_server.listagem import FalhaListagem
    try:
        utilizadores_do_servidor = media_server.get_all_users()
    except FalhaListagem:
        return jsonify(success=False, message="auth_denied", error=_("Servidor indisponível. Tente novamente.")), 503
    user_profile = data_manager.get_user_profile(normalize_user_id(account.id))
    
    # Sincronização Local
    if user_profile:
        updates = {}
        if user_profile.get('username') != account.username:
            logger.info(f"Sincronização: Username alterado de '{user_profile.get('username')}' para '{account.username}'.")
            updates['username'] = account.username
        
        if account.email and user_profile.get('email') != account.email:
            logger.info(f"Sincronização: Email alterado de '{user_profile.get('email')}' para '{account.email}'.")
            updates['email'] = account.email
        
        if updates:
            data_manager.set_user_profile(normalize_user_id(account.id), updates)
            user_profile.update(updates)
    else:
        # 🔒 O email é um identificador muito mais estável do que o username: o
        # Plex permite libertar e reutilizar usernames, por isso procurar
        # primeiro pelo email evita entregar o perfil (e a subscrição) de um
        # antigo utilizador a quem simplesmente adotou o username dele.
        user_profile = data_manager.get_user_profile_by_email(account.email)
        if not user_profile:
            user_profile = data_manager.get_user_profile_by_username(account.username)

    tem_acesso_ao_servidor = False
    if utilizadores_do_servidor:
        account_id = str(account.id)
        for u in utilizadores_do_servidor:
            id_no_servidor = u.get('id')
            if id_no_servidor is not None and str(id_no_servidor) != '':
                # O ID do Plex é imutável: quando existe, é o único critério.
                if str(id_no_servidor) == account_id:
                    tem_acesso_ao_servidor = True
                    break
                continue

            # Só entradas SEM ID recorrem ao username (comparado sem distinção
            # de maiúsculas). Antes, o username era aceite mesmo quando o ID
            # existia e era diferente — o que permitia a quem registasse um
            # username libertado por outro utilizador entrar no lugar dele.
            if str(u.get('username') or '').strip().lower() == str(account.username or '').strip().lower():
                tem_acesso_ao_servidor = True
                break

    if tem_acesso_ao_servidor:
        if not user_profile:
            logger.info(f"Novo utilizador detetado '{account.username}' (ID: {account.id}). Criando perfil local.")
            new_profile = {
                'media_user_id': normalize_user_id(account.id),
                'username': account.username,
                'email': account.email,
                'status': 'active',
                'payment_token': secrets.token_urlsafe(16),
                'created_at': datetime.now(timezone.utc).isoformat(),
                'libraries': '[]'
            }
            data_manager.set_user_profile(normalize_user_id(account.id), new_profile)
            user_profile = new_profile

        if same_user(user_profile.get('media_user_id'), account.id):
            confirmar_retorno(media_server, data_manager, user_profile)

        return _login_user_session(account, 'user', endpoint_inicial_do_utilizador())
    else:
        if not user_profile:
            error_msg = _("Acesso negado. O usuário %(username)s não tem acesso a este servidor.", username=account.username)
            return jsonify({"success": False, "message": "auth_denied", "error": error_msg})

        if user_profile.get('status') == 'inactive':
            logger.info(f"Tentativa de login do utilizador inativo '{account.username}'. A redirecionar para pagamento.")
            
            # Garante que o token de pagamento existe
            if not user_profile.get('payment_token'):
                user_profile['payment_token'] = secrets.token_urlsafe(16)
                data_manager.set_user_profile(user_profile['media_user_id'], {'payment_token': user_profile['payment_token']})
            
            flash(_("Sua conta está inativa. Por favor, efetue o pagamento para reativar seu acesso."), "info")
            reactivation_url = url_for('main.payment_page', token=user_profile.get('payment_token'), _external=False)
            return jsonify({"success": True, "action": "reactivate", "redirect_url": reactivation_url})
        
        if user_profile.get('status') == 'active':
            latest_payment = data_manager.get_latest_completed_payment(user_profile['media_user_id'])
            is_recently_paid = False
            if latest_payment and latest_payment.get('created_at'):
                try:
                    payment_time_utc = datetime.fromisoformat(latest_payment['created_at'])
                    if payment_time_utc.tzinfo is None:
                        payment_time_utc = payment_time_utc.replace(tzinfo=timezone.utc)
                        
                    if (datetime.now(timezone.utc) - payment_time_utc) < timedelta(minutes=15):
                        is_recently_paid = True
                except (ValueError, TypeError):
                    pass
            
            if is_recently_paid:
                logger.info(f"Utilizador '{account.username}' tem pagamento recente, mas acesso ao Plex pendente. Permitindo login.")
                return _login_user_session(account, 'user', endpoint_inicial_do_utilizador())
            else:
                logger.warning(f"Utilizador '{account.username}' em estado inconsistente. A forçar reativação.")
                
                if not user_profile.get('payment_token'):
                    user_profile['payment_token'] = secrets.token_urlsafe(16)
                    data_manager.set_user_profile(user_profile['media_user_id'], {'payment_token': user_profile['payment_token']})
                    
                flash(_("Sua conta está num estado inconsistente. Por favor, efetue o pagamento para garantir seu acesso."), "warning")
                reactivation_url = url_for('main.payment_page', token=user_profile.get('payment_token'), _external=False)
                return jsonify({"success": True, "action": "reactivate", "redirect_url": reactivation_url})

    error_msg = _("Acesso negado. O usuário %(username)s não tem acesso a este servidor.", username=account.username)
    return jsonify({"success": False, "message": "auth_denied", "error": error_msg})


@auth_bp.route('/plex/check-pin/<string:client_id>/<int:pin_id>', methods=['GET'])
@limiter.limit("60 per minute")
def check_plex_pin(client_id, pin_id):
    safe_log_request_info(identifier=f"check_pin_{pin_id}")

    if not _client_id_belongs_to_session(client_id):
        return _reject_foreign_client_id()

    try:
        data = _get_pin_status(pin_id, client_id)

        if data.get("error"):
            return jsonify({"success": False, "message": "auth_denied", "error": data["message"]})

        if not data.get('authToken'):
            return jsonify({"success": False, "message": "pending"})

        plex_token = data['authToken']
        account = MyPlexAccount(token=plex_token)
        config = load_or_create_config()

        if not is_configured():
            session['plex_token'] = plex_token
            session['plex_username'] = account.username
            redirect_url = url_for('main.setup', _external=False)
            return jsonify({"success": True, "redirect_url": redirect_url})
        
        return _autorizar_e_iniciar_sessao(account, config, plex_token=plex_token)

    except Exception as e:
        logger.error(f"Erro ao verificar o PIN {pin_id} do Plex: {e}", exc_info=True)
        return jsonify({"success": False, "message": "error", "error": "Falha ao verificar autenticação."}), 500

@auth_bp.route('/plex/check-pin-for-token/<string:client_id>/<int:pin_id>', methods=['GET'])
@limiter.limit("60 per minute")
def check_plex_pin_for_token(client_id, pin_id):
    safe_log_request_info(identifier=f"check_pin_token_{pin_id}")

    if not _client_id_belongs_to_session(client_id):
        return _reject_foreign_client_id()

    try:
        data = _get_pin_status(pin_id, client_id)

        if data.get("error"):
            return jsonify({"success": False, "message": "auth_denied", "error": data["message"]})

        if data.get('authToken'):
            return jsonify({"success": True, "token": data['authToken']})

        return jsonify({"success": False, "message": "pending"})

    except Exception as e:
        logger.error(f"Erro ao verificar o PIN {pin_id} para token: {e}", exc_info=True)
        return jsonify({"success": False, "message": "error", "error": "Erro inesperado ao verificar o PIN."}), 500

@auth_bp.route('/plex/redirect-to-auth')
@limiter.limit("20 per minute")
def redirect_to_auth():
    """
    Renderiza uma página intermediária que irá gerar o PIN e redirecionar para a autenticação do Plex.
    """
    from_settings = request.args.get('from_settings') == 'true' and current_user.is_authenticated and current_user.is_admin()
    context_url = url_for('auth.get_plex_auth_context', from_settings='true' if from_settings else None)
    return render_template('plex_redirect.html', get_plex_auth_context_url=context_url)


# ==========================================
# ESQUECI A PALAVRA-PASSE
# ==========================================
#
# ⚠️ Só existe onde as contas são LOCAIS: num painel Plex a palavra-passe vive
# no plex.tv e o painel não tem nada que a repor. A regra de negócio toda vive
# em `services/password_reset.py`; aqui ficam a porta HTTP e os travões.

MIN_PALAVRA_PASSE = 6


@auth_bp.route('/password/forgot', methods=['POST'])
@limiter.limit("5 per minute", override_defaults=False)
def pedir_reposicao_de_palavra_passe():
    """Envia o link de reposição pelos contactos que a pessoa registou.

    🛡️ **Responde sempre o mesmo.** Exista a conta ou não, tenha contacto ou
    não, a resposta é "se existir uma conta, enviámos o link". Dizer
    "utilizador não encontrado" fazia desta rota um oráculo que revela quais as
    contas que existem neste servidor — o oposto da mensagem única do login.
    """
    if not servidor_repoe_palavras_passe(media_server):
        return jsonify({
            "success": False,
            "message": _("Este servidor usa autenticação externa: a senha é gerenciada lá."),
        }), 400

    safe_log_request_info()

    dados = request.get_json(silent=True) or {}
    identificador = (dados.get('identifier') or '').strip()

    # A mesma resposta também para um pedido vazio ou absurdo: o que sai daqui
    # não pode depender do que entrou.
    if identificador and len(identificador) <= MAX_UTILIZADOR:
        pedir_reposicao(identificador, data_manager, media_server,
                        media_server.notifier_manager)

    return jsonify({
        "success": True,
        "message": _("Se existir uma conta com esses dados, enviamos o link para os contatos cadastrados."),
    })


@auth_bp.route('/password/reset', methods=['POST'])
@limiter.limit("10 per minute", override_defaults=False)
def repor_palavra_passe():
    """Grava a palavra-passe nova, para quem chegou com um link válido."""
    if not servidor_repoe_palavras_passe(media_server):
        return jsonify({
            "success": False,
            "message": _("Este servidor usa autenticação externa: a senha é gerenciada lá."),
        }), 400

    dados = request.get_json(silent=True) or {}
    token = (dados.get('token') or '').strip()
    nova = dados.get('password') or ''

    if not token:
        return jsonify({"success": False, "message": _("Este link não é válido.")}), 400

    if len(nova) < MIN_PALAVRA_PASSE:
        return jsonify({
            "success": False,
            "message": _("A senha precisa ter pelo menos %(minimo)d caracteres.", minimo=MIN_PALAVRA_PASSE),
        }), 400

    # O mesmo limite do login: é o ponto onde o pedido para, antes da rede.
    if len(nova) > MAX_PALAVRA_PASSE:
        return jsonify({"success": False, "message": _("A senha é longa demais.")}), 400

    sucesso, mensagem = aplicar_reposicao(token, nova, data_manager, media_server)
    return jsonify({"success": sucesso, "message": mensagem}), (200 if sucesso else 400)
