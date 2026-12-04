"""Menu privado do bot de autoatendimento."""
import hashlib
import logging
import hmac
import re
from urllib.parse import urlsplit

from flask import current_app, url_for
from sqlalchemy.exc import IntegrityError

from .. import extensions
from ..models import TelegramVinculo, UserProfile, agora_utc
from . import convites_autoatendimento as convites
from .resumo_da_conta import dados_da_conta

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
    'confirmar': ('Confirmação no painel', 'Volte ao painel para confirmar o vínculo.'),
    'vinculado': ('Conta vinculada', 'Conta vinculada. Escolha uma opção.'),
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
    try:
        base = urlsplit(config.get('APP_BASE_URL') or '')
        base.port  # Valida também uma porta explícita.
    except ValueError:
        return 'Confira a URL pública HTTPS do painel.'
    if base.scheme != 'https' or not base.hostname or base.query or base.fragment or base.username:
        return 'Configure a URL pública HTTPS do painel.'
    token = config.get('TELEGRAM_BOT_TOKEN') or ''
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}', token):
        return 'Confira o Token do Bot na aba Telegram. Copie o token completo fornecido pelo BotFather.'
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


def vincular_chat_confirmado(media_user_id, chat, desafio=None):
    """Grava a prova do chat e o destinatário de notificações na mesma transação."""
    session = extensions.db.session
    dono = extensions.data_manager.get_user_profile_by_telegram(chat)
    if dono and dono['media_user_id'] != media_user_id:
        return 'conflito'
    try:
        if desafio:
            consumido = TelegramVinculo.query.filter(
                TelegramVinculo.media_user_id == media_user_id, TelegramVinculo.desafio == desafio,
                TelegramVinculo.validade > agora_utc()
            ).update({'chat_id': chat, 'desafio': None, 'validade': None}, synchronize_session=False)
            if not consumido:
                session.rollback()
                return 'expirado'
        else:
            vinculo = session.get(TelegramVinculo, media_user_id)
            if vinculo and vinculo.chat_id and vinculo.chat_id != chat:
                return 'conflito'
            if not vinculo:
                vinculo = TelegramVinculo(media_user_id=media_user_id)
                session.add(vinculo)
            vinculo.chat_id = chat
            vinculo.desafio = vinculo.validade = None
        perfil = session.get(UserProfile, media_user_id)
        if not perfil:
            session.rollback()
            return 'expirado'
        perfil.telegram_user = chat
        session.commit()
    except IntegrityError:
        session.rollback()
        return 'conflito'
    logger.info("Telegram: vínculo confirmado e contato salvo no perfil.")
    return 'vinculado'


def confirmar_vinculo(config, chave, chat):
    digest = hashlib.sha256(chave.encode()).hexdigest()
    desafio = TelegramVinculo.query.filter_by(desafio=digest).first()
    if desafio:
        resultado = vincular_chat_confirmado(desafio.media_user_id, chat, desafio=digest)
        if resultado == 'vinculado':
            return mensagem(config, 'vinculado'), BOTOES
        if resultado == 'conflito':
            logger.info("Telegram: vínculo recusado: chat já associado a outra conta.")
            return mensagem(config, 'conflito'), BOTOES
    logger.info("Telegram: pedido de vínculo recusado: link inválido ou expirado.")
    return mensagem(config, 'expirado'), BOTOES


def responder(config, chat, texto):
    if texto.startswith('/start vincular_'):
        return confirmar_vinculo(config, texto.removeprefix('/start vincular_'), chat)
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
    if not perfil:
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
