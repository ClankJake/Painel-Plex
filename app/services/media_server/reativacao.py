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


def serializar_seerr(func):
    @wraps(func)
    def executar(self, *args, **kwargs):
        uid = args[0] if args else kwargs.get('media_user_id', kwargs.get('user_id'))
        with trava_por_chave('seerr', uid):
            if has_app_context():
                db.session.expire_all()
            return func(self, *args, **kwargs)
    return executar


def alterar_acesso(dados, seerr, uid, acesso, usuario, tipo):
    """Chamado sob a mesma trava usada pelas tentativas do agendador."""
    if acesso:
        if dados.get_blocked_user(uid):
            return {'success': False, 'message': 'Usuário bloqueado.'}
        resultado = seerr.import_user(usuario, tipo)
        if resultado.get('success'):
            perfil = dados.definir_permissao_seerr(uid, True)
            if not perfil['overseerr_access']:
                _remover(seerr, uid, usuario)
                return {'success': False, 'message': 'Usuário bloqueado.'}
        return resultado
    dados.definir_permissao_seerr(uid, False)
    return _remover(seerr, uid, usuario)


def _remover(seerr, uid, perfil):
    resultado = seerr.remove_user(perfil.get('email'), username=perfil.get('username'))
    if resultado.get('success'):
        pendencias.concluir('seerr_remover', uid)
        db.session.commit()
    return resultado


def tentar_importacao(servidor, uid):
    try:
        with trava_por_chave('seerr', uid, timeout=0):
            remover = pendencias.iniciar('seerr_remover', uid)
            if not remover and not pendencias.iniciar('seerr', uid):
                return
            dados = servidor.data_manager
            perfil = dados.get_user_profile(uid)
            if perfil and perfil.get('media_server_type') and perfil['media_server_type'] != servidor.SERVER_TYPE:
                return
            seerr = servidor.requests_manager
            if not seerr or not seerr.enabled:
                return
            if remover:
                if perfil and (not perfil.get('overseerr_access') or dados.get_blocked_user(uid)):
                    _remover(seerr, uid, perfil)
                    return
                pendencias.concluir('seerr_remover', uid)
            elif (perfil and perfil.get('status') == 'active' and perfil.get('overseerr_access')
                    and not perfil.get('pending_invite_link') and not dados.get_blocked_user(uid)):
                resultado = seerr.import_user({
                    'id': uid, 'username': perfil.get('username'), 'email': perfil.get('email'),
                }, servidor.SERVER_TYPE)
                # O bloqueio local não espera o HTTP. Uma revogação no meio da
                # chamada exige compensação, inclusive se o processo reiniciar.
                db.session.expire_all()
                if pendencias.existe('seerr_remover', uid):
                    _remover(seerr, uid, perfil)
                    return
                if not resultado.get('success'):
                    logger.warning("Reimportação no Seerr pendente para %s.", uid)
                    return
                pendencias.concluir('seerr', uid)
            else:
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
