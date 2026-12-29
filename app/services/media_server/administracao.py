"""Operações administrativas em contas existentes, com resultado por usuário."""
import json
import logging
import secrets
from apscheduler.jobstores.base import JobLookupError
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
from time import monotonic

from filelock import Timeout
from flask import current_app
from requests.exceptions import RequestException, Timeout as TempoHTTP

from ...config import load_or_create_config
from ...extensions import db
from ...locks import trava_por_chave
from ...utils.identity import normalize_user_id, same_user


logger = logging.getLogger(__name__)


class AssinaturaAlterada(Exception):
    """A decisão administrativa não corresponde mais ao perfil apresentado."""


class ConfirmacaoNecessaria(Exception):
    """A operação pode substituir um período já concedido."""


def _remover_agendamento(agenda, job_id):
    if job_id:
        try:
            agenda.remove_job(job_id)
        except JobLookupError:
            pass
        except Exception:
            # Os dois jobs conferem o perfil sob a trava antes de bloquear.
            logger.warning("Não foi possível remover uma tarefa de vencimento obsoleta.")


@contextmanager
def agendar_vencimento(agenda, uid, anterior, campos, data):
    """Sob a trava de acesso, conservar a tarefa anterior até o commit local."""
    from ...scheduler import end_subscription_job

    novo = f"sub_end_{uid}_{secrets.token_hex(8)}" if data else None
    campos['expiration_job_id'] = novo
    if data:
        campos.update(trial_end_date=None, trial_job_id=None)
    try:
        if novo:
            agenda.add_job(id=novo, func=end_subscription_job, args=[uid], trigger='date',
                           run_date=data, misfire_grace_time=3600)
        yield
    except Exception:
        # Um erro de conexão durante o commit pode deixar o resultado incerto.
        # Só cancelar a nova tarefa se o perfil não a adotou.
        db.session.rollback()
        if novo:
            from ...models import UserProfile
            perfil = db.session.get(UserProfile, uid, populate_existing=True)
            if not perfil or perfil.expiration_job_id != novo:
                _remover_agendamento(agenda, novo)
        raise
    _remover_agendamento(agenda, anterior.get('expiration_job_id'))
    if data:
        _remover_agendamento(agenda, anterior.get('trial_job_id'))


_prazo = ContextVar('prazo_lote', default=None)
PRAZO_LOTE = 45


@contextmanager
def tempo_de_lote():
    token = _prazo.set(monotonic() + PRAZO_LOTE)
    try:
        yield
    finally:
        _prazo.reset(token)


def em_lote():
    return _prazo.get() is not None


def tempo_http(padrao=15):
    prazo = _prazo.get()
    if prazo is None:
        return padrao
    restante = prazo - monotonic()
    if restante <= 0:
        raise TimeoutError()
    return min(restante, 8, padrao)


def falha_remota(erro, *, enviado):
    codigo = getattr(erro, 'status_code', None) or getattr(getattr(erro, 'response', None), 'status_code', None)
    if enviado:
        # O servidor pode ter aceitado a alteração antes de a conexão cair.
        recusado = isinstance(codigo, int) and 400 <= codigo < 500 and codigo != 408
        motivo = 'rejected' if recusado else 'remote_unknown'
    else:
        motivo = 'timeout' if isinstance(erro, (TimeoutError, TempoHTTP)) else 'communication'
    return dict(success=False, reason=motivo)


def persistir_bibliotecas(dados, uid, titulos, downloads):
    """Só depois do aceite remoto. Nunca repetir o POST como compensação."""
    try:
        campos = {'libraries': json.dumps(titulos)}
        if type(downloads) is bool:
            campos['allow_downloads'] = downloads
        if dados.get_user_profile(uid) is not None:
            salvo = dados.set_user_profile(uid, campos)
            if salvo and all(salvo.get(k) == v for k, v in campos.items()):
                return dict(success=True, reason='applied')
    except Exception:
        db.session.rollback()
    return dict(success=False, reason='local_pending', pending=True)


def vencimento_com_dias(vencimento, days, now):
    """Mesma regra para dias de indicação e resgates da loja."""
    from datetime import datetime, timedelta
    try:
        base = datetime.fromisoformat(vencimento)
        if base.tzinfo is None:
            base = base.replace(tzinfo=now.tzinfo)
        base = base.astimezone(now.tzinfo)
    except (TypeError, ValueError):
        base = now
    return max(base, now) + timedelta(days=int(days))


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
        from ..xp.screens import effective_limit
        if disponivel and plugin.definir_limite(uid, effective_limit(uid, telas)):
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


def selecionar(usuarios, dados, config, operador, tipo, originais=None, *, bibliotecas=False):
    perfis = {normalize_user_id(p['media_user_id']): p for p in dados.get_all_user_profiles()}
    bloqueados = {normalize_user_id(uid) for uid in dados.get_blocked_users_dict()}
    versoes = {}
    for u in usuarios:
        uid = normalize_user_id(u['id'])
        if originais is not None and uid not in originais:
            continue
        if administrador(u, config, operador) or u.get('is_disabled') or uid in bloqueados:
            continue
        if elegivel(perfis.get(uid), tipo):
            versoes[uid] = versao_perfil(perfis[uid], bibliotecas)
    conflitos = set()
    if originais is not None:
        # Inclusive quem saiu do diretório ou passou a ter um convite pendente.
        conflitos = {uid for uid, anterior in originais.items()
                     if uid not in perfis or versao_perfil(perfis[uid], bibliotecas) != anterior}
        versoes = {uid: originais[uid] for uid in versoes if uid not in conflitos}
    total = len(originais) if originais is not None else len(usuarios)
    return versoes, total - len(versoes) - len(conflitos), conflitos


def alvos_do_diretorio(diretorio, tipo):
    """Compatibilidade com quem pede a atualização diretamente pela fachada."""
    diretorio.invalidate_user_cache()
    versoes, ignorados, _ = selecionar(diretorio.list_users(), diretorio.data_manager,
                                       load_or_create_config(), None, tipo, bibliotecas=True)
    return versoes, ignorados


def executar_lote(ids, ignorados, dados, tipo, aplicar, *, versoes=None, bibliotecas=False):
    """Cada tarefa usa uma sessão própria. Nunca transportar objetos ORM entre threads."""
    app = current_app._get_current_object()
    inicio = monotonic()
    prazo = _prazo.get() or inicio + PRAZO_LOTE

    def executar(uid):
        if monotonic() >= prazo:
            return 'not_started'
        token = _prazo.set(prazo)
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
                if monotonic() >= prazo:
                    return 'not_started'
                resultado = aplicar(uid)
                if resultado.get('success') is True:
                    return 'plugin_absent' if resultado.get('reason') == 'plugin_absent' else 'applied'
                if resultado.get('reason') in ('plugin_unreachable', 'persistence', 'missing_profile',
                                               'timeout', 'communication', 'local_pending', 'remote_unknown'):
                    return resultado['reason']
                return 'rejected'
        except Timeout:
            return 'busy'
        except (RequestException, TimeoutError) as erro:
            return falha_remota(erro, enviado=bibliotecas)['reason']
        except Exception:
            return 'remote_unknown' if bibliotecas else 'failed'
        finally:
            _prazo.reset(token)

    if len(ids) > 1:
        with ThreadPoolExecutor(max_workers=4) as pool:
            estados = list(pool.map(executar, ids))
    else:
        estados = list(map(executar, ids))

    totais = Counter(estados)
    atualizados = totais['applied'] + totais['plugin_absent']
    problemas = [dict(id=uid, reason=estado) for uid, estado in zip(ids, estados)
                 if estado not in ('applied', 'plugin_absent', 'skipped')]
    # Grupos disjuntos. O total inclui quem não passou pela seleção inicial.
    pendencias = ('local_pending', 'plugin_unreachable', 'remote_unknown')
    falhas = [p for p in problemas if p['reason'] not in (*pendencias, 'profile_changed', 'not_started')]
    motivos = dict(Counter(p['reason'] for p in problemas))
    repetiveis = [p['id'] for p in problemas if p['reason'] in
                  ('not_started', 'busy', 'communication', 'timeout', 'persistence', 'rejected', 'failed')]
    return dict(success=bool(atualizados and not problemas), partial=bool(atualizados and problemas),
                total=len(ids) + ignorados, eligible=len(ids),
                processed=len(ids) - totais['skipped'] - totais['not_started'] - totais['busy'],
                updated=atualizados, skipped=ignorados + totais['skipped'],
                conflicts=totais['profile_changed'], not_started=totais['not_started'],
                failed=len(falhas), pending=sum(totais[t] for t in pendencias),
                plugin_absent=totais['plugin_absent'], busy=totais['busy'],
                unknown=totais['remote_unknown'], duration_ms=round((monotonic() - inicio) * 1000),
                failures=falhas, issues=problemas, retry_ids=repetiveis, reasons=motivos)
