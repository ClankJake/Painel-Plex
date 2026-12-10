# app/services/media_server/jellyfin/account_manager.py

"""Dar acesso ao servidor: no Jellyfin, isso é CRIAR a conta.

Esta é a diferença de produto entre os dois backends, e não é um detalhe de
implementação. No Plex, o utilizador traz a conta dele e o painel limita-se a
convidá-la. No Jellyfin as contas são locais: o painel cria-as, e passa a ser
responsável por entregar as credenciais a quem se registou.

Consequências que quem mexer aqui deve ter presentes:

* O resgate de um convite precisa de um nome de utilizador e de uma
  palavra-passe, que o Plex nunca pediu. `claim_invitation` recebe-os em vez de
  uma conta já autenticada.
* A proteção anti-abuso de períodos de teste é mais fraca do que no Plex. Lá,
  uma conta plex.tv é uma identidade global e reconhecível; aqui, criar uma
  conta nova é grátis e não há nada que ligue duas contas à mesma pessoa. Por
  isso o convite de teste deve exigir um contacto verificável (email ou
  Telegram) — ver `_verificar_abuso_de_teste`.

O ciclo de vida do convite em si (código, vagas, validade) é partilhado e vem
de `InvitationLifecycle`.
"""

import json
import logging
import secrets
from types import SimpleNamespace
from typing import Any, Dict

from flask import url_for
from flask_babel import gettext as _

from ....config import load_or_create_config
from ....utils.identity import normalize_user_id
from ....utils.log_formatting import describe
from ....utils.log_sanitizer import mask_code
from ....utils.validacao import validar_email
from ..invitations import PEDIDO_INVALIDO, InvitationLifecycle, recusa
from .api_client import JellyfinApiError

logger = logging.getLogger(__name__)

# Os mesmos limites do login: é aqui que o pedido para, antes de haver viagem ao
# servidor de média. 🛡️ Esta entrada é PÚBLICA e o que aqui chega vai direto
# para o servidor (criar a conta) e para a base de dados (o perfil): sem um
# limite ao tamanho, um nome ou uma senha de megabytes era lido para memória,
# enviado ao servidor e gravado por quem nem precisa de ter sessão.
MAX_UTILIZADOR = 128
MAX_PALAVRA_PASSE = 256
MAX_EMAIL = 254
MIN_PALAVRA_PASSE = 6


def conta_a_partir_de_credenciais(credenciais):
    """Aqui a conta ainda NÃO EXISTE: o que chega é o que a pessoa escolheu.

    ⚠️ É uma função de MÓDULO e não um método porque não precisa de nada do
    manager — não fala com o servidor, só lê o corpo do pedido. Assim os duplos
    de backend dos testes chamam-na tal e qual, em vez de cada um ter a sua
    cópia das regras: foi precisamente o que aconteceu quando estes limites
    passaram da rota para o backend e os duplos continuaram a responder como
    dantes, deixando de testar o que a aplicação faz.
    """
    username = (credenciais.get('username') or '').strip()
    password = credenciais.get('password') or ''
    email = (credenciais.get('email') or '').strip()

    if not username or not password:
        return None, recusa(PEDIDO_INVALIDO, _("Informe um nome de usuário e uma senha."))

    if len(password) < MIN_PALAVRA_PASSE:
        return None, recusa(PEDIDO_INVALIDO, _("A senha precisa ter pelo menos 6 caracteres."))

    if len(username) > MAX_UTILIZADOR or len(password) > MAX_PALAVRA_PASSE or len(email) > MAX_EMAIL:
        logger.warning("Resgate de convite recusado: campos acima do tamanho aceite.")
        return None, recusa(PEDIDO_INVALIDO, _("Os dados informados são longos demais."))

    # ⚠️ O email é OPCIONAL aqui (nas contas locais ninguém é obrigado a dar um),
    # mas quando vem tem de ter forma: é por ele que o Seerr encontra a pessoa e
    # que os avisos chegam. Um erro de escrita não dava erro nenhum — dava uma
    # aba "Meus Pedidos" vazia para sempre.
    #
    # 🛡️ A mensagem é FIXA e não o texto da exceção. Aqui seria inofensivo (quem
    # a escreve somos nós, em `validar_email`), mas o padrão não é: basta alguém
    # pôr outra coisa a levantar dentro deste `try` para passar a sair daqui o
    # que essa outra coisa quiser dizer.
    try:
        email = validar_email(email) or ''
    except ValueError:
        return None, recusa(PEDIDO_INVALIDO, _("Informe um e-mail válido, como nome@exemplo.com."))

    return SimpleNamespace(username=username, password=password, email=email), None



class JellyfinAccountManager(InvitationLifecycle):
    """Cumpre o contrato `AccountProvisioning` para o Jellyfin."""

    def __init__(self, connection, user_manager, data_manager, backend, requests_manager=None, notifier_manager=None):
        self.conn = connection
        self.user_manager = user_manager
        self.data_manager = data_manager
        self.backend = backend
        self.requests_manager = requests_manager
        self.notifier_manager = notifier_manager

    # =========================================================================
    # CRIAÇÃO DE CONTAS
    # =========================================================================

    def create_account(self, username: str, password: str) -> Dict[str, Any]:
        """Cria a conta no Jellyfin e devolve o utilizador criado."""
        if not self.conn.connected:
            return {"success": False, "message": _("Jellyfin não configurado.")}

        nome = (username or '').strip()
        if not nome:
            return {"success": False, "message": _("O nome de usuário é obrigatório.")}

        if not password:
            return {"success": False, "message": _("A senha é obrigatória.")}

        # O Jellyfin recusa nomes repetidos com um 400 pouco explícito; verificar
        # antes dá uma mensagem que o utilizador percebe.
        existentes = self.user_manager.list_users() or []
        if any((u.get('username') or '').lower() == nome.lower() for u in existentes):
            return {"success": False, "message": _("Já existe um usuário com esse nome neste servidor.")}

        try:
            criado = self.conn.api.post('/Users/New', json={'Name': nome, 'Password': password})
        except JellyfinApiError as e:
            logger.error(f"O Jellyfin recusou criar a conta '{nome}': {describe(e)}")
            return {"success": False, "message": str(e)}

        self.user_manager.invalidate_user_cache()
        user_id = normalize_user_id((criado or {}).get('Id'))

        if not user_id:
            return {"success": False, "message": _("O Jellyfin criou a conta mas não devolveu o identificador.")}

        logger.info(f"Conta '{nome}' criada no Jellyfin.")
        return {"success": True, "user_id": user_id, "username": nome}

    def send_invite(self, identifier, library_titles, media_user_id=None, allow_sync=False):
        """Dar acesso, no vocabulário partilhado com o backend do Plex.

        Aqui `identifier` é o nome da conta a criar. A palavra-passe é gerada
        pelo painel quando não é indicada — é isso que permite um fluxo
        administrativo ("adicionar utilizador") sem pedir nada ao utilizador
        final, que depois a muda no Jellyfin.

        🐛 O terceiro parâmetro chamava-se `plex_user_id` — o nome antigo, de
        quando só havia um servidor. O contrato (e o backend do Plex) chamam-lhe
        `media_user_id`, e quem chamava pelo nome levava com um `TypeError`:
        `send_invite() got an unexpected keyword argument`. Acontecia nas duas
        reativações, a paga e a manual, e o que ficava no log não dizia nada
        sobre um parâmetro mal chamado.
        """
        resultado = self.create_account(identifier, secrets.token_urlsafe(12))
        if not resultado.get('success'):
            return resultado

        self.user_manager.update_user_libraries(
            resultado['user_id'], library_titles, allow_sync=allow_sync
        )
        return resultado

    # =========================================================================
    # RESGATE DE CONVITE
    # =========================================================================

    def conta_a_partir_de_credenciais(self, credenciais):
        return conta_a_partir_de_credenciais(credenciais)

    def claim_invitation(self, code, account) -> Dict[str, Any]:
        """Resgata um convite criando a conta no servidor.

        `account` traz o que o formulário de registo recolheu: `.username` e
        `.password` (e, opcionalmente, `.email`). Não é uma conta já
        autenticada como no Plex — aqui ela ainda não existe.
        """
        invitation, message = self.get_invitation_by_code(code)
        if not invitation:
            return {"success": False, "message": message}

        username = (getattr(account, 'username', '') or '').strip()
        password = getattr(account, 'password', '') or ''
        email = (getattr(account, 'email', '') or '').strip()

        if not username or not password:
            return {"success": False, "message": _("Informe um nome de usuário e uma senha.")}

        if invitation.get("trial_duration_minutes", 0) > 0:
            recusa = self._verificar_abuso_de_teste(email)
            if recusa:
                return recusa

        # 🛡️ RESERVA A VAGA ANTES DE FALAR COM O SERVIDOR, pelo mesmo motivo do
        # backend do Plex: entre a validação e a criação da conta há chamadas de
        # rede, e com o worker gevent cada uma delas é um ponto de troca entre
        # greenlets. Dois resgates simultâneos do mesmo código passavam ambos.
        if not self.data_manager.reserve_invitation_use(code, username, None):
            logger.warning(f"Resgate do convite '{mask_code(code)}' recusado: as vagas esgotaram-se entretanto.")
            return {"success": False, "message": _("Este convite já atingiu o limite máximo de usos.")}

        try:
            criado = self.create_account(username, password)
            if not criado.get('success'):
                self.data_manager.release_invitation_use(code, username, None)
                return criado

            user_id = criado['user_id']
            self.user_manager.update_user_libraries(
                user_id, invitation.get('libraries', []),
                allow_sync=invitation.get('allow_downloads', False),
            )

            # O limite de telas do convite fica no perfil (é o painel que o
            # impõe); não há nada a escrever no servidor — ver
            # `user_manager.clear_session_limits`.
        except Exception:
            self.data_manager.release_invitation_use(code, username, None)
            raise

        # A reserva foi feita sem ID (a conta ainda não existia): agora que
        # existe, regista-se o ID no convite, que é a identidade estável para a
        # verificação de resgates repetidos.
        #
        # 🐛 Isto era um `release` seguido de um `reserve`, e entre os dois a
        # vaga ficava LIVRE. Com o worker gevent, outro resgate podia ficar com
        # ela; o `reserve` seguinte devolvia False — que ninguém verificava — e
        # a conta ficava criada com o ID nunca registado no convite. Sem ele,
        # nem o resgate duplicado nem o abuso de período de teste voltavam a
        # reconhecer esta pessoa. Acrescentar o ID não precisa de mexer nas
        # vagas, por isso deixou de o fazer.
        self.data_manager.registar_identidade_no_convite(code, username, user_id)

        perfil = self._criar_perfil_local(user_id, username, email, invitation)

        try:
            self.data_manager.create_notification(
                message=_("'%(username)s' resgatou um convite.", username=username),
                category='success', link=url_for('main.users_page'),
            )
        except RuntimeError:
            self.data_manager.create_notification(
                message=_("'%(username)s' resgatou um convite.", username=username), category='success',
            )

        return {
            "success": True,
            "message": _("Conta criada e acesso concedido! Bem-vindo(a), %(username)s.", username=username),
            "user_data": perfil,
        }

    def _verificar_abuso_de_teste(self, email):
        """Já houve um período de teste para esta pessoa?

        ⚠️ Mais fraco do que no Plex de propósito, porque não há como ser
        melhor: no Plex, uma conta plex.tv é uma identidade global e comparável;
        aqui, criar uma conta nova não custa nada e nada liga duas contas à
        mesma pessoa. O email é o único sinal que temos — e só existe se o
        formulário o pedir. Sem email, um convite de teste é confiança pura, e
        quem o gera deve sabê-lo.
        """
        if not email:
            logger.warning(
                "Convite de teste resgatado sem email: não há como verificar se esta "
                "pessoa já usou um período de teste neste servidor."
            )
            return None

        existente = self.data_manager.get_user_profile_by_email(email)
        if existente and (existente.get('trial_end_date') or existente.get('status') == 'inactive'):
            return {
                "success": False,
                "message": _("Já utilizou um período de teste anteriormente. Para continuar usando o serviço, contrate um plano."),
            }
        return None

    def _criar_perfil_local(self, user_id, username, email, invitation):
        perfil = self.data_manager.get_user_profile(user_id) or {}

        # 🐛 O contacto pré-atribuído ao convite NUNCA era vinculado aqui. Um
        # convite gerado por um bot para um Telegram ID concreto criava a conta
        # e o perfil ficava sem o vínculo: a pessoa entrava e nunca mais recebia
        # um aviso de vencimento, porque o painel não sabia por onde lhe falar.
        # A mesma família do `agendar_fim_do_teste` e do
        # `resolver_indicacao_pendente`, que também só existiam no backend do
        # Plex.
        perfil.update(self.resolver_contactos_do_convite(invitation, username))

        perfil.update({
            'username': username,
            'email': email or perfil.get('email'),
            'media_server_type': 'jellyfin',
            'status': 'active',
            'screen_limit': invitation.get('screen_limit', 0),
            # 🐛 As bibliotecas do convite eram aplicadas no SERVIDOR e nunca
            # chegavam aqui: quem as grava é `update_user_libraries`, e a
            # gravação dele está atrás de um `if perfil is not None` — no
            # resgate o perfil ainda não existe. Como `restaurar_acesso` repõe
            # "as bibliotecas do perfil", quem era bloqueado e pagava voltava
            # com a conta aberta e sem ver nada.
            'libraries': json.dumps(invitation.get('libraries') or []),
            # O mesmo vale para o download: `restaurar_acesso` lê-o do perfil, e
            # sem ficar gravado aqui a permissão não sobrevivia à reativação.
            'allow_downloads': bool(invitation.get('allow_downloads', False)),
        })

        # 🐛 Um convite de teste criava uma conta que NUNCA expirava: o abuso
        # era verificado (`_verificar_abuso_de_teste`) e o fim do teste nunca
        # era agendado. Sem as DUAS chaves, o `end_trial_job` não tem como ser
        # cancelado se a pessoa pagar entretanto.
        minutos = invitation.get('trial_duration_minutes', 0) or 0
        if minutos > 0:
            fim_utc, id_da_tarefa = self.agendar_fim_do_teste(user_id, minutos)
            perfil['trial_end_date'] = fim_utc.isoformat()
            perfil['trial_job_id'] = id_da_tarefa

        # 🐛 E a indicação pendente não era resolvida em lado nenhum: o
        # `referred_by` ficava sempre vazio, por isso o "Indique e Ganhe"
        # nunca podia pagar a quem tinha indicado.
        quem_indicou = self.resolver_indicacao_pendente(user_id, username)
        if quem_indicou:
            perfil['referred_by'] = quem_indicou

        acesso_aos_pedidos = self._dar_acesso_aos_pedidos(user_id, username, email, invitation)
        perfil['overseerr_access'] = acesso_aos_pedidos
        gravado = self.data_manager.set_user_profile(user_id, perfil, whatsapp_do_convite=invitation.get('whatsapp_numero')) or {}
        if invitation.get('whatsapp_numero'):
            # A página de resgate é pública e pode ser aberta por quem recebeu um link encaminhado.
            gravado.pop('phone_number', None)

        # ⚠️ O "Como começar" da página de convite só mostra o passo dos pedidos
        # quando recebe o ENDEREÇO (ver `invite.js`). O backend do Plex mandava-o
        # e este não: quem resgatava um convite com acesso aos pedidos ficava com
        # ele e sem saber onde o usar. Só vai quando o acesso foi mesmo dado.
        endereco_dos_pedidos = (load_or_create_config().get('OVERSEERR_URL') or '').strip().rstrip('/')

        # 🔒 O endereço do servidor vai APENAS na resposta de um resgate
        # concluído — quem a recebe acabou de ganhar acesso. Estava a ser
        # colocado no HTML da página de convite, que é pública: qualquer pessoa
        # com o código, mesmo sem o resgatar, ficava a saber onde está o
        # servidor.
        return {
            **gravado,
            # 🐛 **Estava EM FALTA e o sintoma era mudo.** O `invite.js` decide
            # com `if (isTrial && userData.payment_token)` se mostra o botão de
            # pagamento no fim do resgate, e `is_trial` nunca vinha daqui — o
            # `user_data` do Jellyfin é o perfil gravado, que tem
            # `trial_end_date` e não esta chave. Num painel Jellyfin, quem
            # resgatava um convite de TESTE via a data de fim e não via como
            # pagar. O backend do Plex sempre a mandou.
            'is_trial': minutos > 0,
            'server_url': self.conn.api.base_url,
            'overseerr_access': acesso_aos_pedidos,
            'overseerr_url': endereco_dos_pedidos if endereco_dos_pedidos and acesso_aos_pedidos else None,
        }

    def _dar_acesso_aos_pedidos(self, user_id, username, email, invitation):
        """O convite podia pedir acesso ao sistema de pedidos — e era ignorado.

        🐛 O backend do Plex importava a conta no Seerr ao resgatar o convite
        (ver `PlexInviteManager.claim_invitation`); aqui não havia nada. Um
        convite criado com "Acesso ao Overseerr" marcado criava a conta no
        Jellyfin e mais nada: a pessoa não aparecia no Jellyseerr, e o perfil
        ficava com `overseerr_access` a falso sem ninguém perceber porquê.

        Uma falha a importar não pode derrubar o resgate: a conta no servidor já
        existe e o acesso à mídia é o que interessa. Fica no log, e o
        administrador liga o acesso pela página de utilizadores.
        """
        if not invitation.get('overseerr_access') or not self.requests_manager:
            return False

        try:
            resultado = self.requests_manager.import_user(
                {'id': user_id, 'email': email, 'username': username}, 'jellyfin'
            )
        except Exception as e:
            logger.error(f"Falha ao dar acesso aos pedidos a '{username}': {describe(e)}")
            return False

        if not resultado.get('success'):
            logger.error(
                f"O convite de '{username}' pedia acesso ao sistema de pedidos e ele não foi "
                f"concedido: {resultado.get('message')}"
            )
            return False

        return True

    # =========================================================================
    # NÃO APLICÁVEL A ESTE SERVIDOR
    # =========================================================================

    def accept_invite_via_token(self, token):
        """O Plex tem convites pendentes que o utilizador aceita; aqui não.

        Uma conta criada pelo painel já tem acesso no momento em que existe.
        """
        return {"success": False, "message": _("Este servidor não usa convites pendentes.")}
