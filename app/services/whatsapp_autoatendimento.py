"""Mensagens e consultas do menu privado do WhatsApp."""
import re
from urllib.parse import urlsplit

from .. import extensions
from ..models import UserProfile
from .notifier_manager import NotifierManager
from .resumo_da_conta import dados_da_conta
from .whatsapp_webhooks import PROVEDORES

VARIAVEL = re.compile(r'\{(\w+)\}')
MENSAGENS = {
    'menu': ('Menu principal', 'Como podemos ajudar? Responda com o número da opção.\n'
             '1 — Consultar minha conta\n2 — Receber o link do site de pedidos\n3 — Acompanhar meus pedidos'),
    'conta': ('Resumo da conta', 'Minha conta · {nome}\nSituação: {situacao}\n'
              'Vencimento: {vencimento}\nTelas simultâneas: {telas}'),
    'site': ('Link do site de pedidos', 'Faça seu pedido pelo site:\n{url}'),
    'sem_site': ('Site indisponível', 'O site de pedidos ainda não foi configurado.'),
    'sem_conta': ('Conta não identificada', 'Não foi possível identificar sua conta por este número. '
                  'Confira o telefone com DDI em Minha conta no painel.'),
    'pedidos': ('Pedidos recentes', 'Seus pedidos recentes\n{pedidos}'),
    'item': ('Cada pedido da lista', '• {titulo} — {situacao}'),
    'vazio': ('Lista de pedidos vazia', 'Você ainda não tem pedidos.'),
    'desativado': ('Consulta de pedidos desativada', 'A consulta de pedidos está desativada no painel.'),
    'falha': ('Falha na consulta de pedidos', 'Não foi possível consultar seus pedidos agora. Tente novamente mais tarde.'),
}


def mensagem(config, chave, **valores):
    modelo = config.get('WHATSAPP_AUTO_MESSAGES', {}).get(chave, '').strip() or MENSAGENS[chave][1]
    return VARIAVEL.sub(lambda m: str(valores[m[1]]), modelo)[:4096]


def validar(config):
    ativo = config.get('WHATSAPP_AUTO_ENABLED', False)
    if not isinstance(ativo, bool):
        return 'Escolha se deseja ativar o autoatendimento no WhatsApp.'
    textos = config.get('WHATSAPP_AUTO_MESSAGES', {})
    if not isinstance(textos, dict):
        return 'Confira as mensagens do autoatendimento no WhatsApp.'
    for chave, texto in textos.items():
        if chave not in MENSAGENS or not isinstance(texto, str) or len(texto) > 4096:
            return 'Cada mensagem do WhatsApp pode ter até 4096 caracteres.'
        titulo, padrao = MENSAGENS[chave]
        if set(VARIAVEL.findall(texto)) - set(VARIAVEL.findall(padrao)):
            return f'Confira as variáveis da mensagem “{titulo}” do WhatsApp.'

    segredo = config.get('WHATSAPP_WEBHOOK_SECRET', '')
    if not isinstance(segredo, str):
        return 'Informe o segredo do webhook do WhatsApp.'
    provedor = config.get('WHATSAPP_PROVIDER')
    if ativo and config.get('WHATSAPP_ENABLED') and provedor in PROVEDORES:
        if not segredo.strip() or segredo.strip().lower() == 'secret':
            return 'Configure um segredo próprio para o webhook do WhatsApp.'
        url_api = config.get('WHATSAPP_API_URL')
        if not isinstance(url_api, str) or not url_api.strip():
            return 'Informe a URL da API do WhatsApp para enviar as respostas.'
        instancia = config.get('WHATSAPP_INSTANCE', '')
        if not isinstance(instancia, str):
            return 'Informe uma instância ou sessão de WhatsApp válida.'
        if provedor == 'evolution' and not instancia.strip():
            return 'Informe a instância da Evolution API na subaba Assinatura.'


def url_para_compartilhar(url):
    """Preserva o endereço do painel ou do Seerr sem expor credenciais da integração."""
    if not isinstance(url, str) or not url.strip() or re.search(r'[\s\\\x00-\x1f]', url.strip()):
        return None
    try:
        partes = urlsplit(url.strip())
        if partes.scheme in ('https', 'http') and partes.hostname and partes.username is None:
            partes.port
            return partes._replace(query='', fragment='').geturl()
    except ValueError:
        return None
    return None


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
        url = url_para_compartilhar(config.get('OVERSEERR_URL'))
        return mensagem(config, 'site', url=url) if url else mensagem(config, 'sem_site')
    consultar_conta = comando in ('1', 'conta', 'minha conta', 'consulta', 'consultas', 'vencimento', 'telas')
    consultar_pedidos = comando in ('3', 'pedidos', 'meus pedidos')
    if not (consultar_conta or consultar_pedidos):
        if comando in ('oi', 'olá', 'ola', 'bom dia', 'boa tarde', 'boa noite', 'menu', 'ajuda', 'iniciar') or comando.isdecimal():
            return mensagem(config, 'menu')
        return None

    if numero.endswith('@lid'):
        numero = extensions.notifier_manager.telefone_do_lid_waha(config, numero)
    perfil = _perfil_do_numero(numero, config) if numero else None
    if perfil is None:
        return mensagem(config, 'sem_conta')
    if consultar_conta:
        return mensagem(config, 'conta', **dados_da_conta(perfil))
    if not config.get('OVERSEERR_ENABLED'):
        return mensagem(config, 'desativado')
    resultado = extensions.overseerr_manager.get_user_requests(
        perfil.email, username=perfil.username, limit=5,
        conta_de_midia=(config.get('MEDIA_SERVER_TYPE', 'plex'), perfil.media_user_id))
    if not resultado.get('success'):
        return mensagem(config, 'falha')
    pedidos = resultado['requests']
    if not pedidos:
        return mensagem(config, 'vazio')
    itens = [mensagem(config, 'item', titulo=p['title'], situacao=p['status_text']) for p in pedidos]
    return mensagem(config, 'pedidos', pedidos='\n'.join(itens))
