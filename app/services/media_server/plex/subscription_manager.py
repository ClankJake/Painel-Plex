import logging
import secrets
import calendar
import time
from datetime import datetime, date, timedelta, timezone
from tzlocal import get_localzone

from flask import current_app
from flask_babel import gettext as _
from apscheduler.jobstores.base import JobLookupError
from sqlalchemy.exc import OperationalError

from ....config import load_or_create_config
from ... import pendencias
from ..administracao import agendar_vencimento, vencimento_com_dias
from ..reativacao import reimportar_no_seerr, serializar_por_conta

logger = logging.getLogger(__name__)

class PlexSubscriptionManager:
    """
    Gere as tarefas agendadas relacionadas com as subscrições dos utilizadores,
    como renovações, notificações de expiração e o fim dos períodos de teste.
    """
    def __init__(self, data_manager, user_manager=None, scheduler=None):
        self.data_manager = data_manager
        self.user_manager = user_manager
        # Injeção direta da dependência para evitar importações circulares e melhorar o uso em threads
        self.scheduler = scheduler 
        self.plex_manager = None # Injetado pelo PlexManager após a inicialização

    @staticmethod
    def _vencimento_com_dias(vencimento, days):
        return vencimento_com_dias(vencimento, days, datetime.now(get_localzone()))

    def add_days_to_subscription(self, media_user_id, days, *, indicado=None, limite=0):
        """
        Soma dias diretamente ao vencimento de um utilizador, sem passar pelo fluxo
        de renovação paga. Usado por recompensas (ex: sistema de indicações).

        A base do cálculo é a data de vencimento atual quando ela ainda está no
        futuro; se já expirou (ou não existe), conta a partir de HOJE — assim quem
        está com a subscrição vencida recebe de facto os dias completos, em vez de
        os ver somados a uma data já passada.
        """
        if not days or int(days) <= 0:
            return None

        if indicado is not None:
            perfil = self.data_manager.entregar_recompensa(
                indicado, media_user_id, limite,
                calcular_vencimento=lambda atual: self._vencimento_com_dias(atual, days),
            )
            if perfil is None:
                return None
            vencimento = datetime.fromisoformat(perfil['expiration_date'])
            try:
                self._clear_trial_data(perfil, media_user_id)
                self._replace_expiration_job(perfil, media_user_id, vencimento)
                if perfil.get('expiration_job_id'):
                    self.data_manager.registrar_tarefa_de_vencimento(
                        media_user_id, perfil['expiration_date'], perfil['expiration_job_id']
                    )
                self._unblock_user_if_needed(media_user_id)
            except Exception:
                logger.exception("Falha ao sincronizar o acesso após a entrega dos dias de indicação.")
            return vencimento

        profile = self.data_manager.get_user_profile(media_user_id)
        if not profile:
            raise ValueError("Perfil de usuário não encontrado.")

        new_expiration_date = self._vencimento_com_dias(profile.get('expiration_date'), days)

        profile['expiration_date'] = new_expiration_date.isoformat()

        # 🐛 **Dar vencimento sem apagar o teste era dar e tirar em silêncio.**
        # Quem estivesse em período de teste ficava com a data nova E com o
        # `end_trial_job` de pé: à hora marcada ele corria na mesma e bloqueava
        # a conta com o motivo `trial_expired`, apagando na prática os dias que
        # tinham acabado de ser atribuídos. E o cartão da página de utilizadores
        # mostra a etiqueta de teste no `else` do `if (user.expiration_date)`,
        # por isso essa pessoa desaparecia também da aba e do contador de testes
        # — sem erro nenhum em lado nenhum. Quem dá vencimento acaba o teste, tal
        # como a renovação já fazia.
        self._clear_trial_data(profile, media_user_id)

        self.data_manager.set_user_profile(media_user_id, profile)

        self._replace_expiration_job(profile, media_user_id, new_expiration_date)
        self._unblock_user_if_needed(media_user_id)

        logger.info(f"[Referral] {days} dia(s) somados a '{profile.get('username')}'. Novo vencimento: {new_expiration_date.strftime('%d/%m/%Y')}.")
        return new_expiration_date

    @serializar_por_conta
    def renew_subscription(self, media_user_id, months_to_add, screens=None, base_mode='today', base_date_str=None, expiration_time_str=None, is_reactivation=False,
                           *, pagamento_com_credito=None, pagamento_pix=None, manual=None):
        """
        Renova a subscrição de um utilizador, calcula a nova data de vencimento
        e reagenda a sua tarefa de expiração.
        """
        profile = self.data_manager.get_user_profile(media_user_id)
        if not profile:
            raise ValueError("Perfil de usuário não encontrado.")

        if manual is not None:
            # O decorador já adquiriu a trava usada pelo Pix e expirou a sessão.
            # Validar antes de alterar acessos, agendamentos ou o histórico.
            recibo = manual(profile)
            return self._renovar_manualmente(media_user_id, profile, months_to_add, base_mode,
                                             base_date_str, expiration_time_str, recibo)

        # Deteção automática de reativação caso a flag não venha explícita do sistema de pagamentos.
        #
        # 🐛 CORREÇÃO: antes, qualquer utilizador presente na tabela de "bloqueados" (get_blocked_user)
        # disparava o fluxo de reativação — mas "bloqueado" só significa que a assinatura venceu e as
        # sessões são cortadas; o utilizador continua a ser amigo no Plex normalmente. Só depois de
        # 'DAYS_TO_REMOVE_BLOCKED_USER' dias bloqueado é que o 'removal_job' o remove de facto do Plex
        # (e nesse momento o perfil passa a status='inactive', ver users.py). Ou seja, na esmagadora
        # maioria dos pagamentos de assinatura vencida, o utilizador nunca chegou a ser removido — é
        # simplesmente uma renovação normal, e não deve receber a mensagem/fluxo de reativação (com
        # convite). Consultamos o Plex diretamente (via cache) para saber com certeza se ele ainda é
        # amigo do servidor, em vez de confiar apenas na tabela interna de bloqueados.
        is_still_plex_friend = True
        if self.plex_manager:
            is_still_plex_friend = self.plex_manager.get_user_by_id(media_user_id) is not None

        if pagamento_pix or pagamento_com_credito:
            # Uma confirmação de convite pode ter vencido a corrida com o webhook.
            is_reactivation = False
            base_mode = 'expiry_date'
        if profile.get('status') == 'inactive' or not is_still_plex_friend:
            is_reactivation = True
        if profile.get('pending_invite_link') and (pagamento_pix or pagamento_com_credito or not is_still_plex_friend):
            is_reactivation = False

        # 0.5 Repor o acesso ao SERVIDOR, antes de mexer na assinatura.
        #
        # ⚠️ A ordem importa por um motivo que não é óbvio: num servidor de
        # contas locais, uma conta apagada e recriada volta com um
        # IDENTIFICADOR NOVO, e o perfil é migrado para ele. Se isso acontecesse
        # depois do resto, a data de vencimento, a tarefa de expiração e o
        # limite de telas ficavam gravados no identificador antigo — que a essa
        # altura já não existe. Feito aqui, o resto da função corre todo sobre
        # a identidade certa.
        restauro = pendencias.acesso_restaurado(pagamento_pix) if pagamento_pix and is_reactivation else None
        if not restauro:
            restauro = self._repor_acesso_ao_servidor(media_user_id, profile, is_reactivation)
            if pagamento_com_credito and is_reactivation and not (restauro or {}).get('success'):
                raise RuntimeError("Não foi possível restaurar o acesso.")
            if pagamento_pix and is_reactivation:
                if not (restauro or {}).get('success'):
                    raise RuntimeError("Acesso ainda não restaurado.")
                pendencias.registrar_acesso(pagamento_pix, restauro)
        media_user_id, profile = self._seguir_a_identidade(media_user_id, profile, restauro)

        # 1. Atualizar o estado básico do perfil (Status e Limite de Telas)
        self._update_basic_profile_state(profile, media_user_id, screens, is_reactivation)

        # 2. Calcular as Datas de Renovação
        now = datetime.now(get_localzone())
        base_date = self._calculate_base_date(profile, base_mode, base_date_str, now)

        billing_day = self._resolve_billing_day(profile, base_date, base_date_str, is_reactivation)

        new_expiration_date = self._calculate_new_expiration_date(
            base_date, months_to_add, expiration_time_str, billing_day=billing_day
        )
        xp_basis = self._xp_basis(profile, now, base_date, months_to_add, expiration_time_str,
                                  base_date_str, is_reactivation) if pagamento_pix or pagamento_com_credito else None
        profile['expiration_date'] = new_expiration_date.isoformat()
        profile['billing_day'] = billing_day

        # 3. Limpar Testes (Trials) Anteriores e Reagendar Expiração
        self._clear_trial_data(profile, media_user_id)
        self._replace_expiration_job(profile, media_user_id, new_expiration_date)

        # 4. Desbloquear Utilizador (Se estava bloqueado por falta de pagamento)
        self._unblock_user_if_needed(media_user_id)

        # 🛡️ ANTI-DUPLICAÇÃO: Marca o timestamp exato da reativação no perfil do utilizador
        if is_reactivation:
            profile['last_reactivation_time'] = time.time()

        # O convite pendente precisa sobreviver mesmo sem notificações configuradas.
        if restauro:
            profile['pending_invite_link'] = restauro.get('link_pendente')

        importar = bool(restauro and restauro.get('success') and not profile.get('pending_invite_link')
                        and profile.get('overseerr_access'))
        opcoes = {'reimportar': True} if importar else {}
        # Não sobrescrever permissões nem tokens com a cópia anterior à chamada de rede.
        campos = ('expiration_date', 'billing_day', 'trial_end_date', 'trial_job_id',
                  'expiration_job_id', 'status', 'last_reactivation_time', 'pending_invite_link')
        if screens is not None:
            campos += ('screen_limit',)
        alteracoes = {k: profile[k] for k in campos if k in profile}
        if xp_basis:
            opcoes['xp_basis'] = xp_basis
        if pagamento_pix:
            self.data_manager.salvar_renovacao_pix(pagamento_pix, media_user_id, alteracoes, **opcoes)
        elif pagamento_com_credito:
            self.data_manager.salvar_renovacao_com_credito(
                media_user_id, alteracoes, **pagamento_com_credito, **opcoes)
        else:
            self.data_manager.set_user_profile(media_user_id, alteracoes, **opcoes)

        if importar:
            reimportar_no_seerr(self.plex_manager, profile)

        # 5b. Levar o limite de telas ao servidor, onde ele o saiba impor.
        # Tem de ser DEPOIS da gravação: a fachada relê o perfil, e antes daqui
        # releria o que ainda estava em disco. Um plano novo que só existisse no
        # painel deixava o `MaxActiveSessions` do Jellyfin no valor antigo.
        if not pagamento_pix and screens is not None and screens >= 0 and self.plex_manager:
            self.plex_manager.update_screen_limit(media_user_id, screens)

        # 6. Avisar quem foi reativado
        if restauro and self.plex_manager and self.plex_manager.notifier_manager:
            self._avisar_da_reativacao(media_user_id, profile, new_expiration_date, restauro)

        return new_expiration_date

    def _xp_basis(self, profile, now, base, months, time_str, override, reactivation):
        """Compara o cálculo real com o da mesma renovação sem a prorrogação."""
        if not (profile.get('expiration_job_id') or '').startswith('xp_end_') or override:
            return None
        day = self._resolve_billing_day(profile, now, None, reactivation)
        control = self._calculate_new_expiration_date(now, months, time_str, billing_day=day)
        return base.isoformat(), control.isoformat(), now.isoformat()

    def _renovar_manualmente(self, uid, perfil, meses, modo, data, hora, recibo):
        fuso = get_localzone()
        agora = datetime.now(fuso)
        referencia = dict(perfil)
        if modo == 'expiry_date' and perfil.get('expiration_date'):
            # Datas antigas sem deslocamento são UTC, como na listagem.
            anterior = datetime.fromisoformat(perfil['expiration_date'])
            if anterior.tzinfo is None:
                anterior = anterior.replace(tzinfo=timezone.utc)
            referencia['expiration_date'] = anterior.astimezone(fuso).isoformat()
        base = self._calculate_base_date(referencia, modo, data, agora).astimezone(fuso)
        reativar = perfil.get('status') == 'inactive' and not perfil.get('pending_invite_link')
        dia = self._resolve_billing_day(perfil, base, data, reativar)
        vencimento = self._calculate_new_expiration_date(base, meses, hora, billing_day=dia)
        campos = dict(expiration_date=vencimento.isoformat(), billing_day=dia)
        basis = self._xp_basis(perfil, agora, base, meses, hora, data, reativar)
        if basis:
            recibo = dict(recibo, xp_basis=basis)
        with agendar_vencimento(self.scheduler, uid, perfil, campos, vencimento):
            salvo = self.data_manager.salvar_renovacao_manual(uid, campos, **recibo)

        # A rota administrativa já localizou a conta no servidor. Se ela
        # desapareceu durante o pedido, não recriar nem migrar uma identidade
        # com o recibo já emitido. O administrador pode revisar a reativação.
        pendente = False
        try:
            if reativar:
                if not self.plex_manager.get_user_by_id(uid):
                    raise RuntimeError()
                restauro = self._repor_acesso_ao_servidor(uid, salvo, True)
                if not restauro or not restauro.get('success'):
                    raise RuntimeError()
                uid, salvo = self._seguir_a_identidade(uid, salvo, restauro)
                salvo = self.data_manager.set_user_profile(uid, {
                    'status': 'active', 'last_reactivation_time': time.time(),
                    'pending_invite_link': restauro.get('link_pendente')
                }, reimportar=True)
                reimportar_no_seerr(self.plex_manager, salvo)
                if self.plex_manager.notifier_manager:
                    self._avisar_da_reativacao(uid, salvo, vencimento, restauro)
            elif not perfil.get('pending_invite_link'):
                resultado = self._unblock_user_if_needed(uid)
                pendente = resultado is False or (isinstance(resultado, dict) and not resultado.get('success'))
        except Exception:
            logger.warning("Renovação registrada. Confira o acesso no servidor de mídia.")
            pendente = True
        return vencimento, salvo, pendente

    def _seguir_a_identidade(self, media_user_id, profile, restauro):
        """Passa a usar o identificador novo, mas só depois de o confirmar.

        ⚠️ O perfil NUNCA pode ser gravado sob uma chave que ainda não é dele:
        `set_user_profile` criaria uma linha nova com o mesmo nome de
        utilizador (que é único) e a renovação rebentava com um erro de
        integridade — depois de o pagamento já ter sido aceite. Por isso não
        basta o backend dizer que a identidade mudou: tem de haver mesmo um
        perfil do outro lado.
        """
        novo = (restauro or {}).get('media_user_id')
        if not novo or novo == media_user_id:
            return media_user_id, profile

        migrado = self.data_manager.get_user_profile(novo)
        if not migrado:
            logger.error(
                f"O servidor diz que '{media_user_id}' passou a ser '{novo}', mas não há perfil "
                "com o identificador novo. A continuar com o antigo, para não duplicar o perfil."
            )
            return media_user_id, profile

        return novo, migrado

    def _repor_acesso_ao_servidor(self, media_user_id, profile, is_reactivation):
        """Devolve o acesso ao servidor, do jeito que ESTE servidor pede.

        ⚠️ **Este ficheiro é dos DOIS backends** (o do Jellyfin também o usa: o
        que aqui vive é a política de vencimentos, que não muda por servidor).
        Aqui estava, escrito à mão, o convite do Plex e o endereço
        `clients.plex.tv/.../accept` — mandados também a quem tem um painel
        Jellyfin, onde a conta é local e "enviar convite" quer dizer CRIAR uma
        conta. Repor o acesso é do backend: `restaurar_acesso`.

        Uma falha aqui não desfaz a renovação: quem pagou fica com a assinatura
        em dia, e o que falta é o acesso — que o administrador consegue repor.
        """
        if not (is_reactivation and self.plex_manager):
            return None

        try:
            restauro = self.plex_manager.restaurar_acesso(media_user_id, profile) or {}
        except Exception as e:
            logger.error(f"Falha ao repor o acesso do utilizador {media_user_id}: {e}", exc_info=True)
            return {}

        if not restauro.get('success'):
            logger.warning(
                f"Reativação de '{profile.get('username')}': o acesso ao servidor não foi "
                f"reposto ({restauro.get('message')})."
            )
        return restauro

    def _avisar_da_reativacao(self, media_user_id, profile, new_expiration_date, restauro):
        """A notificação da reativação e, quando há, as credenciais novas."""
        try:
            user_info = (self.plex_manager.get_user_by_id(media_user_id)
                         or {'id': media_user_id, 'username': profile.get('username')})

            latest_profile = self.data_manager.get_user_profile(media_user_id) or profile
            notificador = self.plex_manager.notifier_manager
            notificador.send_reactivation_notification(
                user_info, new_expiration_date, latest_profile, restauro.get('link')
            )

            # 🛡️ A conta teve de ser criada de novo e a palavra-passe é outra.
            # Vai numa mensagem à parte, com o seu próprio template, e nunca
            # para o log — ver `send_credentials_notification`.
            if credenciais := restauro.get('credenciais'):
                notificador.send_credentials_notification(
                    user_info, latest_profile, credenciais, link=restauro.get('link')
                )
        except Exception as e:
            logger.error(f"Falha ao avisar da reativação do utilizador {media_user_id}: {e}")

    # ====================================================================
    # --- MÉTODOS AUXILIARES (SRP) ---
    # ====================================================================

    def _update_basic_profile_state(self, profile, media_user_id, screens, is_reactivation):
        """Atualiza estado e limites de ecrã do perfil do utilizador."""
        if is_reactivation:
            logger.info(f"A reativar o perfil do utilizador '{profile.get('username')}' (ID: {media_user_id}).")
            profile['status'] = 'active'

        if screens is not None and screens >= 0:
            profile['screen_limit'] = screens
            logger.info(f"Limite de telas para '{profile.get('username')}' definido para {screens} durante a renovação.")

    def _calculate_base_date(self, profile, base_mode, base_date_str, now):
        """Determina a data de início (data base) para adicionar os meses da renovação."""
        base_date = now

        if base_mode == 'expiry_date':
            current_expiration_str = profile.get('expiration_date')
            if current_expiration_str:
                try:
                    expiration_date = datetime.fromisoformat(current_expiration_str)
                    if not expiration_date.tzinfo and now.tzinfo:
                        expiration_date = expiration_date.replace(tzinfo=timezone.utc).astimezone(now.tzinfo)
                    # Se a data de expiração não passou, adiciona a partir dessa data (Acumula meses)
                    if expiration_date >= now:
                        base_date = expiration_date
                except (ValueError, TypeError):
                    logger.warning(f"Formato de data de expiração inválido '{current_expiration_str}'. A renovar a partir de hoje.")

        if base_date_str:
            try:
                base_time = base_date.time()
                parsed_base = datetime.fromisoformat(base_date_str)
                # Preserva a hora calculada, mas atualiza os componentes da data com o timezone local
                base_date = parsed_base.replace(
                    hour=base_time.hour, minute=base_time.minute, 
                    second=base_time.second, microsecond=0, tzinfo=get_localzone()
                )
                if base_date < now:
                    base_date = now
            except (ValueError, TypeError):
                 logger.warning(f"Formato de data base inválido '{base_date_str}'. A renovar a partir de hoje.")

        return base_date

    def _resolve_billing_day(self, profile, base_date, base_date_str, is_reactivation=False):
        """
        Determina o "dia de aniversário" da assinatura — o dia do mês em que o
        vencimento deve cair sempre que o calendário permitir.

        Regras, por ordem de prioridade:

        1. Uma reativação inicia um novo ciclo de cobrança no dia da data base.
           Uma data base escolhida pelo administrador também redefine esse dia.
        2. Se o utilizador já tem um 'billing_day' guardado, mantém-se. É este o
           ponto que trava a erosão: mesmo que o vencimento atual tenha sido
           truncado para 28 ao passar por fevereiro, a âncora original (ex: 31)
           continua a ser respeitada nos meses que a comportam.
        3. Caso contrário (primeira renovação, ou perfis antigos ainda sem valor),
           adota-se o dia da data base atual.
        """
        if is_reactivation or base_date_str:
            return base_date.day

        existing = profile.get('billing_day')
        try:
            if existing:
                day = int(existing)
                if 1 <= day <= 31:
                    return day
        except (ValueError, TypeError):
            pass

        return base_date.day

    def _calculate_new_expiration_date(self, base_date, months_to_add, expiration_time_str, billing_day=None):
        """
        Adiciona os meses de forma precisa usando o calendário e aplica a hora de expiração.

        🐛 CORREÇÃO DA "EROSÃO DE DATA":
        O cálculo por si só já lidava bem com fevereiro e anos bissextos (31/jan + 1
        mês = 28/02, ou 29/02 num ano bissexto). O problema estava em renovações
        SUCESSIVAS: como a base da renovação seguinte passava a ser a data já
        truncada, um vencimento a dia 31 tornava-se 28 ao passar por fevereiro e
        ficava preso nesse dia PARA SEMPRE:

            31/01 -> 28/02 -> 28/03 -> 28/04 -> ...   (dia 31 perdido)

        Na prática, quem contratava nos dias 29, 30 ou 31 e renovava mensalmente
        perdia cerca de 3 dias por ano, de forma acumulada.

        Com o 'billing_day' (o dia originalmente contratado) como âncora, o dia é
        restaurado sempre que o mês de destino o comporta:

            31/01 -> 28/02 -> 31/03 -> 30/04 -> 31/05 -> ...   ✅

        É o comportamento habitual de operadoras e serviços de subscrição.
        """
        try:
            months_to_add = int(months_to_add)
        except (ValueError, TypeError):
            months_to_add = 0

        # 1. Adicionar Meses Precisamente (Lida com anos bissextos e fins de mês)
        months_total = base_date.month - 1 + months_to_add
        new_year = base_date.year + months_total // 12
        new_month = months_total % 12 + 1

        # O dia desejado é o de "aniversário" da assinatura, quando existe;
        # caso contrário mantém-se o comportamento anterior (dia da data base).
        try:
            desired_day = int(billing_day) if billing_day else base_date.day
        except (ValueError, TypeError):
            desired_day = base_date.day
        desired_day = max(1, min(31, desired_day))

        # min() com o último dia do mês continua a garantir datas sempre válidas
        # (28/29 de fevereiro, 30 em abril/junho/setembro/novembro).
        new_day = min(desired_day, calendar.monthrange(new_year, new_month)[1])
        new_expiration_date = base_date.replace(year=new_year, month=new_month, day=new_day)

        # 🛡️ REDE DE SEGURANÇA: a âncora nunca pode ENCURTAR o período pago.
        # Exemplo do risco: assinatura ancorada no dia 1, que venceu e é renovada
        # hoje, dia 28. Ao aplicar a âncora obteríamos o dia 1 do mês seguinte —
        # apenas 3 dias depois de hoje, em vez de um mês inteiro.
        #
        # A verificação NÃO pode ser apenas "a data é posterior à base": tem de
        # garantir que o período entregue é pelo menos o que seria sem âncora.
        # Comparamos com a data que o cálculo daria usando o dia da própria base
        # e, se a âncora ficar aquém, ignoramo-la nesta renovação.
        fallback_day = min(base_date.day, calendar.monthrange(new_year, new_month)[1])
        fallback_date = base_date.replace(year=new_year, month=new_month, day=fallback_day)

        if months_to_add > 0 and new_expiration_date < fallback_date:
            logger.info(
                f"Âncora de faturação (dia {desired_day}) ignorada nesta renovação: encurtaria o período pago "
                f"({new_expiration_date.strftime('%d/%m/%Y')} em vez de {fallback_date.strftime('%d/%m/%Y')}). "
                f"O dia do vencimento volta a ancorar-se naturalmente na renovação seguinte."
            )
            new_expiration_date = fallback_date

        # 2. Aplicar a Hora de Vencimento
        config = load_or_create_config()
        universal_enabled = config.get("UNIVERSAL_EXPIRATION_ENABLED", False)
        universal_time_str = config.get("UNIVERSAL_EXPIRATION_TIME", "23:59")

        final_time_str = universal_time_str if universal_enabled else expiration_time_str

        # Conversão robusta de Time Strings
        if final_time_str:
            try:
                time_parts = list(map(int, final_time_str.split(':')))
                if len(time_parts) >= 2:
                    new_expiration_date = new_expiration_date.replace(
                        hour=time_parts[0], minute=time_parts[1], second=0, microsecond=0
                    )
            except (ValueError, IndexError, TypeError):
                logger.warning(f"Formato de hora de expiração inválido '{final_time_str}'. A ignorar formatação forçada de horas.")

        return new_expiration_date

    def _clear_trial_data(self, profile, media_user_id):
        """Remove rastros de um período de teste (trial) anterior e cancela a sua tarefa."""
        if not profile.get('trial_end_date') and not profile.get('trial_job_id'):
            return

        profile['trial_end_date'] = None
        logger.info(f"Data de fim de teste limpa para o utilizador {media_user_id} devido à renovação.")

        job_id = profile.get('trial_job_id')
        if job_id and self.scheduler:
            # Proteção anti-deadlock ao remover a tarefa de trial do Scheduler
            for attempt in range(3):
                try:
                    self.scheduler.remove_job(job_id)
                    logger.info(f"Tarefa de teste '{job_id}' removida.")
                    break
                except JobLookupError:
                    break
                except OperationalError as e:
                    if "database is locked" in str(e):
                        if attempt < 2:
                            logger.warning(f"Base de dados bloqueada ao tentar remover tarefa de teste '{job_id}'. A tentar novamente...")
                            time.sleep(1)
                        else:
                            logger.error(f"Falha persistente ao remover tarefa de teste '{job_id}' por bloqueio de BD. A ignorar.")
                    else:
                        raise
            profile['trial_job_id'] = None

    def _replace_expiration_job(self, profile, media_user_id, new_expiration_date):
        """Cancela a tarefa de suspensão antiga e agenda uma nova no APScheduler."""
        from ....scheduler import end_subscription_job

        if not self.scheduler:
            logger.error("O agendador (scheduler) não foi injetado. A tarefa de expiração não pode ser agendada.")
            return

        # 1. Remover a tarefa antiga com proteção anti-deadlock (retry)
        old_job_id = profile.get('expiration_job_id')
        if old_job_id:
            for attempt in range(3):
                try:
                    self.scheduler.remove_job(old_job_id)
                    break # Sucesso
                except JobLookupError:
                    break # Não existe, tudo bem
                except OperationalError as e:
                    if "database is locked" in str(e):
                        if attempt < 2:
                            logger.warning(f"A base de dados estava bloqueada ao tentar remover a tarefa antiga '{old_job_id}'. A tentar novamente...")
                            time.sleep(1)
                        else:
                            logger.error(f"Falha persistente ao remover tarefa antiga '{old_job_id}' por bloqueio de BD. A ignorar.")
                    else:
                        raise
            profile['expiration_job_id'] = None

        # 2. Agendar a nova tarefa
        new_job_id = f"sub_end_{media_user_id}_{secrets.token_hex(4)}"
        try:
            self.scheduler.add_job(
                id=new_job_id,
                func=end_subscription_job,
                args=[media_user_id],
                trigger='date',
                run_date=new_expiration_date,
                misfire_grace_time=3600 # 1 hora de tolerância
            )
            profile['expiration_job_id'] = new_job_id
            logger.info(f"Tarefa de expiração '{new_job_id}' agendada para {new_expiration_date.strftime('%Y-%m-%d %H:%M:%S')}.")
        except Exception as e:
            logger.error(f"Falha ao agendar tarefa de expiração para o utilizador {media_user_id}: {e}")

    def _unblock_user_if_needed(self, media_user_id):
        """Desbloqueia o utilizador no Plex se ele estivesse inativo devido a falta de pagamento."""
        blocked_user_info = self.data_manager.get_blocked_user(media_user_id)
        if blocked_user_info and self.plex_manager:
            block_reason = blocked_user_info.get('block_reason')
            if block_reason in ['expired', 'trial_expired']:
                return self.plex_manager.unblock_user(media_user_id)

    # --- MÉTODOS PENDENTES (Mantidos para evitar quebrar interfaces externas) ---
    def schedule_user_expiration(self, media_user_id, expiration_date):
        pass

    def end_user_trial(self, media_user_id):
        pass

    def check_user_expiration(self, media_user_id):
        pass