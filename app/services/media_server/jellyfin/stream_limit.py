# app/services/media_server/jellyfin/stream_limit.py

"""Limite de telas imposto pelo SERVIDOR, via o plugin StreamLimiter.

O núcleo do Jellyfin não sabe limitar reproduções simultâneas (o
`MaxActiveSessions` limita autenticações — ver `user_manager.clear_session_limits`),
e a ordem de parar depende de o cliente obedecer, coisa que o leitor integrado
da aplicação Android não faz.

Este plugin resolve isso onde nenhuma das duas resolvia: intercepta o PEDIDO
HTTP da mídia (um `IAsyncResourceFilter`) e recusa-o antes de servir um único
byte. Não há cliente que possa ignorar um 4xx no pedido do próprio ficheiro.

O painel continua a ser quem decide o limite de cada pessoa; o que muda é que
passa a haver quem o faça cumprir de verdade. `update_screen_limit()` empurra o
valor para cá, e o `cleanup_job` repõe o que divergir.

⚠️ **"0" quer dizer coisas diferentes dos dois lados.** No painel, 0 é
ILIMITADO. No plugin, 0 apaga o limite próprio do utilizador e passa a valer o
`DefaultMaxStreams` do servidor — que, se estiver definido, é um limite e não a
ausência dele. Não há como dizer "sem limite para esta pessoa" enquanto existir
um padrão; por isso, nesse caso, avisa-se em vez de fingir que ficou aplicado.
"""

import logging
import re
from typing import Any, Dict, List

from flask_babel import gettext as _

from filelock import Timeout

from ....extensions import db
from ....locks import trava_por_chave
from ..listagem import FalhaListagem, classificar
from ..administracao import em_lote, tempo_http
from ....utils.identity import normalize_user_id
from ....utils.log_formatting import describe
from .api_client import JellyfinApiError
from .identity import chave_de
from .plugins import plugin_instalado

logger = logging.getLogger(__name__)

# Como se reconhece o plugin em `GET /Plugins`.
ID_DO_PLUGIN = 'd98fbe02-daf3-4c09-a832-4b4e1d07326c'
NOME_DO_PLUGIN = 'streamlimiter'


def _validar_limites(resposta):
    """Uma entrada ilegível invalida a comparação do conjunto inteiro."""
    if not isinstance(resposta, dict):
        raise FalhaListagem('invalida')
    if 'limits' not in resposta:
        raise FalhaListagem('parcial')
    if not isinstance(resposta['limits'], dict):
        raise FalhaListagem('invalida')
    mapa = {}
    for uid, valor in resposta['limits'].items():
        if not isinstance(uid, str) or not re.fullmatch(
                r'[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', uid, re.I):
            raise FalhaListagem('invalida')
        chave = chave_de(uid)
        if chave in mapa or type(valor) is not int or valor < 0:
            raise FalhaListagem('invalida')
        mapa[chave] = valor
    padrao = resposta.get('defaultMaxStreams')
    return mapa, padrao if type(padrao) is int and padrao >= 0 else None


class JellyfinStreamLimit:
    """Escreve no plugin o limite de telas que o painel decidiu."""

    def __init__(self, connection):
        self.conn = connection

    def esta_disponivel(self, *, incerto=False):
        """O plugin está instalado neste servidor? (com cache — ver `plugins.py`)"""
        return plugin_instalado(
            self.conn, ID_DO_PLUGIN, NOME_DO_PLUGIN, 'jellyfin_stream_limiter',
            "Plugin StreamLimiter encontrado: o limite de telas passa a ser imposto pelo servidor.",
            "O plugin StreamLimiter já não está instalado: o limite de telas volta a ser "
            "imposto apenas pelo painel, e os clientes que ignoram a ordem de parar "
            "deixam de ser travados.", incerto=incerto,
        )

    # =========================================================================
    # ESCRITA
    # =========================================================================

    def definir_limite(self, user_id: Any, telas: int) -> bool:
        """Aplica o limite de UM utilizador. False quando não foi aplicado."""
        if not self.esta_disponivel():
            return False

        identificador = normalize_user_id(user_id)
        if not identificador:
            return False

        telas = max(0, int(telas or 0))
        if telas == 0 and not em_lote():
            self._avisar_se_ha_padrao(identificador)

        try:
            self.conn.api.post(
                '/StreamLimit/SetUserStreamLimit',
                params={'userId': identificador, 'streamsAllowed': telas},
                timeout=tempo_http(), sem_repetir=True,
            )
        except JellyfinApiError as e:
            # 404 é o utilizador não existir no servidor — acontece com um
            # perfil de alguém já removido, e não é um erro do painel.
            nivel = logger.debug if e.status_code == 404 else logger.warning
            nivel(f"O StreamLimiter não aceitou o limite de {identificador}: {describe(e)}")
            return False
        except Exception as e:
            logger.warning(f"Falha ao escrever o limite de {identificador} no StreamLimiter: {describe(e)}")
            return False

        logger.info(
            "Limite de %s tela(s) aplicado no servidor para o utilizador %s.",
            telas or _("sem limite próprio"), identificador,
        )
        return True

    def sincronizar(self, perfis: List[Dict[str, Any]], dados=None) -> Dict[str, Any]:
        """Repõe no plugin os limites que divergirem do painel.

        Corre no `cleanup_job`. Serve para dois casos: o plugin foi instalado
        DEPOIS de os limites já estarem definidos no painel (e ninguém os
        voltaria a escrever sozinho), e alguém mexeu neles na página do plugin.
        O painel é a fonte da verdade — o que estiver diferente é reposto.
        """
        instalado = self.esta_disponivel(incerto=None)
        if instalado is False:
            return {"success": True, "corrigidos": 0}

        atuais, _padrao, motivo = self._resposta_geral() if instalado else (None, None, 'comunicacao')
        if atuais is None:
            return {"success": False, "reason": motivo,
                    "message": _("O plugin não devolveu os limites."), "corrigidos": 0}

        from ...xp.screens import effective_limit, extras
        counts = extras([p.get('media_user_id') for p in perfis or []])
        corrigidos = 0
        for perfil in perfis or []:
            identificador = normalize_user_id(perfil.get('media_user_id'))
            if not identificador:
                continue

            desejado = effective_limit(identificador, int(perfil.get('screen_limit') or 0), counts)
            if atuais.get(chave_de(identificador), 0) == desejado:
                continue
            try:
                with trava_por_chave('acesso', identificador, timeout=0):
                    if dados is not None:
                        db.session.expire_all()
                        atual = dados.get_user_profile(identificador)
                        if not atual or effective_limit(identificador, int(atual.get('screen_limit') or 0)) != desejado:
                            continue
                    if self.definir_limite(identificador, desejado):
                        corrigidos += 1
            except Timeout:
                continue

        return {"success": True, "corrigidos": corrigidos}

    # =========================================================================
    # LEITURA
    # =========================================================================

    def _resposta_geral(self):
        try:
            resposta = self.conn.api.get('/StreamLimit/GetAllStreamLimits', timeout=tempo_http(6),
                                         sem_repetir=True)
            limites, padrao = _validar_limites(resposta)
            return limites, padrao, None
        except Exception as erro:
            motivo = classificar(erro).motivo
            logger.warning("Não foi possível verificar os limites do StreamLimiter (%s).", motivo)
            return None, None, motivo

    def limite_individual(self, uid):
        """None indica leitura inconclusiva. Zero indica ausência de limite próprio."""
        mapa, _, _ = self._resposta_geral()
        return None if mapa is None else mapa.get(chave_de(uid), 0)

    def informar_limites(self, usuarios):
        """Um único retrato do servidor. Ausência de evidência não significa zero."""
        try:
            instalado = self.esta_disponivel(incerto=None)
        except Exception:
            instalado = None
        mapa, padrao, _motivo = self._resposta_geral() if instalado else (None, None, None)
        for usuario in usuarios:
            local = usuario.get('effective_screens', usuario.get('screen_limit')) or 0
            proprio = (mapa or {}).get(chave_de(usuario['id']), 0)
            estado = 'unknown'
            efetivo = None
            if instalado is False:
                estado, efetivo = 'panel', local
            elif mapa is not None:
                if proprio != local:
                    estado = 'pending'
                elif proprio:
                    estado, efetivo = 'individual', proprio
                elif padrao is not None:
                    estado, efetivo = ('inherited' if padrao else 'unlimited'), padrao
            usuario.update(limit_state=estado, effective_limit=efetivo, server_default=padrao)
        return dict(plugin=instalado, default=padrao)

    def _avisar_se_ha_padrao(self, identificador: str) -> None:
        """Um aviso quando "ilimitado" no painel não vai ser ilimitado lá.

        Escrever 0 apaga o limite próprio e devolve a pessoa ao
        `DefaultMaxStreams` do servidor. Se esse padrão existir, ela fica
        limitada — e o painel a dizer "Ilimitado". É preciso dizê-lo.
        """
        _mapa, padrao, _motivo = self._resposta_geral()
        if padrao:
            logger.warning(
                "⚠️ O utilizador %s está como ILIMITADO no painel, mas o StreamLimiter tem um "
                "limite padrão de %s tela(s) e não há como o dispensar para uma pessoa em "
                "concreto. Ele vai continuar limitado pelo padrão. Para o padrão não se "
                "aplicar a ninguém, ponha-o a 0 na página do plugin.",
                identificador, padrao,
            )
