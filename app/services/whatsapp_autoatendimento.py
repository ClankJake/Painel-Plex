"""Consultas do menu privado do WhatsApp pelo GOWA."""
import re
from urllib.parse import urlsplit

from .. import extensions
from ..models import UserProfile
from .notifier_manager import NotifierManager
from .resumo_da_conta import dados_da_conta

MENU = ("Como podemos ajudar? Responda com o número da opção.\n"
        "1 — Consultar minha conta\n2 — Receber o link do site de pedidos\n"
        "3 — Acompanhar meus pedidos")
JID_TELEFONE = re.compile(r'([1-9][0-9]{7,14})@s\.whatsapp\.net')


def validar(config):
    ativo = config.get('WHATSAPP_AUTO_ENABLED', False)
    if not isinstance(ativo, bool):
        return 'Escolha se deseja ativar o autoatendimento no WhatsApp.'
    segredo = config.get('WHATSAPP_WEBHOOK_SECRET', '')
    if not isinstance(segredo, str):
        return 'Informe o segredo do webhook do GOWA.'
    if ativo and config.get('WHATSAPP_ENABLED') and config.get('WHATSAPP_PROVIDER') == 'gowa':
        if not segredo.strip() or segredo.strip().lower() == 'secret':
            return 'Configure um segredo próprio para o webhook do GOWA.'
        if not config.get('WHATSAPP_API_URL'):
            return 'Informe a URL da API do GOWA para enviar as respostas.'
    url = config.get('WHATSAPP_REQUESTS_URL', '')
    if url == '':
        return None
    if isinstance(url, str) and not re.search(r'[\s\\\x00-\x1f]', url):
        try:
            partes = urlsplit(url)
            if partes.scheme in ('https', 'http') and partes.hostname and partes.username is None:
                partes.port  # Também valida uma porta explícita.
                return None
        except ValueError:
            pass
    return 'Informe a URL completa do site de pedidos, sem credenciais.'


def mensagem_privada(evento):
    """Extrai telefone, texto e ID dos formatos de mensagem do GOWA 7 e 8/9."""
    if not isinstance(evento, dict):
        return None
    if evento.get('event') == 'message':
        dados = evento.get('payload')
        if not isinstance(dados, dict) or dados.get('is_from_me', False) is not False:
            return None
        origem = dados.get('from')
        conversa = dados.get('chat_id')
        dispositivo = evento.get('device_id')
        if not isinstance(conversa, str) or origem == dispositivo:
            return None
        # Algumas versões mantêm o LID do chat mesmo após resolver o telefone.
        chat_lid = conversa.endswith('@lid') and conversa == dados.get('from_lid')
        if not chat_lid and not (JID_TELEFONE.fullmatch(conversa) and conversa in (origem, dispositivo)):
            return None
        texto, identificador = dados.get('body'), dados.get('id')
    elif 'event' not in evento and isinstance(evento.get('message'), dict):
        origem = evento.get('from')  # Em grupos, contém "remetente in grupo".
        if (evento.get('is_from_me', False) is not False or not evento.get('chat_id')
                or evento['chat_id'] != evento.get('sender_id')):
            return None
        texto, identificador = evento['message'].get('text'), evento['message'].get('id')
    else:
        return None
    numero = JID_TELEFONE.fullmatch(origem) if isinstance(origem, str) else None
    if not numero or not isinstance(texto, str) or not texto.strip():
        return None
    if not isinstance(identificador, str) or not identificador.strip():
        return None
    return numero[1], texto.strip(), identificador


def _perfil_do_numero(numero, config):
    # Telefones antigos podem ter DDI, prefixo 00 ou máscara. Use o mesmo
    # destino das notificações e recuse a consulta se houver dois titulares.
    contatos = extensions.db.session.query(UserProfile.media_user_id, UserProfile.phone_number)
    titular = None
    for uid, telefone in contatos.filter(UserProfile.phone_number.isnot(None)).yield_per(256):
        if NotifierManager.normalize_phone(telefone, config) == numero:
            if titular is not None:
                return None
            titular = uid
    return extensions.db.session.get(UserProfile, titular) if titular is not None else None


def responder(config, numero, texto):
    comando = texto.casefold().strip().removeprefix('/')
    if comando in ('2', 'site', 'link', 'site de pedidos'):
        url = config.get('WHATSAPP_REQUESTS_URL')
        return f'Faça seu pedido pelo site:\n{url}' if url else 'O site de pedidos ainda não foi configurado.'
    consultar_conta = comando in ('1', 'conta', 'minha conta', 'consulta', 'consultas', 'vencimento', 'telas')
    consultar_pedidos = comando in ('3', 'pedidos', 'meus pedidos')
    if not (consultar_conta or consultar_pedidos):
        if comando in ('oi', 'olá', 'ola', 'bom dia', 'boa tarde', 'boa noite', 'menu', 'ajuda', 'iniciar') or comando.isdecimal():
            return MENU
        return None

    perfil = _perfil_do_numero(numero, config)
    if perfil is None:
        return ('Não foi possível identificar sua conta por este número. '
                'Confira o telefone com DDI em Minha conta no painel.')
    if consultar_conta:
        dados = dados_da_conta(perfil)
        return ('Minha conta\nSituação: {situacao}\nVencimento: {vencimento}\n'
                'Telas simultâneas: {telas}').format(**dados)
    if not config.get('OVERSEERR_ENABLED'):
        return 'A consulta de pedidos está desativada no painel.'
    resultado = extensions.overseerr_manager.get_user_requests(
        perfil.email, username=perfil.username, limit=5,
        conta_de_midia=(config.get('MEDIA_SERVER_TYPE', 'plex'), perfil.media_user_id))
    if not resultado.get('success'):
        return 'Não foi possível consultar seus pedidos agora. Tente novamente mais tarde.'
    pedidos = resultado['requests']
    if not pedidos:
        return 'Você ainda não tem pedidos.'
    return 'Seus pedidos recentes\n' + '\n'.join(
        f"• {pedido['title']} — {pedido['status_text']}" for pedido in pedidos)
