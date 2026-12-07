"""Mensagens e consultas do menu privado do WhatsApp."""
import hashlib
import logging
import re
from urllib.parse import quote, urlsplit

from flask import url_for
from tzlocal import get_localzone

from .. import extensions
from ..models import UserProfile
from ..utils.periodo_de_teste import fim_do_teste
from . import convites_autoatendimento as convites
from . import gowa_botoes
from .resumo_da_conta import dados_da_conta
from .whatsapp_webhooks import PROVEDORES

logger = logging.getLogger(__name__)

VARIAVEL = re.compile(r'\{(\w+)\}')
OPCOES_NUMERADAS = '1 — Consultar minha conta\n2 — Receber o link do site de pedidos\n3 — Acompanhar meus pedidos'
MENSAGENS = {
    'menu': ('Menu principal', 'Como podemos ajudar? Responda com o número da opção.\n' + OPCOES_NUMERADAS),
    'opcao_teste': ('Opção de teste no menu', '4 — Solicitar convite de teste'),
    'opcao_pagamento': ('Opção de pagamento no menu', '5 — Receber link de pagamento'),
    'pagamento': ('Mensagem com o link de pagamento', 'Abra o link abaixo para renovar seu acesso.'),
    'sem_pagamento': ('Link de pagamento indisponível', 'O link de pagamento está indisponível no momento. Fale com o suporte.'),
    'condicoes': ('Condições do teste', 'Teste de {duracao} min. Telas simultâneas: {telas}. Bibliotecas: {bibliotecas}. '
                  'Validade do convite (min): {validade}. O número desta conversa ficará vinculado à conta que resgatar o convite.'),
    'confirmacao': ('Como confirmar o teste', 'Para receber seu convite, responda CONFIRMAR TESTE em até 10 minutos.'),
    'convite': ('Link do convite', 'Ative seu teste pelo link abaixo.'),
    'resgate_concluido': ('Confirmação do resgate do teste', 'Convite resgatado! Seu teste de {duracao} min está ativo até {fim}.'),
    'fechado': ('Testes desativados', 'Os testes estão fechados no momento.'),
    'utilizado': ('Teste já utilizado', 'Este número já utilizou um teste.'),
    'existente': ('Conta existente', 'Este número já tem uma conta. Envie 1 para consultá-la.'),
    'revogado': ('Convite revogado', 'Seu convite foi revogado. Entre em contato com o suporte.'),
    'bibliotecas': ('Bibliotecas do teste indisponíveis', 'As bibliotecas do teste estão indisponíveis. Fale com o suporte.'),
    'limite': ('Limite de convites', 'O limite de novos convites foi atingido. Tente novamente mais tarde.'),
    'falha_teste': ('Falha ao emitir convite', 'Não foi possível emitir o convite. Fale com o suporte.'),
    'sem_numero': ('Número do WhatsApp não identificado', 'Não foi possível confirmar seu número de WhatsApp para gerar o convite.'),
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


def mensagem(config, chave, *, padrao=None, **valores):
    modelo = config.get('WHATSAPP_AUTO_MESSAGES', {}).get(chave, '').strip() or padrao or MENSAGENS[chave][1]
    return VARIAVEL.sub(lambda m: str(valores[m[1]]), modelo)[:4096]


def validar(config):
    ativo = config.get('WHATSAPP_AUTO_ENABLED', False)
    if not isinstance(ativo, bool):
        return 'Escolha se deseja ativar o autoatendimento no WhatsApp.'
    if not isinstance(config.get('WHATSAPP_GOWA_BUTTONS', False), bool):
        return 'Escolha se deseja usar botões no GOWA.'
    if not isinstance(config.get('WHATSAPP_AUTO_TRIAL', False), bool):
        return 'Escolha se deseja oferecer testes no WhatsApp.'
    if ativo and config.get('WHATSAPP_AUTO_TRIAL'):
        if not _base_publica_do_painel(config):
            return 'Configure a URL pública HTTPS do painel para enviar convites pelo WhatsApp.'
        erro = convites.validar_oferta(config, 'WHATSAPP_AUTO')
        if erro:
            return erro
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


def _base_publica_do_painel(config):
    base = url_para_compartilhar(config.get('APP_BASE_URL'))
    if base and base.startswith('https://') and base == config['APP_BASE_URL'].strip():
        return base.rstrip('/')


def _perfil_do_numero(numero, config):
    titulares = extensions.data_manager.titulares_do_whatsapp(numero, config)
    primeiro = next(titulares, None)
    if primeiro is not None and next(titulares, None) is None:
        return extensions.db.session.get(UserProfile, primeiro)


def _com_rodape(texto, rodape):
    if len(rodape) >= 4095:
        return rodape[:4096]
    return texto[:4095 - len(rodape)] + '\n' + rodape


def _origem_do_numero(numero):
    return 'whatsapp:' + hashlib.sha256(numero.encode()).hexdigest()


def confirmar_resgate(config, convite, usuario):
    numero = convite.get('whatsapp_numero')
    uid = usuario.get('media_user_id')
    if (not numero or convite.get('origem_autoatendimento') != _origem_do_numero(numero)
            or not usuario.get('is_trial') or not uid or str(uid) not in (convite.get('claimed_by_ids') or [])):
        return False
    perfil = _perfil_do_numero(numero, config)
    if perfil is None or str(perfil.media_user_id) != str(uid) or perfil.phone_number != numero:
        return False
    fim = fim_do_teste(perfil)
    if not fim:
        return False
    provedor = config.get('WHATSAPP_PROVIDER')
    if config.get('WHATSAPP_ENABLED') and config.get('WHATSAPP_AUTO_ENABLED') and provedor in PROVEDORES:
        try:
            texto = mensagem(config, 'resgate_concluido', duracao=convite['trial_duration_minutes'],
                             fim=fim.astimezone(get_localzone()).strftime('%d/%m/%Y às %H:%M'))
            sessao = (config.get('WHATSAPP_INSTANCE') or convite.get('whatsapp_sessao_gowa')) if provedor == 'gowa' else None
            extensions.notifier_manager.enviar_texto_whatsapp(numero, texto, 'resgate', config,
                                                              quote(sessao, safe='@') if sessao else None)
        except Exception:
            logger.warning("Falha ao enviar a confirmação de resgate pelo WhatsApp.")
    return True


def _teste(config, numero, confirmar, usar_botao, sessao_gowa):
    if not config.get('WHATSAPP_AUTO_TRIAL'):
        return mensagem(config, 'fechado')
    base = _base_publica_do_painel(config)
    if not base or convites.validar_oferta(config, 'WHATSAPP_AUTO'):
        return mensagem(config, 'falha_teste')
    if numero.endswith('@lid'):
        numero = extensions.notifier_manager.telefone_do_lid_waha(config, numero)
    if not numero or not re.fullmatch(r'[1-9][0-9]{7,14}', numero):
        return mensagem(config, 'sem_numero')

    origem = _origem_do_numero(numero)
    chave = 'confirmar-teste:' + origem
    oferta = convites.condicoes(config, 'WHATSAPP_AUTO')
    if not confirmar or extensions.cache.get(chave) != oferta:
        extensions.cache.set(chave, oferta, timeout=600)
        instrucao = 'Em até 10 minutos, toque em Confirmar teste ou responda CONFIRMAR TESTE.' if usar_botao else None
        texto = _com_rodape(mensagem(config, 'condicoes', **oferta), mensagem(config, 'confirmacao', padrao=instrucao))
        return gowa_botoes.confirmacao(texto) if usar_botao else texto

    def tem_conta():
        return next(extensions.data_manager.titulares_do_whatsapp(numero, config), None) is not None

    estado, code = convites.emitir(config, 'WHATSAPP_AUTO', origem, tem_conta, whatsapp_numero=numero,
                                  sessao_gowa=sessao_gowa)
    if not code:
        return mensagem(config, 'falha_teste' if estado == 'falha' else estado)
    return _com_rodape(mensagem(config, 'convite'), base + url_for('main.claim_invite_page', code=code))


def responder(config, numero, texto, *, sessao_gowa=None):
    comando = texto.casefold().strip().removeprefix('/')
    if comando in ('4', 'teste', 'convite', 'solicitar teste', 'gerar convite', 'confirmar teste'):
        return _teste(config, numero, comando == 'confirmar teste', gowa_botoes.ativos(config) and comando != '4',
                      sessao_gowa)
    if comando in ('2', 'site', 'link', 'site de pedidos'):
        url = url_para_compartilhar(config.get('OVERSEERR_URL'))
        return mensagem(config, 'site', url=url) if url else mensagem(config, 'sem_site')
    consultar_conta = comando in ('1', 'conta', 'minha conta', 'consulta', 'consultas', 'vencimento', 'telas')
    consultar_pedidos = comando in ('3', 'pedidos', 'meus pedidos')
    solicitar_pagamento = comando in ('5', 'pagamento', 'pagar', 'renovar', 'renovar acesso', 'link de pagamento',
                                      'receber link de pagamento', 'gerar link de pagamento')
    if not (consultar_conta or consultar_pedidos or solicitar_pagamento):
        menu_em_texto = comando == 'menu texto' and config.get('WHATSAPP_PROVIDER') == 'gowa'
        if menu_em_texto or comando in ('oi', 'olá', 'ola', 'bom dia', 'boa tarde', 'boa noite', 'menu', 'ajuda', 'iniciar') or comando.isdecimal():
            usar_botoes = gowa_botoes.ativos(config) and not menu_em_texto
            if comando == 'menu' and config.get('WHATSAPP_PROVIDER') == 'gowa' and not usar_botoes:
                logger.info("GOWA: menu numérico selecionado porque os botões estão desativados na configuração salva.")
            instrucao = 'Toque em Escolher opção ou envie o número.\n' + OPCOES_NUMERADAS if usar_botoes else None
            opcoes = mensagem(config, 'opcao_pagamento')
            if config.get('WHATSAPP_AUTO_TRIAL'):
                opcoes = _com_rodape(mensagem(config, 'opcao_teste'), opcoes)
            menu = _com_rodape(mensagem(config, 'menu', padrao=instrucao), opcoes)
            return gowa_botoes.menu(config, menu) if usar_botoes else menu
        return None

    if numero.endswith('@lid'):
        numero = extensions.notifier_manager.telefone_do_lid_waha(config, numero)
    perfil = _perfil_do_numero(numero, config) if numero else None
    if perfil is None:
        return mensagem(config, 'sem_conta')
    if solicitar_pagamento:
        base = _base_publica_do_painel(config)
        token = extensions.data_manager.garantir_payment_token(perfil.media_user_id) if base else None
        if not token:
            return mensagem(config, 'sem_pagamento')
        return _com_rodape(mensagem(config, 'pagamento'), f'{base}/pay/{token}')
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
