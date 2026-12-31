# app/scheduler.py

import logging
import time
import os
import pytz
from datetime import datetime, timedelta, timezone
from functools import wraps
from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_ERROR, EVENT_JOB_MISSED, EVENT_JOB_MAX_INSTANCES
from apscheduler.triggers.cron import CronTrigger
from tzlocal import get_localzone_name
from app.extensions import db

try:
    import fcntl
except ImportError:
    fcntl = None

from .config import load_or_create_config, CONFIG_DIR
from .locks import single_instance_job, trava_por_chave
from .services.stats_manager import VALIDADE_DO_INDICE
from .utils.identity import same_user

logger = logging.getLogger(__name__)

# ⚡ De quanto em quanto tempo o índice de recomendações é reconstruído fora do
# pedido. Tem de ser MENOS do que a validade dele, ou fica sempre uma janela em
# que quem abre a página é o primeiro a pedi-lo — que é o problema que a tarefa
# existe para não haver.
VALIDADE_DO_INDICE_EM_MINUTOS = VALIDADE_DO_INDICE // 60
AQUECIMENTO_DAS_RECOMENDACOES_EM_MINUTOS = 25

# Reduzido de 10s para 5s para evitar Thread Starvation no pool do APScheduler
MAX_RETRIES = 3
RETRY_DELAY = 5 

_app = None

def set_app_for_jobs(app):
    global _app
    _app = app

def _execute_with_retry(action, description):
    """Executa uma ação com múltiplas tentativas em caso de erro na base de dados/rede."""
    for attempt in range(MAX_RETRIES):
        try:
            action()
            return True
        except Exception as e:
            logger.warning(
                f"Tentativa {attempt + 1}/{MAX_RETRIES} falhou para '{description}'. Erro: {e}. "
                f"Tentando novamente em {RETRY_DELAY}s..."
            )
            if attempt < MAX_RETRIES - 1:
                time.sleep(RETRY_DELAY)
    logger.error(f"Todas as {MAX_RETRIES} tentativas falharam para '{description}'. A tarefa irá desistir.")
    return False

def get_app_timezone():
    """Lê o fuso horário (TZ) forçado no docker-compose de forma segura."""
    tz_env = os.environ.get('TZ')
    if tz_env:
        try:
            return pytz.timezone(tz_env).zone
        except pytz.UnknownTimeZoneError:
            logger.warning(f"A variável TZ='{tz_env}' do Docker é inválida. Tentando detectar o fuso automaticamente.")
    try: 
        return get_localzone_name()
    except Exception: 
        return 'UTC'

# ==========================================
# DEFINIÇÃO DAS TAREFAS (BACKGROUND JOBS)
# ==========================================

@single_instance_job('recuperar_pix')
def recuperar_pix():
    from .blueprints.api.payments import _run_payment_processing_in_thread, recuperar_efeito
    from .services import pendencias
    with _app.test_request_context('/'):
        for tipo in ('pix_token', 'pix_indicacoes', 'telas'):
            for alvo in pendencias.pendentes(tipo):
                recuperar_efeito(tipo, alvo)
        for txid in pendencias.pendentes('pix'):
            _run_payment_processing_in_thread(_app, txid)


@single_instance_job('conciliar_pix')
def conciliar_pix():
    from .blueprints.api.payments import conciliar_cobrancas
    with _app.test_request_context('/'):
        conciliar_cobrancas()


@single_instance_job('recuperar_seerr')
def recuperar_seerr():
    from . import extensions
    from .services import pendencias
    from .services.media_server.reativacao import tentar_importacao
    with _app.test_request_context('/'):
        for uid in pendencias.pendentes('seerr_remover') + pendencias.pendentes('seerr'):
            tentar_importacao(extensions.media_server, uid)


@single_instance_job('recuperar_horarios')
def recuperar_horarios():
    from .blueprints.api.system import reaplicar_horarios
    with _app.app_context():
        reaplicar_horarios()


@single_instance_job('task_processor_job')
def task_processor_job():
    if not _app: return
    with _app.test_request_context('/'):
        from .services.campanhas.execucao import processar_fila
        processar_fila()


@single_instance_job('stream_check_job')
def stream_check_job():
    if not _app: return
    with _app.app_context(): # Stream check não precisa de request context (url_for)
        from . import extensions
        extensions.stream_manager.check_and_enforce_streams()

@single_instance_job('expiration_notification_job')
def expiration_notification_job():
    if not _app: return
    with _app.test_request_context('/'):
        from . import extensions
        users_to_check = extensions.media_server.get_users_within_notification_window()
        for media_user_id in users_to_check:
            user_info = extensions.media_server.get_user_by_id(media_user_id)
            if user_info:
                # 🛡️ ISOLAMENTO DE FALHA: uma notificação que falhe (ex: webhook fora do ar)
                # não pode impedir que os demais usuários do lote sejam notificados.
                _execute_with_retry(
                    action=lambda u=user_info: extensions.media_server.send_expiration_notification_if_needed(u),
                    description=f"notificar vencimento para '{user_info.get('username', media_user_id)}'"
                )

def _conta_removida_do_servidor(media_user_id):
    """O servidor RESPONDEU e aquela conta já não está lá?

    ⚠️ **`get_user_by_id` devolve `None` a duas perguntas diferentes**: "essa
    conta já não existe" e "não consigo falar com o servidor" — com a ligação
    em baixo, a lista de utilizadores vem vazia (ou a `None`) e toda a gente
    parece ter desaparecido. Confundi-las dá erros opostos: dar a conta por
    removida durante uma falha de rede fecha o teste de quem ainda o está a
    usar; nunca a dar por removida deixa a varredura a reencontrar, para
    sempre, contas que já não existem.

    Quem desempata é a lista INTEIRA: se vier com gente, o servidor respondeu e
    a ausência é real. Vazia, não se sabe — e não saber não é saber que não
    existe.
    """
    from . import extensions

    try:
        utilizadores = extensions.media_server.get_all_users() or []
    except Exception as e:
        logger.debug(
            f"Não foi possível confirmar se o ID '{media_user_id}' ainda está no servidor: {e}"
        )
        return False

    if not utilizadores:
        return False

    return not any(same_user(u.get('id'), media_user_id) for u in utilizadores)


def _fechar_teste_de_conta_removida(media_user_id):
    """Fecha no painel o teste de uma conta que já não existe no servidor.

    É a mesma limpeza que o `removal_job` já faz quando encontra este caso: o
    perfil passa a `inactive` — que é como o painel escreve "esta conta não tem
    acesso" — e o `trial_job_id` sai, porque a tarefa datada a que ele aponta é
    precisamente esta. O `trial_end_date` FICA: é história, e é por ele que se
    percebe, meses depois, que aquela pessoa esteve em teste.
    """
    from . import extensions

    try:
        if not extensions.data_manager.get_user_profile(media_user_id):
            return
        extensions.data_manager.set_user_profile(
            media_user_id, {'status': 'inactive', 'trial_job_id': None}
        )
    except Exception as e:
        logger.error(
            f"Falha ao fechar no painel o período de teste do ID '{media_user_id}': {e}"
        )


def end_trial_job(media_user_id):
    """Tarefa dinâmica para finalizar períodos de teste."""
    if not _app: return
    with _app.test_request_context('/'), trava_por_chave('acesso', media_user_id):
        from . import extensions
        db.session.expire_all()
        user_info = extensions.media_server.get_user_by_id(media_user_id)

        perfil = extensions.data_manager.get_user_profile(media_user_id)
        if not perfil or not perfil.get('trial_end_date') or perfil.get('expiration_date'):
            return  # Um pagamento ou bônus já converteu o teste em assinatura.
        fim = datetime.fromisoformat(perfil['trial_end_date'])
        if fim.tzinfo is None:
            fim = fim.replace(tzinfo=timezone.utc)
        if fim > datetime.now(timezone.utc):
            return  # Outra operação estendeu o teste antes da trava.
        if user_info:
            user_identifier = user_info['username']
            logger.info(f"Fim do período de teste para '{user_identifier}'. Acionando o bloqueio.")
            success = _execute_with_retry(
                action=lambda: extensions.media_server.block_user(media_user_id, reason='trial_expired'),
                description=f"bloquear usuário por fim de teste '{user_identifier}'"
            )
            if success:
                profile = extensions.data_manager.get_user_profile(media_user_id)
                if profile:
                    extensions.notifier_manager.send_trial_end_notification(user_info, profile)
                    extensions.data_manager.set_user_profile(media_user_id, {'trial_job_id': None})
            return

        # 🐛 **A conta já não existe, e sem fechar o teste deste lado isto nunca
        # acabava.** Quem remove uma conta (`removal_job`, a remoção manual)
        # APAGA também a linha de `blocked_users`, por isso a trava do "já
        # bloqueado" da varredura não apanhava estes perfis: eles continuavam
        # com `trial_end_date` no passado, sem `expiration_date` e sem bloqueio,
        # que é exatamente o que a varredura procura. Resultado: dois WARNING
        # por perfil de 15 em 15 minutos, para sempre, sobre contas removidas há
        # meses — e não havia nada a fazer sobre eles, porque não há nada para
        # bloquear.
        if _conta_removida_do_servidor(media_user_id):
            logger.warning(
                f"O utilizador ID '{media_user_id}' já não existe no servidor de média: não há "
                "nada para bloquear. A fechar o período de teste no painel."
            )
            _fechar_teste_de_conta_removida(media_user_id)
        else:
            # O servidor pode só não estar a responder. Aqui não se toca no
            # perfil: a varredura volta a passar daqui a quinze minutos, que é
            # para isso que ela existe.
            logger.warning(
                f"O usuário '{media_user_id}' não foi encontrado durante a tarefa de fim de teste."
            )

@single_instance_job('trial_sweep_job')
def trial_sweep_job():
    """A rede por baixo do `end_trial_job`: fecha os testes que já venceram.

    🐛 **Esta varredura era dada como existente e nunca tinha sido escrita.**
    O comentário do índice parcial de `trial_end_date` (`app/models.py`) fala
    das "varreduras diárias: `get_all_user_expirations` e `get_all_trial_users`"
    — mas a segunda não era chamada de lado nenhum. O fim de um teste dependia
    por inteiro de UMA tarefa datada, e uma tarefa datada que não corra na hora
    marcada desaparece: o `end_subscription_job` tem uma hora de tolerância, o
    do teste tinha um segundo (corrigido em `agendar_fim_do_teste`), e nem uma
    hora chega a um contentor que esteve a noite inteira em baixo.

    O resultado era acesso gratuito PERMANENTE, sem erro nenhum: a conta ficava
    ativa, `is_on_trial` dava falso (a data já passou), a pessoa saía da aba de
    testes e do contador, e só reaparecia se um administrador abrisse o perfil
    dela e gravasse — que é o único outro sítio onde o vencimento do teste é
    imposto (`_enforce_user_status_by_date`).

    Corre de 15 em 15 minutos porque o dano cresce com o tempo: um teste de uma
    hora fechado só na madrugada seguinte é um dia grátis. É uma consulta só,
    servida pelo índice parcial que já existe para ela.
    """
    if not _app: return
    with _app.test_request_context('/'):
        from . import extensions

        agora = datetime.now(timezone.utc)
        for media_user_id, perfil in extensions.data_manager.get_all_trial_users().items():
            try:
                fim = datetime.fromisoformat(perfil.get('trial_end_date'))
            except (ValueError, TypeError):
                continue

            # ⚠️ Uma data sem fuso é lida como UTC, que é o que os dois backends
            # já fazem com as mesmas colunas. Sem isto, o `astimezone` assumiria
            # o fuso do SISTEMA e o teste fechava horas antes ou depois.
            if fim.tzinfo is None:
                fim = fim.replace(tzinfo=timezone.utc)
            if fim > agora:
                continue

            # ⚠️ Quem tem vencimento já não está em teste: passou a assinante e
            # o `trial_end_date` que ficou para trás é história, não uma ordem
            # de bloqueio. Bloqueá-lo aqui seria o mesmo "dar e tirar" que o
            # `add_days_to_subscription` fazia ao deixar a tarefa de pé.
            if perfil.get('expiration_date'):
                continue

            # Já bloqueado: o `end_trial_job` correu, ou esta varredura já o
            # fechou. Repetir seria bloquear outra vez e avisar outra vez, de
            # quinze em quinze minutos, para sempre.
            if extensions.data_manager.get_blocked_user(media_user_id):
                continue

            # 🐛 **E um perfil `inactive` também já não tem acesso** — só que a
            # linha de bloqueio dele não existe: quem remove a conta
            # (`removal_job`, a remoção manual) apaga-a ao limpar o registo
            # local, e a trava de cima deixava passar todos esses. Eram contas
            # removidas há meses a reaparecer aqui de quinze em quinze minutos,
            # com dois WARNING cada, sem nada que se lhes pudesse fazer.
            if perfil.get('status') == 'inactive':
                continue

            logger.warning(
                f"O período de teste do utilizador ID {media_user_id} terminou em "
                f"{perfil.get('trial_end_date')} e a conta continuava aberta: a tarefa "
                "datada não chegou a correr. A fechar agora."
            )
            # Pelo caminho normal, que já sabe bloquear com repetições, avisar a
            # pessoa e limpar o `trial_job_id`.
            end_trial_job(media_user_id)


def end_subscription_job(media_user_id, expected_job_id=None):
    """Tarefa individual acionada no fim exato da assinatura."""
    if not _app: return
    with _app.app_context(), trava_por_chave('acesso', media_user_id):
        from . import extensions
        db.session.expire_all()
        user_info = extensions.media_server.get_user_by_id(media_user_id)
        user_identifier = user_info['username'] if user_info else f"ID '{media_user_id}'"
        logger.info(f"Fim da assinatura para '{user_identifier}'. Processando vencimento da conta.")
        
        try:
            profile = extensions.data_manager.get_user_profile(media_user_id)
            if not profile or not profile.get('expiration_date'):
                return  # Remoção explícita ou tarefa cancelada após falha no banco.
            vencimento = datetime.fromisoformat(profile['expiration_date'])
            if vencimento.tzinfo is None:
                vencimento = vencimento.replace(tzinfo=timezone.utc)
            if vencimento > datetime.now(timezone.utc):
                return  # Uma renovação ou indicação já prorrogou a assinatura.
            job = profile.get('expiration_job_id')
            if expected_job_id and job != expected_job_id:
                return  # Tarefa da loja substituída ou estornada.
            if str(job).startswith('xp_end_') and extensions.data_manager.get_blocked_user(media_user_id):
                # Preserve o motivo e a data originais, inclusive para a reconciliação.
                return
            if job:
                extensions.data_manager.set_user_profile(media_user_id, {'expiration_job_id': None})
        except Exception:
            logger.error("Não foi possível confirmar o vencimento da assinatura.")
            return

        if user_info:
            _execute_with_retry(
                action=lambda: extensions.media_server.block_user(media_user_id, reason='expired'),
                description=f"bloquear usuário por assinatura expirada '{user_identifier}'"
            )
        else:
            logger.warning(f"O usuário '{media_user_id}' não foi encontrado durante a tarefa de fim de assinatura.")

@single_instance_job('removal_job')
def removal_job():
    if not _app: return
    with _app.app_context():
        from . import extensions
        config = load_or_create_config()
        logger.info("Iniciando a tarefa 'removal_job' para remover usuários bloqueados.")
        users_to_remove = extensions.media_server.get_users_to_remove()
        
        if not users_to_remove:
            logger.info("Nenhum usuário atingiu o prazo para remoção.")
            return

        removed_count = 0
        admin_user = str(config.get("ADMIN_USER", "")).strip().lower()
        admin_id = str(config.get("ADMIN_USER_ID", "") or "").strip()

        for media_user_id in users_to_remove:
            is_admin = False
            user_info = extensions.media_server.get_user_by_id(media_user_id)

            # 🐛 CORREÇÃO IMPORTANTE: 'get_user_by_id' procura na lista de AMIGOS do
            # Plex — e o administrador é o DONO do servidor, por isso nunca aparece
            # lá e devolve None. Antes, quando isso acontecia, todo o bloco de
            # verificação de admin era saltado (dependia de "if user_info and ...") e
            # o identificador ficava como "ID '12345'", impossível de reconhecer nos
            # logs. Agora resolvemos a identidade a partir do PERFIL LOCAL, que
            # existe mesmo para utilizadores que já não estão no Plex.
            profile_dict = None
            try:
                profile_dict = extensions.data_manager.get_user_profile(media_user_id)
            except Exception as e:
                logger.warning(f"Não foi possível ler o perfil local do utilizador ID '{media_user_id}': {e}")

            # Identificador legível: prioriza o Plex, cai para o perfil local, e só
            # em último caso usa o ID cru.
            username = (user_info or {}).get('username') or (profile_dict or {}).get('username')
            email = (user_info or {}).get('email') or (profile_dict or {}).get('email')
            user_identifier = username or (f"ID '{media_user_id}'")

            # Camada 1: comparação por ID do administrador (a mais fiável, imune a
            # mudanças de nome de utilizador ou email).
            if admin_id and str(media_user_id) == admin_id:
                is_admin = True

            # Camada 2: comparação por username/email do administrador, agora usando
            # os dados do perfil local quando o Plex não devolve nada.
            if not is_admin and admin_user:
                if admin_user in (str(username or '').strip().lower(), str(email or '').strip().lower()):
                    is_admin = True

            if is_admin:
                logger.info(f"Tarefa 'removal_job': utilizador '{user_identifier}' ignorado por ser o administrador.")
                continue

            # 🛡️ Se o utilizador já não existe no Plex, não há nada para remover lá.
            # Antes, o sistema tentava removê-lo na mesma a cada execução, falhava em
            # silêncio (os erros são engolidos em '_remove_plex_friend') e voltava a
            # tentar no dia seguinte, indefinidamente. Agora limpamos o registo local
            # e damos o caso por encerrado.
            if not user_info:
                logger.warning(
                    f"Tarefa 'removal_job': utilizador '{user_identifier}' (ID {media_user_id}) já não existe "
                    f"na lista de amigos do Plex. A limpar o registo local em vez de tentar removê-lo de novo."
                )
                try:
                    if profile_dict:
                        profile_dict['status'] = 'inactive'
                        profile_dict['expiration_date'] = None
                        extensions.data_manager.set_user_profile(media_user_id, profile_dict)
                    extensions.data_manager.remove_blocked_user(media_user_id)
                except Exception as e:
                    logger.error(f"Falha ao limpar o registo local do utilizador ID '{media_user_id}': {e}")
                continue

            success = _execute_with_retry(
                action=lambda pid=media_user_id: extensions.media_server.remove_user(pid),
                description=f"remover usuário '{user_identifier}'"
            )
            if success:
                removed_count += 1
        
        if removed_count > 0:
            logger.info(f"Tarefa 'removal_job' concluída: {removed_count} usuários removidos.")

def limpar_limite_de_sessoes_do_servidor():
    """Reparação de UMA VEZ: tira do servidor o limite de sessões do painel.

    🐛 O painel escreveu `Policy.MaxActiveSessions` no Jellyfin a pensar que era
    um limite de telas. Não é: limita AUTENTICAÇÕES. Não cortava ninguém que já
    estivesse a ver, e trancava a pessoa fora do próprio painel — entrar no
    painel autentica-se contra o servidor e ocupa uma sessão.

    Corre uma vez e marca-se como feita, porque a partir daqui o painel não
    administra este campo: repeti-la todos os dias seria desfazer, às escondidas,
    um limite que o administrador tenha posto de propósito no Jellyfin.
    """
    from . import extensions
    from .config import save_app_config

    config = load_or_create_config()
    if config.get("JELLYFIN_SESSION_LIMIT_CLEARED"):
        return

    try:
        resultado = extensions.media_server.clear_session_limits()
    except Exception as e:
        logger.error(f"Falha ao limpar os limites de sessões do servidor: {e}", exc_info=True)
        return

    # Uma falha de ligação não pode dar a reparação por feita: tenta-se outra vez
    # na próxima limpeza, quando o servidor estiver de volta.
    if not resultado.get('success'):
        return

    if resultado.get('limpos'):
        logger.info(
            f"Limite de sessões removido do servidor para {resultado['limpos']} utilizador(es): "
            "o `MaxActiveSessions` limita autenticações, não telas."
        )

    config["JELLYFIN_SESSION_LIMIT_CLEARED"] = True
    save_app_config(config)


@single_instance_job('cleanup_job')
def cleanup_job():
    if not _app: return
    with _app.app_context():
        from . import extensions
        config = load_or_create_config()
        if config.get("CLEANUP_PENDING_PAYMENTS_ENABLED", False):
            days = config.get("CLEANUP_PENDING_PAYMENTS_DAYS", 3)
            extensions.data_manager.delete_old_pending_payments(days)
        if config.get("SHORT_LINK_CLEANUP_ENABLED", True):
            days_links = config.get("SHORT_LINK_MAX_AGE_DAYS", 30)
            extensions.data_manager.delete_old_short_links(days_links)

        try:
            from .services.campanhas.execucao import limpar_historico
            limpar_historico()
        except Exception as erro:
            extensions.db.session.rollback()
            logger.warning('Falha na limpeza das campanhas (%s)', type(erro).__name__)

        # Convites que expiraram ou foram removidos e que NINGUÉM resgatou.
        # ⚠️ Os que foram resgatados ficam, tenham a idade que tiverem: são eles
        # que respondem ao "membro desde" de quem entrou por eles. O que sai
        # daqui é lixo — um código que ninguém chegou a usar —, a mesma
        # distinção que já valia para as cobranças PIX abandonadas.
        try:
            extensions.data_manager.limpar_convites_antigos(
                config.get("INVITE_CLEANUP_DAYS", 90)
            )
        except Exception as e:
            logger.error(f"Falha ao limpar convites antigos: {e}", exc_info=True)

        # Pedidos de reposição de palavra-passe: os usados e os que expiraram.
        # Não é uma questão de segurança (o que lá está é o RESUMO do token, e
        # um pedido expirado já não serve) — é para a tabela não crescer para
        # sempre com linhas que ninguém volta a ler.
        try:
            extensions.data_manager.limpar_pedidos_de_reposicao_antigos()
        except Exception as e:
            logger.error(f"Falha ao limpar pedidos de reposição de palavra-passe: {e}", exc_info=True)

        # 📧 Preenche os emails em falta a partir do Plex. Necessário para ligar
        # utilizadores ao Seerr e para notificações — sem isto, quem já estava no
        # servidor antes de existir o painel (ou foi adicionado como amigo
        # diretamente no Plex) ficava sem email na base de dados, mesmo nunca
        # tendo iniciado sessão.
        try:
            extensions.media_server.sync_profiles_from_server(only_missing=True)
        except Exception as e:
            logger.error(f"Falha ao sincronizar perfis a partir do Plex: {e}", exc_info=True)

        limpar_limite_de_sessoes_do_servidor()

        # 🛡️ Repõe no servidor os limites de telas que divergirem do painel.
        # Serve quem instala o StreamLimiter DEPOIS de já ter os limites
        # definidos aqui — nada os voltaria a escrever sozinho.
        try:
            resultado = extensions.media_server.sync_screen_limits()
            if resultado.get('corrigidos'):
                logger.info(f"Limites de telas repostos no servidor: {resultado['corrigidos']}.")
        except Exception as e:
            logger.error(f"Falha ao sincronizar os limites de telas: {e}", exc_info=True)

@single_instance_job('server_block_import_job')
def server_block_import_job():
    """Traz para a auditoria os cortes que o SERVIDOR deu sozinho.

    Onde o painel é o único a cortar, isto não faz nada (ver
    `importar_bloqueios_do_servidor` no contrato). Onde há o plugin
    StreamLimiter, é a única forma de esses cortes aparecerem no painel: o
    plugin recusa o pedido dentro do processo do Jellyfin e não passa por aqui.
    """
    if not _app: return
    with _app.app_context():
        from . import extensions

        try:
            extensions.media_server.importar_bloqueios_do_servidor()
        except Exception as e:
            logger.error(f"Falha ao importar os cortes do servidor: {e}", exc_info=True)


@single_instance_job('cleanup_image_cache_job')
def cleanup_image_cache_job():
    if not _app: return
    with _app.app_context():
        from .config import load_or_create_config
        from .blueprints.image import IMAGE_CACHE_DIR
        config = load_or_create_config()
        if not config.get("IMAGE_CACHE_CLEANUP_ENABLED", False): return
        max_age_days = config.get("IMAGE_CACHE_MAX_AGE_DAYS", 30)
        cutoff_time = time.time() - (max_age_days * 86400)
        try:
            if not os.path.exists(IMAGE_CACHE_DIR): return
            for filename in os.listdir(IMAGE_CACHE_DIR):
                filepath = os.path.join(IMAGE_CACHE_DIR, filename)
                if os.path.isfile(filepath) and os.path.getmtime(filepath) < cutoff_time:
                    os.remove(filepath)
        except Exception as e:
            logger.error(f"Erro ao limpar o cache de imagens: {e}", exc_info=True)


def agendar_boletim(agenda, config, fuso):
    if config.get('WEEKLY_ENABLED') is not True:
        if agenda.get_job('weekly_digest_job'):
            agenda.remove_job('weekly_digest_job')
            logger.info('Boletim semanal desativado. Agendamento removido.')
        return
    hora, minuto = map(int, config.get('WEEKLY_TIME', '18:00').split(':'))
    agenda.add_job(
        id='weekly_digest_job', func=weekly_digest_job,
        trigger=CronTrigger(day_of_week='fri', hour=hora, minute=minuto, timezone=fuso),
        replace_existing=True, max_instances=1, coalesce=True, misfire_grace_time=3600
    )
    logger.info('Boletim semanal agendado para sexta-feira às %02d:%02d (%s).', hora, minuto, fuso)


@single_instance_job('weekly_digest_job')
def weekly_digest_job():
    from . import extensions
    from .services.boletim import gerar_boletim
    from .services.boletim_envio import enviar_boletim, validar
    from .services.boletim_log import LogBoletim, motivo

    log = LogBoletim('agendamento')
    if not _app:
        log.error("Tarefa cancelada. Aplicação indisponível.")
        return
    with _app.app_context():
        etapa = "carregar a configuração"
        try:
            config = load_or_create_config()
            if config.get('WEEKLY_ENABLED') is not True:
                log.info("Envio semanal desativado. Tarefa ignorada.")
                return
            log.info("Iniciando a tarefa agendada.")
            erro = validar(config)
            if erro:
                log.error("Envio cancelado. %s", erro)
                return
            etapa = "gerar o boletim"
            agora = datetime.now(pytz.timezone(get_app_timezone()))
            boletim = gerar_boletim(extensions.stats_manager, config, agora, log=log)
            if not boletim:
                return
            etapa = "enviar o boletim"
            enviar_boletim(extensions.notifier_manager, config, *boletim, log=log, agora=agora)
        except Exception as erro:
            # O agendador registra a exceção. Não propagar mensagens com dados do provedor.
            raise RuntimeError(f"{log.prefixo} Falha ao {etapa} ({motivo(erro)}).") from None


@single_instance_job('backup_job')
def backup_job():
    if not _app: return
    with _app.app_context():
        from . import extensions
        config = load_or_create_config()
        if not config.get("BACKUP_ENABLED", False): return
        max_backups = config.get("BACKUP_MAX_COUNT", 7)
        filename = extensions.backup_manager.create_scheduled_backup(max_backups=max_backups)
        if not filename:
            logger.error("Tarefa 'backup_job' falhou ao gerar o backup automático.")

@single_instance_job('recommendations_warmup_job')
def recommendations_warmup_job():
    """
    Reconstrói o índice de recomendações antes de a cache dele expirar.

    ⚡ **Construí-lo é a chamada mais cara das estatísticas**: o histórico do
    servidor inteiro, mais os metadados dos títulos mais vistos. Enquanto isso
    só acontecia DENTRO de um pedido, quem tivesse o azar de abrir a página com
    a cache fria esperava por ele — e num painel com um worker gevent esperava
    com ele toda a gente que lá batesse ao mesmo tempo. Aqui não há ninguém à
    espera, e quando a página é aberta o índice já está pronto.

    Corre mais vezes do que a cache dura (25 minutos contra 30) de propósito: à
    hora exata da expiração o que se quer é que já esteja lá outro.
    """
    if not _app: return
    with _app.app_context():
        from . import extensions
        from .utils.estatisticas import estatisticas_disponiveis

        config = load_or_create_config()
        # 🔇 Desligadas, ou sem fonte de onde as tirar (um painel Plex sem
        # servidor à mão, um Jellyfin em baixo): não há nada a aquecer, e
        # tentar dava um WARNING de 25 em 25 minutos para sempre.
        if not config.get("RECOMMENDATIONS_ENABLED", True) or not estatisticas_disponiveis():
            logger.debug("[Recomendações] Sem nada a aquecer: desligadas ou sem fonte.")
            return

        try:
            # ⚠️ `permitir_copia_anterior=False`: a tarefa existe para CONSTRUIR.
            # Aceitar a cópia anterior fazia-a devolver o que já lá estava e
            # deixar a cache expirar na mesma, na cara de quem abrisse a página.
            indice = extensions.stats_manager.get_recommendation_index(permitir_copia_anterior=False)
        except Exception as e:
            # Falhar aqui não tem consequência nenhuma: o pedido seguinte volta
            # a tentar pelo caminho de sempre.
            logger.warning(f"[Recomendações] Não foi possível aquecer o índice: {e}")
            return

        logger.debug(
            f"[Recomendações] Índice pronto: {len(indice.get('catalog') or {})} títulos, "
            f"{len(indice.get('user_items') or {})} utilizadores."
        )


@single_instance_job('xp_store')
def xp_store():
    with _app.app_context():
        from .services.xp.store_jobs import process
        process()


@single_instance_job('xp_notices')
def xp_notices():
    with _app.test_request_context('/'):
        from .services.xp.notices import deliver
        deliver()


def timed_queue(func):
    @wraps(func)
    def measured():
        started = datetime.now(timezone.utc)
        clock = time.monotonic()
        try:
            func()
        except Exception as exc:
            exc.queue_timing = (started, time.monotonic() - clock)
            raise
        return started, time.monotonic() - clock
    return measured


def queue_event(event):
    if event.job_id not in ('achievement_review', 'xp_tasks'):
        return
    now = datetime.now(timezone.utc)
    if event.code == EVENT_JOB_MAX_INSTANCES:
        scheduled = event.scheduled_run_times[-1]
        logger.warning('job=%s result=busy scheduled=%s observed=%s skipped=%d',
                       event.job_id, scheduled.isoformat(), now.isoformat(), len(event.scheduled_run_times))
        return
    scheduled = event.scheduled_run_time
    if event.code == EVENT_JOB_MISSED or not (event.retval or event.exception):
        # O lock entre processos também pode recusar a execução.
        logger.warning('job=%s result=%s scheduled=%s observed=%s delay_ms=%d', event.job_id,
                       'missed' if event.code == EVENT_JOB_MISSED else 'locked',
                       scheduled.isoformat(), now.isoformat(), (now-scheduled).total_seconds()*1000)
        return
    timing = event.retval or getattr(event.exception, 'queue_timing', None)
    if not timing:
        return
    started, duration = timing
    delay = (started - scheduled).total_seconds()
    level = logging.WARNING if delay >= 2 or duration >= 10 or event.exception else logging.DEBUG
    logger.log(level, 'job=%s result=%s scheduled=%s started=%s delay_ms=%d duration_ms=%d',
               event.job_id, 'error' if event.exception else 'executed', scheduled.isoformat(),
               started.isoformat(), delay*1000, duration*1000)


def schedule_queues(scheduler):
    scheduler.remove_listener(queue_event)
    scheduler.add_listener(queue_event, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR |
                           EVENT_JOB_MISSED | EVENT_JOB_MAX_INSTANCES)
    # Ambas as filas reservam escrita SQLite ao tomar a tarefa, mesmo vazias.
    now = datetime.now(timezone.utc)
    for func, offset in ((xp_tasks, 5), (achievement_review, 10)):
        scheduler.add_job(id=func.__name__, func=func, trigger='interval', seconds=10,
                          start_date=now + timedelta(seconds=offset), misfire_grace_time=30,
                          replace_existing=True, coalesce=True, max_instances=1)


@single_instance_job('xp_tasks')
@timed_queue
def xp_tasks():
    with _app.app_context():
        from .services.xp.maintenance import run_task
        run_task()


@single_instance_job('xp_closing')
def xp_closing():
    from . import extensions
    from .services.xp.closing import process
    with _app.app_context():
        process(load_or_create_config(), extensions.stats_manager.stats.sync_user_xp)


@single_instance_job('xp_calendar')
def xp_calendar():
    with _app.app_context():
        from .services.xp.seasons import reset
        reset(load_or_create_config())


@single_instance_job('achievement_review')
@timed_queue
def achievement_review():
    with _app.app_context():
        from .services.achievements.admin import run_task
        run_task(load_or_create_config())


@single_instance_job('sync_achievements_job')
def sync_achievements_job():
    if not _app:
        return
    from . import extensions
    from .services.achievements.service import run_batch
    with _app.app_context():
        config = load_or_create_config()
        if not config.get('ACHIEVEMENT_ENABLED', True):
            return
        api = extensions.stats_manager.api_client
        if api.is_configured:
            # Quem ainda não entrou no painel pode não ter perfil local.
            started = time.monotonic()
            try:
                users = extensions.media_server.get_all_users() or []
            except Exception:
                logger.warning('Lista do servidor indisponível. Usando os perfis locais.')
                users = []
            elapsed = time.monotonic() - started
            if elapsed >= 2:
                logger.warning('job=sync_achievements_job stage=profiles duration_ms=%d', elapsed*1000)
        else:
            users = []
        run_batch(api, config, users)


@single_instance_job('sync_xp_job')
def sync_xp_job():
    """
    Sincroniza o XP/Nível de todos os utilizadores conhecidos, mesmo os que não
    visitaram a própria página de estatísticas recentemente — assim o leaderboard
    de XP e os níveis ficam sempre atualizados, não só para quem entra no painel.

    No fim, verifica se a "temporada" de XP chegou ao fim (ex: ciclo de 6 meses
    configurado pelo administrador) e, em caso afirmativo, repõe o XP de todos a
    zero e inicia uma temporada nova.
    """
    if not _app: return
    with _app.app_context():
        from . import extensions
        from .utils.estatisticas import estatisticas_disponiveis

        # 🔇 Sem fonte de estatísticas não há XP para sincronizar — e tentar
        # dava um erro por utilizador, com repetições, todas as madrugadas: num
        # painel Jellyfin o Tautulli nem se aplica, e num painel Plex pode
        # simplesmente não estar configurado.
        if not estatisticas_disponiveis():
            logger.debug("[XP] Sem estatísticas disponíveis: nada a sincronizar.")
            return

        import json
        from .models import agora_utc
        if not load_or_create_config().get('XP_ENABLED', True):
            return
        manager = extensions.data_manager
        profiles = manager.get_all_user_profiles()
        task = manager.create_task('xp_batch', {})
        job = extensions.scheduler.get_job('sync_xp_job') if extensions.scheduler else None
        upcoming = getattr(job, 'next_run_time', None)
        info = dict(failed=0, next=upcoming.isoformat() if upcoming else None)
        manager.update_task(task['id'], dict(status='running', started_at=agora_utc(),
            progress_total=len(profiles), result=json.dumps(info)))
        for i, profile in enumerate(profiles, 1):
            uid, name = profile.get('media_user_id'), profile.get('username')
            try:
                if not uid or not name or extensions.stats_manager.stats.sync_user_xp(uid, name) is None:
                    info['failed'] += 1
            except Exception as error:
                logger.warning('Falha individual no lote de XP (%s).', type(error).__name__)
                info['failed'] += 1
            if i % 5 == 0:
                manager.update_task(task['id'], dict(progress_current=i, result=json.dumps(info)))
        manager.update_task(task['id'], dict(progress_current=len(profiles), completed_at=agora_utc(),
            status='failed' if info['failed'] else 'completed', result=json.dumps(info)))

        try:
            result = extensions.stats_manager.reset_season_if_due()
            if result.get("reset"):
                logger.info(f"[XP] {result.get('message')}")
        except Exception as e:
            logger.error(f"[XP] Falha ao verificar o fim da temporada de XP: {e}", exc_info=True)


# ==========================================
# INICIALIZAÇÃO DO SCHEDULER (MASTER)
# ==========================================

def xp_trigger(config, tz):
    from apscheduler.triggers.interval import IntervalTrigger
    hours = config.get('XP_SYNC_HOURS', 24)
    return CronTrigger(hour=4, minute=30, timezone=tz) if hours == 24 else IntervalTrigger(hours=hours, timezone=tz)


def setup_scheduler(app):
    """Configura e inicia o agendador com as tarefas recorrentes da aplicação."""
    
    try:
        # Fcntl File Lock: Previne múltiplos schedulers de rodar simultaneamente
        # em ambientes Multi-Worker (Ex: Gunicorn)
        if fcntl:
            lock_path = os.path.join(CONFIG_DIR, "scheduler_master.lock")
            lock_file = open(lock_path, "w")
            fcntl.lockf(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            
            global _scheduler_lock
            _scheduler_lock = lock_file
    except (BlockingIOError, IOError) as e:
        logger.debug(f"Agendador principal ignorado (Outro worker já o assumiu): {e}")
        return 

    from . import extensions
    from sqlalchemy import inspect
    with app.app_context():
        schema = inspect(db.engine)
        missing = set(db.metadata.tables) - set(schema.get_table_names())
        # Uma revisão incremental também pode acrescentar apenas colunas.
        if missing or any(set(table.columns.keys()) - {c['name'] for c in schema.get_columns(name)}
                          for name, table in db.metadata.tables.items()
                          if name.startswith(('xp_', 'achievement_', 'unlocked_achievements', 'reward_', 'coupons'))):
            raise RuntimeError("Esquema incompleto. Execute flask db upgrade antes de iniciar o agendador.")

    config = load_or_create_config()

    tz_str = get_app_timezone()
    logger.info(f"O agendador iniciará no fuso horário: {tz_str}")

    # Remove tarefas obsoletas antigas se existirem
    try: extensions.scheduler.remove_job('hourly_sweep_job')
    except Exception: pass
    try: extensions.scheduler.remove_job('startup_sweep_job')
    except Exception: pass

    # A indisponibilidade de um serviço externo não atrasa as outras filas.
    for func, segundos in ((xp_store, 60), (recuperar_pix, 60), (conciliar_pix, 300),
                           (recuperar_seerr, 60), (recuperar_horarios, 60)):
        extensions.scheduler.add_job(
            id=func.__name__, func=func, trigger='interval', seconds=segundos,
            replace_existing=True, coalesce=True, max_instances=1, misfire_grace_time=60,
        )

    # Cadastrando as tarefas...
    extensions.scheduler.add_job(
        id='stream_check_job', func=stream_check_job,
        trigger='interval', seconds=config.get("STREAM_CHECK_INTERVAL_SECONDS", 15),
        replace_existing=True, max_instances=5, coalesce=True, misfire_grace_time=3600
    )
    
    exp_time_parts = config.get("EXPIRATION_NOTIFICATION_TIME", "09:00").split(':')
    extensions.scheduler.add_job(
        id='expiration_notification_job', func=expiration_notification_job,
        trigger=CronTrigger(hour=int(exp_time_parts[0]), minute=int(exp_time_parts[1]), timezone=tz_str),
        replace_existing=True, misfire_grace_time=3600
    )

    block_time_parts = config.get("BLOCK_REMOVAL_TIME", "02:00").split(':')
    extensions.scheduler.add_job(
        id='removal_job', func=removal_job,
        trigger=CronTrigger(hour=int(block_time_parts[0]), minute=int(block_time_parts[1]), timezone=tz_str),
        replace_existing=True, misfire_grace_time=3600
    )

    # Os cortes do plugin StreamLimiter (ver `server_block_import_job`). De
    # cinco em cinco minutos: a auditoria não é tempo real, e o log do servidor
    # é lido só a partir do ponto onde a leitura anterior parou.
    extensions.scheduler.add_job(
        id='server_block_import_job', func=server_block_import_job,
        trigger='interval', minutes=5,
        replace_existing=True, coalesce=True, misfire_grace_time=600
    )

    # 🐛 A rede por baixo das tarefas datadas de fim de teste (ver o
    # `trial_sweep_job`): uma que não corra na hora marcada desaparece, e sem
    # isto o teste nunca acabava. De 15 em 15 minutos porque um teste de uma
    # hora fechado só na madrugada seguinte é um dia grátis; `coalesce` porque
    # o que interessa é o estado de agora, não quantas voltas se perderam.
    extensions.scheduler.add_job(
        id='trial_sweep_job', func=trial_sweep_job,
        trigger='interval', minutes=15,
        replace_existing=True, coalesce=True, misfire_grace_time=900
    )

    cleanup_time_parts = config.get("CLEANUP_TIME", "03:00").split(':')
    extensions.scheduler.add_job(
        id='cleanup_job', func=cleanup_job,
        trigger=CronTrigger(hour=int(cleanup_time_parts[0]), minute=int(cleanup_time_parts[1]), timezone=tz_str),
        replace_existing=True, misfire_grace_time=3600
    )

    from .services.achievements.definitions import number
    minutes = number(config, 'SYNC_MINUTES', 30, high=1440)
    extensions.scheduler.add_job(id='sync_achievements_job', func=sync_achievements_job,
                                 trigger='interval', minutes=minutes, max_instances=1,
                                 misfire_grace_time=minutes * 60, replace_existing=True, coalesce=True)
    schedule_queues(extensions.scheduler)
    extensions.scheduler.add_job(id='xp_notices', func=xp_notices, trigger='interval',
                                 seconds=15, replace_existing=True, coalesce=True)
    extensions.scheduler.add_job(id='xp_closing', func=xp_closing, trigger='interval',
                                 seconds=30, replace_existing=True, coalesce=True, misfire_grace_time=300)
    extensions.scheduler.add_job(id='xp_calendar', func=xp_calendar, trigger='interval',
                                 minutes=15, misfire_grace_time=900, max_instances=1,
                                 replace_existing=True, coalesce=True)

    # Sincronização de XP/Nível: roda todos os dias de madrugada, atualizando o
    # progresso de todos os utilizadores (mesmo os que não visitam a página de
    # estatísticas com frequência). É sempre ativa (sem toggle próprio) porque
    # faz parte do núcleo do sistema de gamificação, junto às conquistas.
    extensions.scheduler.add_job(
        id='sync_xp_job', func=sync_xp_job,
        trigger=xp_trigger(config, tz_str),
        replace_existing=True, misfire_grace_time=3600
    )

    # ⚡ O índice de recomendações aquecido fora do pedido (ver a tarefa). De 25
    # em 25 minutos porque a cache dele dura 30: o que se quer é que nunca haja
    # um instante em que a página seja a primeira a pedi-lo.
    extensions.scheduler.add_job(
        id='recommendations_warmup_job', func=recommendations_warmup_job,
        trigger='interval', minutes=AQUECIMENTO_DAS_RECOMENDACOES_EM_MINUTOS,
        replace_existing=True, coalesce=True, misfire_grace_time=600
    )

    if config.get("IMAGE_CACHE_CLEANUP_ENABLED", False):
        cache_cleanup_time_parts = config.get("IMAGE_CACHE_CLEANUP_TIME", "04:00").split(':')
        extensions.scheduler.add_job(
            id='cleanup_image_cache_job', func=cleanup_image_cache_job,
            trigger=CronTrigger(hour=int(cache_cleanup_time_parts[0]), minute=int(cache_cleanup_time_parts[1]), timezone=tz_str),
            replace_existing=True, misfire_grace_time=3600
        )

    agendar_boletim(extensions.scheduler, config, tz_str)

    if config.get("BACKUP_ENABLED", False):
        backup_time_parts = config.get("BACKUP_TIME", "05:00").split(':')
        extensions.scheduler.add_job(
            id='backup_job', func=backup_job,
            trigger=CronTrigger(hour=int(backup_time_parts[0]), minute=int(backup_time_parts[1]), timezone=tz_str),
            replace_existing=True, misfire_grace_time=3600
        )
    else:
        try: extensions.scheduler.remove_job('backup_job')
        except Exception: pass

    extensions.scheduler.add_job(
        id='task_processor_job', func=task_processor_job,
        trigger='interval', seconds=20, replace_existing=True,
        max_instances=5, coalesce=True, misfire_grace_time=300
    )

    if not extensions.scheduler.running:
        # O dono do lock reconcilia o calendário antes de liberar a fila.
        # next_run_time=agora podia vencer no próprio registro dos jobs.
        try:
            xp_calendar()
        except Exception:
            logger.exception("Calendário de XP pendente. O agendador tentará novamente.")
        extensions.scheduler.start()
        logger.info(f"Agendador de tarefas iniciado com PID: {os.getpid()}")
