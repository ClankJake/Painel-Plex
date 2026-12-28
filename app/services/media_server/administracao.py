"""Operações administrativas em contas existentes, com resultado por usuário."""
import json
from hashlib import sha256
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from time import monotonic

from filelock import Timeout
from flask import current_app

from ...config import load_or_create_config
from ...extensions import db
from ...locks import trava_por_chave
from ...utils.identity import normalize_user_id, same_user


def salvar_limite(dados, uid, telas, plugin=None):
    if type(telas) is not int or not 0 <= telas <= 6:
        return dict(success=False, reason='invalid_limit')
    try:
        if not dados.get_user_profile(uid):
            return dict(success=False, reason='missing_profile')
        salvo = dados.set_user_profile(uid, {'screen_limit': telas})
        if not salvo or salvo.get('screen_limit') != telas:
            return dict(success=False, reason='persistence')
    except Exception:
        return dict(success=False, reason='persistence')

    if plugin is None:
        return dict(success=True, reason='applied')
    try:
        disponivel = plugin.esta_disponivel(incerto=None)
        if disponivel is False:
            return dict(success=True, reason='plugin_absent')
        if disponivel and plugin.definir_limite(uid, telas):
            return dict(success=True, reason='applied')
    except Exception:
        pass
    # O cleanup_job sincroniza divergências. Pagamentos também verificam
    # success antes de concluir a pendência do recibo.
    return dict(success=False, reason='plugin_unreachable', pending=True)


def atualizar_limite(servidor, dados, uid, telas):
    resultado = servidor.update_screen_limit(uid, telas)
    if isinstance(resultado, dict):
        return resultado
    # Fachadas antigas não retornavam nada em caso de sucesso.
    salvo = (dados.get_user_profile(uid) or {}).get('screen_limit') == telas
    if resultado is False and salvo:
        return dict(success=False, reason='plugin_unreachable', pending=True)
    return dict(success=salvo, reason='applied' if salvo else 'persistence')


def administrador(usuario, config, operador):
    return (usuario.get('is_admin') or same_user(usuario['id'], operador)
            or same_user(usuario['id'], config.get('ADMIN_USER_ID'))
            or usuario.get('username') == config.get('ADMIN_USER'))


def elegivel(perfil, tipo):
    return (perfil and perfil.get('status') == 'active' and not perfil.get('is_admin')
            and not perfil.get('pending_invite_link')
            and (not perfil.get('media_server_type') or perfil['media_server_type'] == tipo))


def versao_perfil(perfil, bibliotecas):
    campos = ('media_server_type', 'status', 'last_reactivation_time', 'pending_invite_link')
    campos += ('libraries', 'allow_downloads') if bibliotecas else ('screen_limit', 'expiration_date', 'trial_end_date')
    # A chave do convite e os valores do plano nunca saem na resposta da prévia.
    valores = [perfil.get(c) for c in campos]
    return sha256(json.dumps(valores, default=str).encode()).hexdigest()


def selecionar(usuarios, dados, config, operador, tipo, repetir, *, bibliotecas=False):
    perfis = {normalize_user_id(p['media_user_id']): p for p in dados.get_all_user_profiles()}
    bloqueados = {normalize_user_id(uid) for uid in dados.get_blocked_users_dict()}
    versoes = {}
    for u in usuarios:
        uid = normalize_user_id(u['id'])
        if repetir is not None and uid not in repetir:
            continue
        if administrador(u, config, operador) or u.get('is_disabled') or uid in bloqueados:
            continue
        if elegivel(perfis.get(uid), tipo):
            versoes[uid] = versao_perfil(perfis[uid], bibliotecas)
    return versoes, (len(repetir) if repetir is not None else len(usuarios)) - len(versoes)


def alvos_do_diretorio(diretorio, tipo):
    """Compatibilidade com quem pede a atualização diretamente pela fachada."""
    diretorio.invalidate_user_cache()
    return selecionar(diretorio.list_users(), diretorio.data_manager, load_or_create_config(), None, tipo, None, bibliotecas=True)


def executar_lote(ids, ignorados, dados, tipo, aplicar, *, versoes=None, bibliotecas=False):
    """Cada tarefa usa uma sessão própria. Nunca transportar objetos ORM entre threads."""
    app = current_app._get_current_object()
    prazo = monotonic() + 45

    def executar(uid):
        if monotonic() >= prazo:
            return 'timeout'
        try:
            with app.app_context(), trava_por_chave('acesso', uid, timeout=0):
                # Sessão da tarefa, depois de adquirir a mesma trava usada por
                # pagamentos, upgrades, reativações e edições individuais.
                db.session.expire_all()
                atual = dados.get_user_profile(uid)
                if versoes is not None and (not atual or versao_perfil(atual, bibliotecas) != versoes[uid]):
                    return 'profile_changed'
                if not elegivel(atual, tipo) or dados.get_blocked_user(uid):
                    return 'skipped'
                resultado = aplicar(uid)
                if resultado.get('success') is True:
                    return 'plugin_absent' if resultado.get('reason') == 'plugin_absent' else 'applied'
                if resultado.get('reason') in ('plugin_unreachable', 'persistence', 'missing_profile'):
                    return resultado['reason']
                return 'rejected'
        except Timeout:
            return 'busy'
        except Exception:
            return 'failed'

    if len(ids) > 1:
        with ThreadPoolExecutor(max_workers=4) as pool:
            estados = list(pool.map(executar, ids))
    else:
        estados = list(map(executar, ids))

    totais = Counter(estados)
    atualizados = totais['applied'] + totais['plugin_absent']
    problemas = [dict(id=uid, reason=estado) for uid, estado in zip(ids, estados)
                 if estado not in ('applied', 'plugin_absent', 'skipped')]
    falhas = [p for p in problemas if p['reason'] != 'profile_changed']
    return dict(success=bool(atualizados and not problemas), partial=bool(atualizados and problemas),
                conflicts=totais['profile_changed'], issues=problemas,
                eligible=len(ids), processed=len(ids) - totais['skipped'] - totais['timeout'],
                updated=atualizados, skipped=ignorados + totais['skipped'], failed=len(falhas),
                failures=falhas, pending=totais['plugin_unreachable'], plugin_absent=totais['plugin_absent'])
