"""Regras de conteúdo aplicadas antes da assinatura e novamente no transporte."""
from difflib import get_close_matches
import json
import re

from flask_babel import gettext as _

from ..notifier_manager import _PLACEHOLDER_RE
from .encaminhamento import individual

PUBLICAS = {'greeting', 'server_name', 'date_time'}
FINANCEIRAS = {'payment_link', 'paymentlink', 'price', 'date', 'days_left', 'plan_name', 'planname'}
PESSOAIS = {'name', 'username', 'email', 'phone_number', 'media_user_id', 'discord_user_id',
            'telegram_id', 'telegram_user'}
VARIAVEIS = tuple(sorted(PUBLICAS | FINANCEIRAS | PESSOAIS))
LINKS = {'payment_link', 'paymentlink'}


class Invalida(ValueError):
    pass


def campos(texto, modelo=False):
    nomes = set(_PLACEHOLDER_RE.findall(texto))
    nomes.update(re.findall(r'\{([\w.-]+)\}', texto))
    if modelo:
        nomes.discard('message')
    for nome in sorted(nomes - set(VARIAVEIS)):
        sugestao = get_close_matches(nome, VARIAVEIS, n=1)
        aviso = _('Variável desconhecida: {%(nome)s}.', nome=nome[:64])
        if sugestao:
            aviso += ' ' + _('Você quis dizer {%(nome)s}?', nome=sugestao[0])
        raise Invalida(aviso)
    return nomes


def restricoes(canal, config, modelo, mensagem, titulo, rota):
    """Retorna campos expostos indevidamente. A única exceção é a menção técnica."""
    if canal == 'discord' and '{discord_user_id}' in modelo:
        # O ID não pode escapar para outros campos do JSON, como a URL de um embed.
        try:
            payload = json.loads(modelo)
        except ValueError:
            payload = None
        if isinstance(payload, dict) and isinstance(payload.get('content'), str):
            payload['content'] = re.sub(r'<@!?\{discord_user_id\}>', '', payload['content'])
            modelo = json.dumps(payload)
    privados = (campos(modelo, True) | campos(titulo, True) | campos(mensagem)) - PUBLICAS
    if canal == 'discord':
        return privados
    if individual(config, canal):
        if not rota:
            return privados or {'message'}
    elif canal == 'webhook':
        return privados
    return set()


def resumo_push():
    return dict(title=_('Aviso do servidor'), body=_('Acesse sua conta para consultar seus dados.'))


def catalogo_variaveis():
    """Metadados no idioma da requisição, com as mesmas categorias da validação."""
    descricoes = {
        'greeting': (_('Saudação conforme o horário do painel'), _('Bom dia')),
        'server_name': (_('Nome curto do servidor de mídia'), 'Plex'),
        'date_time': (_('Data e hora do envio no fuso do painel'), '12/05/2026 09:30'),
        'name': (_('Nome do perfil ou, na ausência, nome de usuário'), 'Ana'),
        'username': (_('Nome de usuário no servidor de mídia'), 'ana'),
        'email': (_('E-mail do servidor ou do perfil'), 'ana@example.org'),
        'phone_number': (_('Telefone normalizado com código do país'), '5500000000000'),
        'media_user_id': (_('ID do usuário no Plex ou Jellyfin'), '123'),
        'discord_user_id': (_('ID do Discord. No modelo compartilhado, apenas para menção técnica.'), '456'),
        'telegram_id': (_('ID da conversa privada do Telegram'), '789'),
        'telegram_user': (_('Nome no Telegram ou ID da conversa vinculada'), 'ana'),
        'payment_link': (_('Link individual para renovação'), 'https://example.org/renovar'),
        'price': (_('Preço de renovação do plano ou preço padrão'), 'R$ 29,90'),
        'date': (_('Data de vencimento no fuso do painel'), '19/05/2026'),
        'days_left': (_('Dias até o vencimento, indisponível após vencer'), '7'),
        'plan_name': (_('Plano conforme o limite de telas'), _('2 Telas')),
    }
    for alias, nome in [('paymentlink', 'payment_link'), ('planname', 'plan_name')]:
        descricoes[alias] = (_('Equivalente a {%(nome)s}', nome=nome), descricoes[nome][1])
    restrita = _('Somente em canais individuais. Web Push exibe um resumo protegido.')
    return [dict(name=nome, description=descricoes[nome][0], example=descricoes[nome][1],
                 category=categoria, restriction=_('Todos os canais') if nome in PUBLICAS else restrita)
            for grupo, categoria in [(PUBLICAS, _('Gerais')), (PESSOAIS, _('Dados do usuário')),
                                     (FINANCEIRAS, _('Assinatura e pagamento'))]
            for nome in VARIAVEIS if nome in grupo]
