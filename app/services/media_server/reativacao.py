"""Restauração dos pedidos após a volta de uma conta ao servidor de mídia."""

import logging
from functools import wraps

from flask import has_app_context
from filelock import Timeout

from ...extensions import db, scheduler
from ...locks import trava_por_chave
from .. import pendencias

logger = logging.getLogger(__name__)


def serializar_por_conta(func):
    @wraps(func)
    def executar(self, media_user_id, *args, **kwargs):
        with trava_por_chave('acesso', media_user_id):
            if has_app_context():
                db.session.expire_all()
            return func(self, media_user_id, *args, **kwargs)
    return executar


def tentar_importacao(servidor, uid):
    try:
        with trava_por_chave('seerr', uid, timeout=0):
            if not pendencias.iniciar('seerr', uid):
                return
            dados = servidor.data_manager
            perfil = dados.get_user_profile(uid)
            if perfil and perfil.get('media_server_type') and perfil['media_server_type'] != servidor.SERVER_TYPE:
                return
            if (perfil and perfil.get('status') == 'active' and perfil.get('overseerr_access')
                    and not perfil.get('pending_invite_link') and not dados.get_blocked_user(uid)):
                seerr = servidor.requests_manager
                if not seerr or not seerr.enabled:
                    return
                resultado = seerr.import_user({
                    'id': uid, 'username': perfil.get('username'), 'email': perfil.get('email'),
                }, servidor.SERVER_TYPE)
                if not resultado.get('success'):
                    logger.warning("Reimportação no Seerr pendente para %s.", uid)
                    return
            pendencias.concluir('seerr', uid)
            db.session.commit()
    except Timeout:
        return
    except Exception:
        db.session.rollback()
        logger.exception("Falha ao reimportar %s no Seerr. O agendador tentará novamente.", uid)


def reimportar_no_seerr(servidor, perfil):
    # Com o scheduler ativo, a chamada de rede fica fora da renovação.
    if (perfil and perfil.get('overseerr_access') and not perfil.get('pending_invite_link')
            and has_app_context() and not scheduler.running):
        tentar_importacao(servidor, perfil['media_user_id'])


def confirmar_retorno(servidor, dados, perfil):
    """Login, sincronização e aceite concorrem pela mesma transição."""
    if perfil.get('status') != 'inactive' and not perfil.get('pending_invite_link'):
        return perfil
    uid = perfil['media_user_id']
    with trava_por_chave('acesso', uid):
        if has_app_context():
            db.session.expire_all()
        atual = dados.get_user_profile(uid)
        if not atual or (atual.get('status') != 'inactive' and not atual.get('pending_invite_link')):
            return atual
        atualizado = dados.set_user_profile(uid, {
            'status': 'active', 'pending_invite_link': None,
        }, reimportar=True)
        reimportar_no_seerr(servidor, atualizado)
        return atualizado
