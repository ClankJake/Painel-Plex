"""Consulta dos grupos e validação dos destinos de WhatsApp do boletim."""
import re
from urllib.parse import quote

import requests

from .gowa import cabecalhos
from .notifier_manager import NotifierManager

GRUPO = r'[0-9]+(?:-[0-9]+)?@g\.us'
DESTINO = GRUPO + r'|[0-9]+@newsletter'


def disponivel(config):
    provedor = config.get('WHATSAPP_PROVIDER', 'evolution')
    return bool(config.get('WHATSAPP_ENABLED') is True and config.get('WHATSAPP_API_URL')
                and (provedor in ('gowa', 'waha') or
                     (provedor == 'evolution' and config.get('WHATSAPP_INSTANCE'))))


def telefone(valor, config):
    if not isinstance(valor, str) or not re.fullmatch(r'\+?[0-9 ().-]+', valor.strip()):
        return None
    numero = NotifierManager.normalize_phone(valor, config)
    return numero if numero and re.fullmatch(r'[1-9][0-9]{7,14}', numero) else None


def _consultar(config):
    base = config['WHATSAPP_API_URL'].strip().rstrip('/')
    chave = (config.get('WHATSAPP_API_KEY') or '').strip()
    sessao = (config.get('WHATSAPP_INSTANCE') or '').strip()
    provedor = config.get('WHATSAPP_PROVIDER', 'evolution')
    if provedor == 'gowa':
        url = f'{base}/user/my/groups'
        headers = cabecalhos(chave)
        if sessao:
            headers['X-Device-Id'] = sessao
        params = {}
    elif provedor == 'waha':
        url = f"{base}/api/{quote(sessao or 'default', safe='')}/groups"
        headers = {'X-Api-Key': chave} if chave else {}
        params = {'exclude': 'participants'}
    else:
        url = f"{base}/group/fetchAllGroups/{quote(sessao, safe='')}"
        headers = {'apikey': chave}
        params = {'getParticipants': 'false'}

    resposta = requests.get(url, params=params, headers=headers, timeout=(4, 15), allow_redirects=False)
    if resposta.status_code != 200:
        raise requests.HTTPError('Falha ao listar grupos', response=resposta)
    dados = resposta.json()
    if provedor == 'gowa':
        dados = dados['results']
        if isinstance(dados, dict):
            dados = dados['data']
    elif provedor == 'waha' and isinstance(dados, dict):
        # Alguns motores retornam um mapa indexado pelo ID do grupo.
        dados = [dict(grupo, id=jid) for jid, grupo in dados.items()
                 if isinstance(grupo, dict) and re.fullmatch(GRUPO, jid)]
    if not isinstance(dados, list):
        raise ValueError('Formato inesperado da lista de grupos')
    return dados


def listar_grupos(config):
    """Expõe apenas o nome e o ID, mesmo quando a API devolve participantes."""
    grupos = {}
    for grupo in _consultar(config):
        if not isinstance(grupo, dict):
            continue
        jid = grupo.get('id') or grupo.get('jid') or grupo.get('JID')
        if isinstance(jid, dict):
            jid = jid.get('_serialized')
        if not isinstance(jid, str) or not re.fullmatch(GRUPO, jid):
            continue
        nome = grupo.get('subject') or grupo.get('name') or grupo.get('Name')
        grupos[jid] = (nome.strip() if isinstance(nome, str) else '') or jid
    return sorted((dict(id=jid, nome=nome) for jid, nome in grupos.items()),
                  key=lambda grupo: grupo['nome'].casefold())
