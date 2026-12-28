"""Somente uma leitura integral pode servir de base para retirar acessos."""
import json
from contextlib import contextmanager
from hashlib import sha256
from time import time

from filelock import Timeout as TravaOcupada
from requests.exceptions import Timeout

from ...extensions import cache
from ...locks import trava_por_chave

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


@contextmanager
def consultar_pagina(servidor, config, forcar=False):
    """Só quem realizou a leitura pode reconciliar. Os demais apenas exibem.

    O cache e a trava usam o volume de configuração comum aos workers. Sem
    identidade confiável é mais seguro não compartilhar a leitura.
    """
    inicio = time()
    if not getattr(servidor, 'get_server_identifier', lambda: None)():
        yield consultar(servidor, force_refresh=True), True, inicio
        return
    chave = 'diretorio:' + identidade_servidor(servidor, config)
    try:
        with trava_por_chave('diretorio', chave, timeout=20):
            anterior = cache.get(chave)
            if not anterior or (forcar and anterior[0] < inicio):
                usuarios = consultar(servidor, force_refresh=True)
                if chave != 'diretorio:' + identidade_servidor(servidor, config):
                    raise FalhaListagem('parcial')
                if anterior:
                    cache.delete(chave)
                fim = time()
                # O produtor mantém apenas a trava deste diretório enquanto
                # reconcilia. Uma exceção no bloco impede a publicação.
                yield usuarios, True, fim
                # A atualização manual que esperou por esta reconciliação
                # também pode reutilizá-la. Preserve a hora real da leitura.
                campos = ('id', 'username', 'email', 'thumb', 'is_admin', 'is_disabled')
                diretorio = [{k: u[k] for k in campos if k in u} for u in usuarios]
                cache.set(chave, (time(), diretorio, fim), timeout=20)
                return
        # A apresentação dos leitores não precisa segurar a trava.
        yield validar_lista(anterior[1]), False, anterior[-1] if len(anterior) == 3 else anterior[0]
    except TravaOcupada:
        raise FalhaListagem('timeout') from None


def lista_opcional(diretorio):
    """Consultas auxiliares de uma conta ou de avatares toleram indisponibilidade."""
    try:
        return diretorio.list_users()
    except FalhaListagem:
        return None
