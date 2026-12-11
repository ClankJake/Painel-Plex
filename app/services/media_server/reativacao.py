"""Restauração dos pedidos após a volta de uma conta ao servidor de mídia."""

import logging

logger = logging.getLogger(__name__)


def reimportar_no_seerr(servidor, perfil):
    """A remoção mantém a permissão local, mas pode apagar a conta no Seerr."""
    if not perfil or not perfil.get('overseerr_access') or perfil.get('pending_invite_link'):
        return

    identificador = perfil.get('media_user_id')
    try:
        seerr = servidor.requests_manager
        if not seerr or not seerr.enabled or not identificador:
            return
        if servidor.data_manager.get_blocked_user(identificador):
            return

        resultado = seerr.import_user({
            'id': identificador,
            'username': perfil.get('username'),
            'email': perfil.get('email'),
        }, servidor.SERVER_TYPE)
        if not resultado.get('success'):
            logger.warning("Não foi possível reimportar o usuário %s no Seerr após a reativação: %s",
                           identificador, resultado.get('message'))
    except Exception:
        # O Seerr pode estar indisponível mesmo com o servidor de mídia funcionando.
        logger.exception("Falha ao reimportar o usuário %s no Seerr após a reativação.", identificador)


def confirmar_retorno(servidor, dados, perfil):
    """Confirma o retorno detectado pelo login ou pela lista de usuários."""
    if perfil.get('status') != 'inactive' and not perfil.get('pending_invite_link'):
        return perfil

    atualizado = dados.set_user_profile(perfil['media_user_id'], {
        'status': 'active', 'pending_invite_link': None,
    })
    reimportar_no_seerr(servidor, atualizado)
    return atualizado
