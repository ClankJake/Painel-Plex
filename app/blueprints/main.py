# app/blueprints/main.py

import logging
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from flask import Blueprint, current_app, render_template, redirect, url_for, flash, request, session
from flask_login import login_required, current_user
from flask_babel import get_locale, gettext as _
from tzlocal import get_localzone

from ..services.referral_manager import normalizar_codigo
from ..models import TelegramVinculo, UserProfile, agora_utc
from .auth import admin_required  # Otimizado: Importação direta do módulo irmão auth.py
from ..config import is_configured, load_or_create_config
from .. import extensions
from ..utils.log_sanitizer import mask_token
from ..utils.periodo_de_teste import estado_do_teste, fim_do_teste

main_bp = Blueprint('main', __name__)
logger = logging.getLogger(__name__)

@main_bp.route('/')
@login_required
def index():
    """
    Página inicial (Dashboard).
    Redireciona para a página da conta se for um utilizador comum, 
    ou mostra o painel de administração se for um Admin.
    """
    if not current_user.is_admin():
        return redirect(url_for('main.account_page'))
        
    return render_template('index.html')

@main_bp.route('/users')
@login_required
@admin_required
def users_page():
    """Página de gestão de utilizadores (Exclusivo Admin).

    🐛 CORREÇÃO: o JavaScript da página já procurava `data-app-base-url` para
    montar os links de convite e de pagamento, mas o atributo nunca era
    renderizado. O resultado era que o administrador copiava sempre links com o
    endereço por onde estava a navegar (por exemplo `http://192.168.1.10:5000`),
    inutilizáveis fora da rede local. A `APP_BASE_URL` é lida da configuração em
    cada pedido porque pode ser alterada nas Definições sem reiniciar a app.
    """
    app_base_url = (load_or_create_config().get("APP_BASE_URL") or "").strip()
    return render_template('users.html', app_base_url=app_base_url)

def get_pending_referrer_name():
    """
    Devolve o nome de quem indicou, se houver um código de indicação pendente na
    sessão. Serve para dar continuidade visual ao fluxo "Indique e Ganhe": depois
    da landing, o utilizador continua a ver de onde veio no convite e no login.

    IMPORTANTE: apenas LÊ a sessão (não faz 'pop'). O código só deve ser consumido
    no momento em que a indicação é efetivamente registada, durante o resgate do
    convite. Se o consumíssemos aqui, uma simples passagem pela página de login
    faria a indicação perder-se.

    Falha sempre em silêncio: um erro aqui é puramente cosmético e nunca pode
    impedir alguém de entrar ou de resgatar um convite.
    """
    try:
        code = session.get('pending_referral_code')
        if not code:
            return None
        if not load_or_create_config().get("REFERRAL_ENABLED", False):
            return None
        referrer = extensions.data_manager.get_user_profile_by_referral_code(code)
        return referrer.get('username') if referrer else None
    except Exception as e:
        logger.debug(f"Não foi possível obter o nome de quem indicou: {e}")
        return None


@main_bp.route('/invite/<string:code>')
def claim_invite_page(code):
    """
    Página pública para um novo utilizador resgatar um código de convite.
    """
    from .api.invites import _resgate_da_sessao
    from ..services.telegram_vinculo import consultar
    marca = _resgate_da_sessao()
    estado = None
    if (marca and marca.get('convite_hash') == sha256(code.encode()).hexdigest()
            and load_or_create_config().get('TELEGRAM_ENABLED')):
        atual, _, _ = consultar(marca['media_user_id'], marca['autorizacao_telegram'])
        if atual in ('pendente', 'aprovar', 'vinculado', 'cancelado', 'expirado', 'recusado', 'conflito'):
            estado = atual
    return render_template('invite.html', invite_code=code, referrer_name=get_pending_referrer_name(),
                           telegram_estado=estado)

@main_bp.route('/r/<string:ref_code>')
@extensions.limiter.limit("60 per hour", override_defaults=False, deduct_when=lambda response: response.status_code == 404)
def referral_landing(ref_code):
    """
    Página de entrada de um link de indicação ("Indique e Ganhe").

    🐛 CORREÇÃO DE FLUXO: antes esta rota encaminhava diretamente para o login — o
    que não funcionava para o público-alvo. Quem chega por um link de indicação é,
    normalmente, alguém que AINDA NÃO tem acesso ao servidor Plex, e o login só
    aceita quem já é amigo do servidor ("Acesso negado..."). O caminho correto para
    entrar de novo é resgatar um convite.

    Agora mostramos um ecrã intermédio com os dois caminhos possíveis:
      • Sou novo  -> resgatar o convite padrão configurado pelo administrador;
      • Já tenho acesso -> login normal (a indicação não se aplica, mas o link
        deixa de parecer avariado para quem já é utilizador).
    """
    config = load_or_create_config()
    if not config.get("REFERRAL_ENABLED", False):
        return redirect(url_for('main.index'))

    ref_code = normalizar_codigo(ref_code)

    # Valida o código antes de mostrar o que quer que seja: um código inválido não
    # deve levar ninguém a criar expectativas de recompensa.
    referrer = extensions.data_manager.get_user_profile_by_referral_code(ref_code) if ref_code else None
    if not referrer:
        session.pop('pending_referral_code', None)
        return render_template(
            'referral_landing.html',
            error=_("Este link de indicação não é válido ou expirou."),
            referrer_name=None, invite_code=None, ref_code=ref_code
        ), 404

    # Guarda na sessão: o fluxo de login/convite do Plex passa por redirecionamentos
    # externos, que fariam perder qualquer parâmetro na URL.
    session['pending_referral_code'] = ref_code
    logger.info(f"Visitante chegou pelo link de indicação de '{referrer.get('username')}'.")

    # Convite padrão definido pelo administrador. Sem ele, não há como dar acesso a
    # alguém novo — mostramos uma mensagem clara em vez de um erro confuso.
    invite_code = str(config.get("REFERRAL_DEFAULT_INVITE_CODE", "") or "").strip()
    invite_available = False
    if invite_code:
        invitation, _motivo = extensions.media_server.invites.get_invitation_by_code(invite_code)
        invite_available = bool(invitation and not any(
            invitation.get(campo) for campo in ('telegram_id', 'discord_id', 'whatsapp_numero', 'origem_autoatendimento')
        ))
        if not invite_available:
            logger.warning(
                "O convite padrão de indicações está indisponível. "
                f"Verifique as Configurações -> Gamificação -> Indique e Ganhe."
            )

    return render_template(
        'referral_landing.html',
        error=None,
        referrer_name=referrer.get('username'),
        invite_code=invite_code if invite_available else None,
        ref_code=ref_code
    )

def _tem_estatisticas() -> bool:
    """As estatísticas vêm do Tautulli, que só fala com o Plex — e só quando
    está configurado.

    Esconder as ligações no menu não chega: um marcador nos favoritos, ou o
    endereço escrito à mão, davam uma página vazia sem explicação.
    """
    from ..utils.estatisticas import estatisticas_disponiveis

    return estatisticas_disponiveis()


@main_bp.route('/statistics')
@login_required
def statistics_page():
    """Página de estatísticas de consumo do utilizador e globais."""
    if not _tem_estatisticas():
        return redirect(url_for('main.account_page'))
    settings = load_or_create_config()
    return render_template('statistics.html', xp_enabled=settings.get('XP_ENABLED', True),
                           achievements_enabled=settings.get('ACHIEVEMENT_ENABLED', True))

@main_bp.route('/wrapped')
@login_required
def wrapped_page():
    """Página de retrospectiva anual estilo 'Plex Wrapped'."""
    if not _tem_estatisticas():
        return redirect(url_for('main.account_page'))
    return render_template('wrapped.html', now_year=datetime.now(timezone.utc).year)

@main_bp.route('/financial')
@login_required
@admin_required
def financial_page():
    """Página de dashboard financeiro e pagamentos (Exclusivo Admin)."""
    return render_template('financial.html')

@main_bp.route('/setup')
def setup():
    """
    Página de configuração inicial da aplicação.
    Protege contra reconfiguração acidental bloqueando o acesso após configurado.
    """
    if is_configured():
        # PROTEÇÃO CRÍTICA: O parâmetro 'force' só funciona se for um Admin autenticado.
        # Evita que qualquer utilizador externo tente reconfigurar a aplicação acedendo a /setup?force=true
        if request.args.get('force') == 'true' and current_user.is_authenticated and current_user.is_admin():
            pass
        else:
            return redirect(url_for('auth.login'))

    # Lê a configuração do disco (e não `current_app.config`, que é uma cópia feita
    # no arranque) para que uma reconfiguração via '?force=true' mostre sempre os
    # valores realmente em vigor nos campos do último passo.
    return render_template('setup.html', config=load_or_create_config(), get_locale=get_locale)

@main_bp.route('/settings')
@login_required
@admin_required
def settings_page():
    """Página de configurações do sistema (Exclusivo Admin)."""
    from ..services.telegram_autoatendimento import MENSAGENS, VARIAVEL
    from ..services.whatsapp_autoatendimento import MENSAGENS as mensagens_whatsapp
    # Um módulo antigo pode ignorar uma chave nova mesmo depois de o HTML já exibi-la.
    importacoes = {}
    for modulo in ('config', 'ui', 'handlers', 'changes', 'navigation', 'gamification', 'achievements', 'api'):
        caminho = f'js/settings_modules/{modulo}.js'
        versao = sha256(Path(current_app.static_folder, caminho).read_bytes()).hexdigest()[:16]
        importacoes[url_for('static', filename=caminho)] = url_for('static', filename=caminho, v=versao)
    from ..services.xp.missions import labels
    from ..xp_settings import VARIABLES
    from ..services.achievements.definitions import definitions
    from ..services.achievements.settings import limits
    catalog = definitions({}, include_disabled=True)
    return render_template('settings.html', achievement_catalog=catalog, achievement_limits=limits(catalog),
                           xp_missions=labels(), xp_variables=VARIABLES, mensagens_bot=MENSAGENS, mensagens_whatsapp=mensagens_whatsapp,
                           variaveis_bot=VARIAVEL.findall, importacoes=importacoes)

@main_bp.route('/account')
@login_required
def account_page():
    """Página de gestão da conta, onde o utilizador logado vê o seu status."""
    settings = load_or_create_config()
    from ..services.telegram_vinculo import revisao, situacao
    mostrar = settings.get('TELEGRAM_ENABLED') and not current_user.is_admin()
    perfil = extensions.db.session.get(UserProfile, current_user.id) if mostrar else None
    vinculo = extensions.db.session.get(TelegramVinculo, current_user.id) if mostrar else None
    return render_template('account.html', xp_enabled=settings.get('XP_ENABLED', True),
                           telegram_revisao=revisao(current_user.id, perfil and perfil.telegram_user, vinculo) if mostrar else None,
                           telegram_estado=situacao(perfil, vinculo) if mostrar else None)

@main_bp.route('/password/forgot')
def password_forgot_page():
    """Onde se pede o link para repor a palavra-passe.

    ⚠️ Não existe num painel cuja autenticação é delegada (o Plex): lá a
    palavra-passe vive no plex.tv e o painel não tem nada que a repor. Uma
    capacidade em falta ESCONDE a funcionalidade — e um marcador nos favoritos
    tem de dar um redirecionamento, não uma página vazia.
    """
    from ..services.password_reset import servidor_repoe_palavras_passe

    if not servidor_repoe_palavras_passe(extensions.media_server):
        return redirect(url_for('auth.login'))

    return render_template('password_forgot.html')


@main_bp.route('/password/reset/<string:token>')
def password_reset_page(token):
    """O formulário da palavra-passe nova, aberto a partir do link.

    O token é validado ANTES de se mostrar o formulário: escrever duas vezes uma
    palavra-passe para só depois ouvir "o link expirou" é trabalho deitado fora.
    """
    from ..services.password_reset import servidor_repoe_palavras_passe

    if not servidor_repoe_palavras_passe(extensions.media_server):
        return redirect(url_for('auth.login'))

    media_user_id, motivo = extensions.data_manager.ler_pedido_de_reposicao(token)

    if not media_user_id:
        logger.info(f"Link de reposição recusado ({motivo}).")
        return render_template('password_forgot.html', link_invalido=motivo), 400

    return render_template('password_reset.html', token=token)


@main_bp.route('/pay/<string:token>')
def payment_page(token):
    """
    Página de pagamento PÚBLICA (não exige login).
    Acede através do token único e seguro enviado por notificação (Telegram/Discord/Email).
    """
    config = load_or_create_config()
    # 🛡️ Pela porta única: é ela que verifica a VALIDADE do token, além de o
    # encontrar. Um `filter_by(payment_token=...)` à mão continuava a aceitar
    # um link de há dois anos.
    profile = extensions.data_manager.perfil_por_payment_token(token)

    if not profile:
        logger.warning(f"Tentativa de acesso com token de pagamento inválido ou expirado: {mask_token(token)}")
        return render_template('payment_unavailable.html', 
                               reason_title=_("Link de Pagamento Inválido"),
                               reason_message=_("O link que você tentou acessar não é válido ou já expirou. Por favor, solicite um novo link ao administrador.")), 404

    username = profile.username
    is_reactivation = (profile.status == 'inactive')

    # 🐛 **A quem estava em TESTE, a página dizia "Acesso Ativo".** Quem está em
    # teste não tem `expiration_date` — só `trial_end_date` —, por isso caía no
    # ramo que existe para um assinante em dia: uma etiqueta verde a dizer que
    # está tudo bem, sem data nenhuma por baixo (a linha do vencimento é
    # preenchida a partir de um campo que ali é sempre vazio), numa página cujo
    # único botão é o de pagar. Era o oposto do que a pessoa foi lá fazer.
    teste = estado_do_teste(profile)
    fim_do_periodo_de_teste = None
    if teste:
        fim = fim_do_teste(profile)
        if fim:
            # ⚠️ No fuso do PAINEL e com a HORA: um teste mede-se em horas, e
            # "termina em 20/09/2026" não diz a quem lê quando fica sem acesso.
            fim_do_periodo_de_teste = fim.astimezone(get_localzone()).strftime('%d/%m/%Y às %H:%M')

    logger.info(f"Página de pagamento pública acedida para o perfil '{username}' (Status: {profile.status}).")

    if not is_reactivation and profile.expiration_date:
        try:
            # Lida de forma segura com datas Naive (Sem TZ) vs Aware (Com TZ) guardadas na base de dados
            exp_dt = datetime.fromisoformat(profile.expiration_date)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                
            exp_date = exp_dt.astimezone(timezone.utc).date()
            today = datetime.now(timezone.utc).date()
            
            days_left = (exp_date - today).days
            renewal_window = int(config.get("DAYS_TO_NOTIFY_EXPIRATION", 7))
            grace_period = int(config.get("PAYMENT_LINK_GRACE_PERIOD_DAYS", 7))

            # 1. Proteção: Bloqueia a renovação se ainda faltar muito tempo para expirar
            if days_left > renewal_window:
                message = _("Sua assinatura vence em %(days)d dias. A renovação só estará disponível quando faltarem %(window)d dias (ou menos) para o vencimento.", days=days_left, window=renewal_window)

                # 🔁 Em vez de deixar o utilizador num beco sem saída, oferecemos um
                # caminho: na área de conta ele pode antecipar o pagamento, mudar de
                # plano ou consultar o histórico.
                #
                # Se já estiver autenticado como o próprio dono do link, vai direto
                # para a conta. Caso contrário passa pelo login com 'next', para
                # regressar automaticamente ao sítio certo depois de entrar — sem
                # isso, aterraria no dashboard e teria de procurar sozinho.
                if current_user.is_authenticated and current_user.username == username:
                    action_url = url_for('main.account_page')
                    action_hint = None
                else:
                    action_url = url_for('auth.login', next=url_for('main.account_page'))
                    # ⚠️ A marca estava escrita à mão: num painel Jellyfin era a
                    # marca errada a aparecer a quem vai pagar. E "Vai ser-lhe
                    # pedido" é português europeu — o teste de vocabulário não
                    # apanha a ênclise, mas quem lê apanha.
                    action_hint = _(
                        "Você vai precisar entrar com a sua conta %(server_name)s.",
                        # ⚠️ No BACKEND o atributo é `SHORT_NAME`; `short_name` só
                        # existe no contexto dos templates (ver `create_app`).
                        server_name=getattr(extensions.media_server, 'SHORT_NAME', 'Plex'),
                    )

                return render_template('payment_unavailable.html',
                                       reason_title=_("Renovação Indisponível no Momento"),
                                       reason_message=message,
                                       action_url=action_url,
                                       action_label=_("Ir para a Minha Conta"),
                                       action_hint=action_hint)

            # 2. Proteção: Bloqueia o link se já passou demasiado tempo desde a expiração (Período de Carência)
            days_expired = -days_left
            if days_expired > grace_period:
                flash(_("Sua assinatura expirou há muito tempo e este link foi desativado. Por favor, faça login para ver as opções atuais na sua conta."), "warning")
                
                # Se for o próprio utilizador logado a aceder, encaminha para a conta dele
                if current_user.is_authenticated and current_user.username == username:
                    return redirect(url_for('main.account_page'))
                # Se for um acesso exterior anónimo, manda para o login primeiro
                else:
                    return redirect(url_for('auth.login', next=url_for('main.account_page')))
                    
        except (ValueError, TypeError) as e:
             logger.error(f"Erro ao processar cálculos de datas de expiração no portal de pagamentos para '{username}': {e}")

    return render_template('payment_public.html', token=token, username=username,
                           is_reactivation=is_reactivation, teste=teste,
                           fim_do_periodo_de_teste=fim_do_periodo_de_teste,
                           current_year=agora_utc().year)
