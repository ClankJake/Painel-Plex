"""Menu e respostas interativas do autoatendimento no GOWA."""
import json
from dataclasses import dataclass


@dataclass(frozen=True)
class MensagemInterativa:
    texto: str
    botoes: list


# Os IDs viajam no webhook. O texto exibido pelo WhatsApp pode variar.
OPCOES = {
    'painel.conta': ('Minha conta', '1'),
    'painel.site': ('Site de pedidos', '2'),
    'painel.pedidos': ('Meus pedidos', '3'),
    'painel.teste': ('Solicitar teste', 'solicitar teste'),
    'painel.pagamento': ('Link de pagamento', '5'),
}
CONFIRMAR = 'painel.confirmar_teste'


def ativos(config):
    return config.get('WHATSAPP_PROVIDER') == 'gowa' and config.get('WHATSAPP_GOWA_BUTTONS') is True


def menu(config, texto):
    linhas = [{'id': chave, 'title': titulo} for chave, (titulo, _) in OPCOES.items()
              if chave != 'painel.teste' or config.get('WHATSAPP_AUTO_TRIAL')]
    return MensagemInterativa(texto, [{'name': 'single_select', 'params': {
        'title': 'Escolher opção', 'sections': [{'title': 'Autoatendimento', 'rows': linhas}],
    }}])


def confirmacao(texto):
    return MensagemInterativa(texto, [{'name': 'quick_reply', 'params': {
        'id': CONFIRMAR, 'display_text': 'Confirmar teste',
    }}])


def _id_da_resposta(dados):
    selecao = dados.get('selection')
    if isinstance(selecao, dict) and selecao.get('selected_id'):
        return selecao['selected_id']
    resposta = dados.get('interactive_reply')
    if not isinstance(resposta, dict):
        return None
    if resposta.get('kind') in ('button', 'list', 'template_button'):
        return resposta.get('id')
    if resposta.get('kind') != 'native_flow' or resposta.get('name') not in ('quick_reply', 'single_select'):
        return None
    bruto = resposta.get('response_json')
    if not isinstance(bruto, str) or len(bruto) > 16384:
        return None
    try:
        parametros = json.loads(bruto)
    except (ValueError, RecursionError):
        return None
    return parametros.get('id') if isinstance(parametros, dict) else None


def comando_do_clique(dados):
    identificador = _id_da_resposta(dados)
    if identificador == CONFIRMAR:
        return 'confirmar teste'
    if isinstance(identificador, str) and identificador in OPCOES:
        return OPCOES[identificador][1]
