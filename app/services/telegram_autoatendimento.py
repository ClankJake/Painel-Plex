"""Menu privado do bot de autoatendimento."""
import hashlib
import ipaddress
import logging
import hmac
import re
from urllib.parse import urlsplit

from flask import current_app, url_for

from .. import extensions
from . import telegram_vinculo
from ..models import TelegramVinculo, UserProfile
from . import convites_autoatendimento as convites
from .resumo_da_conta import dados_da_conta, dados_da_confirmacao

logger = logging.getLogger(__name__)

ACOES = {'Solicitar teste': '/teste', 'Renovar acesso': '/renovar',
         'Falar com suporte': '/suporte', 'Minha conta': '/conta'}
BOTOES = {'keyboard': [list(ACOES)[:2], list(ACOES)[2:]], 'resize_keyboard': True}


MENSAGENS = {
    'menu': ('Boas-vindas', 'Olá! Como podemos ajudar?'),
    'conta': ('Resumo da conta', 'Conta: {nome}\nSituação: {situacao}\nVencimento: {vencimento}\nTelas: {telas}'),
    'renovar': ('Renovação', 'Consulte as opções de renovação e pague pelo painel.'),
    'suporte': ('Suporte', 'Converse com a equipe de suporte.'),
    'condicoes': ('Condições do teste', 'Teste de {duracao} min. Telas simultâneas: {telas}. Bibliotecas: {bibliotecas}. Validade do convite (min): {validade}.'),
    'convite': ('Convite disponível', 'Seu convite está pronto.'),
    'fechado': ('Testes desativados', 'Os testes estão fechados no momento.'),
    'utilizado': ('Teste já utilizado', 'Este Telegram já utilizou um teste.'),
    'existente': ('Conta existente', 'Você já tem uma conta. Use Minha conta ou Renovar acesso.'),
    'revogado': ('Convite revogado', 'Seu convite foi revogado. Entre em contato com o suporte.'),
    'bibliotecas': ('Bibliotecas indisponíveis', 'As bibliotecas do teste estão indisponíveis. Fale com o suporte.'),
    'limite': ('Limite de convites', 'O limite de novos convites foi atingido. Tente novamente mais tarde.'),
    'falha': ('Falha ao emitir convite', 'Não foi possível emitir o convite. Fale com o suporte.'),
    'vincular': ('Conta sem vínculo', 'Acesse Minha conta no painel e toque em Vincular Telegram para confirmar sua identidade.'),
    'confirmar': ('Confirmação no chat', '🔐 Confirmação de vínculo\n\nIdentificamos uma solicitação para vincular seu Telegram.\n\n👤 Conta: {usuario}\n⏳ Validade: {validade}\n\nConfirme somente se reconhecer essa solicitação.'),
    'vinculado': ('Conta vinculada', '✅ Conta vinculada com sucesso!\n\nOlá, {usuario}!\n\n👤 Usuário: {usuario}\n📺 Telas: {telas}\n📅 Vencimento: {vencimento}\n⏳ Tempo restante: {tempo_restante}\n{indicador} Status: {situacao}\n\nVocê receberá os avisos da assinatura por aqui.'),
    'conflito': ('Telegram em uso', 'Este Telegram já está vinculado a outra conta.'),
    'expirado': ('Link de vínculo expirado', 'Link inválido ou expirado. Gere outro em Minha conta no painel.'),
}
VARIAVEL = re.compile(r'\{(\w+)\}')


def mensagem(config, chave, **valores):
    personalizado = config.get('AUTO_BOT_MESSAGES', {}).get(chave, '').strip()
    texto = personalizado or MENSAGENS[chave][1]
    return VARIAVEL.sub(lambda m: str(valores[m[1]]), texto)[:4096]


def segredo(config):
    return hmac.new(current_app.secret_key.encode(), config['TELEGRAM_BOT_TOKEN'].encode(),
                    hashlib.sha256).hexdigest()


def endereco(config, endpoint, **kwargs):
    return config['APP_BASE_URL'].rstrip('/') + url_for(endpoint, **kwargs)


def validar_transporte(config):
    """Requisitos do webhook, independentes das opções do menu privado."""
    token = config.get('TELEGRAM_BOT_TOKEN')
    if not isinstance(token, str) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]{20,}', token):
        return 'Confira o Token do Bot na aba Telegram. Copie o token completo fornecido pelo BotFather.'
    url = config.get('APP_BASE_URL')
    erro = 'Configure a URL pública HTTPS do painel.'
    if not isinstance(url, str) or re.search(r'[\s\\?#]', url):
        return erro
    try:
        base = urlsplit(url)
        if (base.scheme != 'https' or not base.hostname or base.username is not None
                or base.port not in (None, 443, 80, 88, 8443)):
            return erro
    except ValueError:
        return erro
    try:
        if not ipaddress.ip_address(base.hostname).is_global:
            return erro
    except ValueError:
        if '.' not in base.hostname or base.hostname.endswith(('.local', '.localhost')):
            return erro


def validar(config):
    textos = config.get('AUTO_BOT_MESSAGES', {})
    if not isinstance(textos, dict):
        return 'Confira as mensagens do autoatendimento.'
    for chave, texto in textos.items():
        if chave not in MENSAGENS or not isinstance(texto, str) or len(texto) > 4096:
            return 'Cada mensagem do autoatendimento pode ter até 4096 caracteres.'
        permitidas = VARIAVEL.findall(MENSAGENS[chave][1])
        if any(nome not in permitidas for nome in VARIAVEL.findall(texto)):
            return f'Confira as variáveis da mensagem “{MENSAGENS[chave][0]}”.'

    for key in ('AUTO_BOT_ENABLED', 'AUTO_BOT_TRIAL'):
        if not isinstance(config.get(key, False), bool):
            return 'Selecione uma opção válida de autoatendimento.'
    if not config.get('AUTO_BOT_ENABLED'):
        return None
    for key in ('TELEGRAM_BOT_TOKEN', 'AUTO_BOT_SUPPORT', 'AUTO_BOT_LIBRARIES', 'APP_BASE_URL'):
        if not isinstance(config.get(key, ''), str):
            return 'Confira os campos de texto do autoatendimento.'
    if erro := validar_transporte(config):
        return erro
    if not re.fullmatch(r'@?[A-Za-z][A-Za-z0-9_]{4,31}', config.get('AUTO_BOT_SUPPORT') or ''):
        return 'Informe o nome de usuário do suporte no Telegram.'
    if config.get('AUTO_BOT_TRIAL'):
        return convites.validar_oferta(config, 'AUTO_BOT')


def link(label, url):
    return {'inline_keyboard': [[{'text': label, 'url': url}]]}


def teste(config, chat, confirmar):
    if not config.get('AUTO_BOT_TRIAL'):
        return mensagem(config, 'fechado'), BOTOES
    if not confirmar:
        return (mensagem(config, 'condicoes', **convites.condicoes(config, 'AUTO_BOT')),
                {'keyboard': [['Confirmar teste'], ['Voltar']], 'resize_keyboard': True})

    def tem_conta():
        return TelegramVinculo.query.filter_by(chat_id=chat).first() or extensions.data_manager.get_user_profile_by_telegram(chat)

    estado, code = convites.emitir(config, 'AUTO_BOT', 'telegram:' + chat, tem_conta, telegram_id=chat)
    if not code:
        logger.info("Telegram: pedido de convite recusado (%s).", estado)
        return mensagem(config, estado), BOTOES
    if estado == 'reutilizado':
        logger.info("Telegram: convite de teste válido reutilizado.")
    else:
        logger.info("Telegram: novo convite de teste emitido.")
    return mensagem(config, 'convite'), link('Ativar meu teste', endereco(config, 'main.claim_invite_page', code=code))


def pedido_de_aprovacao(config, dados):
    dado, codigo, minutos = dados
    nome = dado[:2] + '•••' + dado[-2:] if len(dado) > 5 else dado[:1] + '•••'
    validade = '1 minuto' if minutos == 1 else f'{minutos} minutos'
    texto = mensagem(config, 'confirmar', usuario=nome, validade=validade)
    if nome not in texto:
        texto = f'{nome} · {texto}'[:4096]
    return texto, {'inline_keyboard': [
        [{'text': '✅ Confirmar vínculo', 'callback_data': 'tv:a:' + codigo}],
        [{'text': '❌ Recusar solicitação', 'callback_data': 'tv:r:' + codigo}],
    ]}


def processar_vinculo(config, chat, texto):
    match = re.fullmatch(r'(/start vincular_|/confirmar_)([A-Za-z0-9_-]{32})', texto)
    if not match:
        return None
    codigo = match[2]
    estado, dado = telegram_vinculo.confirmar(config, codigo, chat, match[1] == '/confirmar_')
    return resposta_do_vinculo(config, estado, dado)


def resposta_do_vinculo(config, estado, dado):
    botoes = BOTOES if config.get('AUTO_BOT_ENABLED') else {'remove_keyboard': True}
    if estado == 'aprovar':
        return pedido_de_aprovacao(config, dado)
    if estado == 'repetido':
        return '', None
    if estado == 'falha':
        return 'Não foi possível confirmar agora. Tente novamente.', botoes
    if estado == 'vinculado':
        dados = dados_da_confirmacao(dado, config)
        texto = mensagem(config, estado, usuario=dado.username, **dados)
        if not config.get('AUTO_BOT_MESSAGES', {}).get(estado):
            texto = '\n'.join(linha for linha in texto.split('\n') if not linha.endswith(': '))
        return texto, botoes
    return mensagem(config, estado), botoes


def responder(config, chat, texto):
    comando = ACOES.get(texto, texto)
    if comando in ('/teste', 'Confirmar teste'):
        return teste(config, chat, comando == 'Confirmar teste')
    if comando == '/suporte':
        logger.info("Telegram: opção de suporte solicitada.")
        return mensagem(config, 'suporte'), link('Abrir suporte', 'https://t.me/' + config['AUTO_BOT_SUPPORT'].lstrip('@'))
    if comando not in ('/conta', '/renovar'):
        logger.debug("Telegram: menu principal preparado.")
        return mensagem(config, 'menu'), BOTOES
    vinculo = TelegramVinculo.query.filter_by(chat_id=chat).first()
    perfil = extensions.db.session.get(UserProfile, vinculo.media_user_id) if vinculo else None
    if not telegram_vinculo.confirmado(perfil, vinculo):
        logger.info("Telegram: consulta de conta ou renovação requer vínculo com o painel.")
        return (mensagem(config, 'vincular'),
                link('Abrir Minha conta', endereco(config, 'main.account_page')))
    if comando == '/renovar':
        token = extensions.data_manager.garantir_payment_token(perfil.media_user_id)
        logger.info("Telegram: link de renovação preparado.")
        return mensagem(config, 'renovar'), link(
            'Renovar acesso', endereco(config, 'main.payment_page', token=token))
    logger.info("Telegram: resumo da conta preparado.")
    return mensagem(config, 'conta', **dados_da_conta(perfil)), BOTOES
