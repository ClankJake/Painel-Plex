"""Somente uma leitura integral pode servir de base para retirar acessos."""
import json
from hashlib import sha256

from requests.exceptions import Timeout

from ...utils.identity import normalize_user_id


def identidade_servidor(servidor, config):
    tipo = getattr(servidor, 'SERVER_TYPE', config.get('MEDIA_SERVER_TYPE', 'plex'))
    identificador = getattr(servidor, 'get_server_identifier', lambda: None)()
    campos = ('JELLYFIN_URL', 'JELLYFIN_API_KEY') if tipo == 'jellyfin' else ('PLEX_URL', 'PLEX_TOKEN')
    valores = [tipo, identificador, *(config.get(c) for c in campos)]
    return sha256(json.dumps(valores, default=str).encode()).hexdigest()


class FalhaListagem(Exception):
    """Erro público sem URL, credenciais ou corpo da resposta do servidor."""

    def __init__(self, motivo):
        super().__init__(motivo)
        self.motivo = motivo
        self.http = {'timeout': 504, 'comunicacao': 503}.get(motivo, 502)


def classificar(erro):
    if isinstance(erro, FalhaListagem):
        return erro
    codigo = getattr(erro, 'status_code', None) or getattr(getattr(erro, 'response', None), 'status_code', None)
    if isinstance(erro, (Timeout, TimeoutError)) or codigo in (408, 504):
        return FalhaListagem('timeout')
    if codigo in (401, 403):
        return FalhaListagem('autenticacao')
    if codigo == 206:
        return FalhaListagem('parcial')
    if isinstance(erro, (KeyError, AttributeError, ValueError, TypeError)):
        return FalhaListagem('invalida')
    return FalhaListagem('comunicacao')


def validar_lista(usuarios):
    if usuarios is None:
        raise FalhaListagem('comunicacao')
    if not isinstance(usuarios, list):
        raise FalhaListagem('invalida')
    vistos = set()
    for usuario in usuarios:
        if not isinstance(usuario, dict) or type(usuario.get('id')) not in (str, int):
            raise FalhaListagem('invalida')
        uid = normalize_user_id(usuario['id'])
        nome = usuario.get('username')
        if not uid or uid in vistos or not isinstance(nome, str) or not nome.strip():
            raise FalhaListagem('invalida')
        vistos.add(uid)
    return usuarios


def consultar(servidor, **opcoes):
    """Inclui servidores antigos que ainda podem devolver None ou lançar erros de rede."""
    try:
        return validar_lista(servidor.get_all_users(**opcoes))
    except Exception as erro:
        raise classificar(erro) from None


def lista_opcional(diretorio):
    """Consultas auxiliares de uma conta ou de avatares toleram indisponibilidade."""
    try:
        return diretorio.list_users()
    except FalhaListagem:
        return None
