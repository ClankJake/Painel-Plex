"""Entrega recuperável. O lock de conta cobre também as fases sem transação."""
import logging
from datetime import timedelta, timezone

from filelock import Timeout
from sqlalchemy import select
from sqlalchemy.orm import Session

from ... import extensions as ext
from ...config import load_or_create_config
from ...locks import trava_por_chave
from ...models import BlockedUser, Coupon, RewardRedemption as R, UserProfile, agora_utc
from ..media_server.administracao import _remover_agendamento
from . import ledger, store
from .screens import effective_limit, extras

log = logging.getLogger(__name__)
SCREEN = 'extra_screen_temp'
DAYS = 'extra_days'
MISSING = 'Conta removida ou não localizada.'
CHANGED = 'O servidor de mídia mudou.'
LATER = 'O vencimento foi alterado por outra operação.'
BLOCKED = 'Conta suspensa ou com bloqueio posterior.'
EXPIRED = 'O prazo terminou antes da ativação.'
UNLIMITED = 'O plano atual não tem limite individual.'
UNKNOWN = 'Integração sem confirmação de entrega.'
UNAVAILABLE = 'Não foi possível consultar o servidor de mídia.'
NO_PLUGIN = 'StreamLimiter indisponível.'
SCHEDULE = 'Reagendamento pendente.'
LIMIT = 'Limite de recuperação atingido.'


def review(s, row, c, reason):
    row.review_reason = reason
    row.next_attempt = None
    if row.status in ('pending', 'processing', 'failed'):
        store.transition(s, row, 'manual_review', c)
    else:
        # Uma falha complementar nunca desfaz o fato da entrega ou expiração.
        store.audit_event(s, row, 'revisao', motivo=reason)
    store.notify(s, row, c, 'STORE_FAILURE')


def _invalid(row, profile, block, c, now):
    if not profile:
        return MISSING
    info = row.redemption_details
    if ((info.get('server') and info['server'] != store.server_key(c)) or
            (profile.media_server_type and c.get('MEDIA_SERVER_TYPE') and
             profile.media_server_type.lower() != c['MEDIA_SERVER_TYPE'].lower())):
        return CHANGED
    if row.status not in store.WAITING:
        return None
    if profile.status != 'active' or profile.pending_invite_link:
        return BLOCKED
    end = store.utc_date(profile.expiration_date or profile.trial_end_date)
    if row.reward_type == SCREEN:
        if block:
            return BLOCKED
        if not profile.screen_limit or profile.screen_limit < 0:
            return UNLIMITED
    elif row.reward_type == DAYS:
        if not info.get('unblock') or not end:
            return UNKNOWN
        if block and (block.block_reason not in store.EXPIRATION_BLOCKS or
                      block.blocked_at != info.get('blocked_at')):
            return BLOCKED
        if profile.expiration_date != info.get('after') or profile.expiration_job_id != f'xp_end_{row.id}':
            return LATER
    else:
        return UNKNOWN
    return EXPIRED if end and end <= now else None


def _stop(s, row, c, reason):
    row.last_error = reason
    if (row.status == 'processing' and not row.redemption_details.get('uncertain')
            and not row.redemption_details.get('operator')
            and reason not in (MISSING, CHANGED, LATER, UNKNOWN)
            and (row.reward_type == SCREEN or row.redemption_details.get('unblock'))):
        store.transition(s, row, 'failed', c)
        if store.refund(s, row, c, reason):
            return
    review(s, row, c, reason)


def _deadline(row, c):
    return (row.recovery_started or row.created_at) + timedelta(minutes=c.get('XP_STORE_TIMEOUT_MINUTES', 1440))


def _claim(s, row, c, now, mode):
    profile = s.get(UserProfile, row.user_id) if row.user_id else None
    block = s.get(BlockedUser, row.user_id) if profile else None
    invalid = _invalid(row, profile, block, c, now)
    if invalid:
        _stop(s, row, c, invalid)
        return None
    deadline = _deadline(row, c)
    if mode == 'auto' and (now >= deadline or row.attempts >= c.get('XP_STORE_ATTEMPTS', 8)):
        _stop(s, row, c, LIMIT)
        return None
    if mode != 'auto':
        # Uma queda durante uma leitura administrativa não autoriza novas escritas.
        row.redemption_details = dict(row.redemption_details,
                                      mode='review' if mode in ('verify', 'resolve') else 'auto')
    row.attempts += 1
    row.last_attempt = now
    delay = min(c.get('XP_STORE_BACKOFF_MINUTES', 60), 2**min(12, row.attempts-1))
    row.next_attempt = min(deadline, now + timedelta(minutes=delay))
    store.audit_event(s, row, 'tentativa', modo=mode)
    uid = row.user_id
    return dict(id=row.id, uid=uid, type=row.reward_type, details=row.redemption_details,
                revision=row.revision, blocked=bool(block), delivery=row.status == 'processing',
                job=profile.expiration_job_id, end=store.utc_date(profile.expiration_date),
                limit=effective_limit(uid, profile.screen_limit, extras([uid], s, now)))


def _checkpoint(plan, **evidence):
    """Antes de uma escrita remota, até uma queda do processo passa a ser incerta."""
    with ledger.transaction() as s:
        row = s.get(R, plan['id'], with_for_update=True)
        if not row or row.revision != plan['revision'] or row.user_id != plan['uid']:
            raise ValueError('Operação alterada.')
        if evidence.get('uncertain'):
            profile = s.get(UserProfile, row.user_id)
            block = s.get(BlockedUser, row.user_id)
            if _invalid(row, profile, block, load_or_create_config(), agora_utc()):
                raise ValueError('Condições alteradas.')
            if row.reward_type == DAYS and not block:
                raise ValueError('Bloqueio alterado.')
            if row.reward_type == SCREEN and effective_limit(
                    row.user_id, profile.screen_limit, extras([row.user_id], s)) != plan['limit']:
                raise ValueError('Limite alterado.')
        row.redemption_details = dict(row.redemption_details, **evidence)
        store.audit_event(s, row, 'agendamento' if evidence.get('scheduled') else 'envio')
        plan['revision'] = row.revision


def _screen(plan, verify, c):
    plugin = getattr(ext.media_server, 'stream_limit', None)
    if plugin is None:
        return NO_PLUGIN if plan['delivery'] or c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin' else None
    installed = plugin.esta_disponivel(incerto=None)
    if installed is not True:
        if installed is False and not plan['details'].get('uncertain') and not (verify and plan['delivery']):
            # Sem plugin a imposição passa ao monitor local.
            return None
        return NO_PLUGIN
    target = plan['limit'] + int(plan['delivery'])
    details = plan['details']
    if details.get('uncertain') or verify:
        actual = plugin.limite_individual(plan['uid'])
        if plan['delivery'] and details.get('target', target) != target:
            return LATER
        if actual == target and (details.get('target') == target or verify):
            return None
        if verify:
            return UNKNOWN
    if plan['delivery']:
        _checkpoint(plan, uncertain=True, target=target)
    return None if plugin.definir_limite(plan['uid'], target) is True else UNKNOWN


def _account(uid, jellyfin):
    server = ext.media_server
    if jellyfin:
        policy = server.users._get_policy(uid)
        if isinstance(policy, dict) and isinstance(policy.get('IsDisabled'), bool):
            return not policy['IsDisabled']
        return None
    server.invalidate_user_cache()
    account = server.get_user_by_id(uid)
    if isinstance(account, dict) and str(account.get('id')) == uid:
        return not account.get('is_disabled', False)
    return None


def _days(plan, verify, c):
    from ...scheduler import end_subscription_job
    uid, details = plan['uid'], plan['details']
    if not details.get('scheduled'):
        if not getattr(ext.scheduler, 'running', False):
            return SCHEDULE
        if plan['job'] == f"xp_end_{plan['id']}" and plan['end']:
            ext.scheduler.add_job(id=plan['job'], func=end_subscription_job, args=[uid, plan['job']],
                                  trigger='date', run_date=plan['end'].replace(tzinfo=timezone.utc),
                                  replace_existing=True, misfire_grace_time=None)
        for key in ('old_job', 'old_trial'):
            if details.get(key) and details[key] != plan['job']:
                _remover_agendamento(ext.scheduler, details[key])
        _checkpoint(plan, scheduled=True)
    if not plan['delivery']:
        return None
    jellyfin = c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin'
    enabled = _account(uid, jellyfin)
    if enabled is None:
        return UNAVAILABLE
    if not plan['blocked']:
        # A simples remoção do bloqueio local não prova a entrega.
        return None if enabled and (details.get('uncertain') or verify) else UNKNOWN
    if verify:
        return UNKNOWN
    _checkpoint(plan, uncertain=True)
    result = ext.media_server.unblock_user(uid)
    if not isinstance(result, dict) or result.get('success') is not True:
        return UNKNOWN
    return None if _account(uid, jellyfin) is True else UNKNOWN


def _finish(s, plan, c, error, mode):
    row = s.get(R, plan['id'], with_for_update=True)
    if not row or row.revision != plan['revision'] or row.user_id != plan['uid']:
        return
    now = agora_utc()
    profile, block = s.get(UserProfile, row.user_id), s.get(BlockedUser, row.user_id)
    invalid = _invalid(row, profile, block, c, now)
    if invalid:
        _stop(s, row, c, invalid)
        return
    if plan['delivery'] and row.reward_type == DAYS and block:
        error = error or UNKNOWN
    if row.reward_type == SCREEN and effective_limit(row.user_id, profile.screen_limit,
            extras([row.user_id], s, now)) != plan['limit']:
        error = LATER
    row.last_error = error
    if mode != 'auto':
        row.redemption_details = dict(row.redemption_details, mode='auto')
        if not error:
            row.resolved_by = row.redemption_details.get('operator')
    if error:
        store.audit_event(s, row, 'pendente', motivo=error)
        if mode in ('verify', 'resolve') or error == LATER:
            review(s, row, c, error)
        elif row.attempts >= c.get('XP_STORE_ATTEMPTS', 8) or now >= _deadline(row, c):
            _stop(s, row, c, error)
        return
    row.next_attempt = row.review_reason = None
    row.redemption_details = dict(row.redemption_details, uncertain=False)
    if plan['delivery']:
        if row.reward_type == SCREEN:
            row.expires_at = now + timedelta(hours=row.snapshot['payload']['hours'])
        else:
            row.redemption_details = dict(row.redemption_details, reactivated=store.iso(now))
        store.transition(s, row, 'completed', c)
    else:
        store.audit_event(s, row, 'sincronizado')


def _release_reads():
    # A sessão Flask pode ter consultado o perfil durante a autenticação.
    session = ext.db.session()
    if session.in_transaction() and not (session.new or session.dirty or session.deleted):
        session.rollback()


def _run(rid, uid, mode='auto'):
    with ledger.transaction() as s:
        row, now = s.get(R, rid, with_for_update=True), agora_utc()
        if not row or row.user_id != uid or not row.next_attempt or row.next_attempt > now:
            return
        if mode == 'auto':
            mode = row.redemption_details.get('mode', 'auto')
        c = load_or_create_config()
        if mode == 'review':
            review(s, row, c, UNKNOWN)
            return
        if (mode != 'auto' and row.reward_type == DAYS and not row.redemption_details.get('scheduled')
                and not getattr(ext.scheduler, 'running', False)):
            return  # O processo com agendador vai assumir esta solicitação.
        plan = _claim(s, row, c, now, mode)
    if not plan:
        return
    _release_reads()
    try:
        verify = mode in ('verify', 'resolve')
        error = _screen(plan, verify, c) if plan['type'] == SCREEN else _days(plan, verify, c)
    except Exception as exc:
        log.warning('Integração pendente no resgate %s (%s).', rid, type(exc).__name__)
        error = UNAVAILABLE
    with ledger.transaction() as s:
        _finish(s, plan, load_or_create_config(), error, mode)


def _owner(rid):
    with Session(ext.db.engine) as read:
        return read.scalar(select(R.user_id).where(R.id == rid))


def reconcile(rid):
    uid = _owner(rid)
    try:
        with trava_por_chave('acesso', uid, timeout=0):
            _run(rid, uid)
    except Timeout:
        return
    except Exception as exc:
        log.warning('Reconciliação pendente do resgate %s (%s).', rid, type(exc).__name__)
    finally:
        ext.db.session.expire_all()


def process():
    now, config = agora_utc(), load_or_create_config()
    with ledger.transaction() as s:
        consumed = select(Coupon.id).where(Coupon.id == R.coupon_id, Coupon.use_count > 0).exists()
        due = select(R).where(R.status == 'completed', R.expires_at <= now, ~consumed)
        for row in s.scalars(due.order_by(R.expires_at).limit(200)):
            row.reverted_at = now
            if row.reward_type == SCREEN:
                row.attempts, row.next_attempt, row.recovery_started = 0, now, now
            store.transition(s, row, 'expired', config)
        orphan = select(R).where((R.status == 'pending') |
                                 ((R.status == 'processing') & R.next_attempt.is_(None)))
        for row in s.scalars(orphan.limit(50)):
            review(s, row, config, UNKNOWN)
        ids = list(s.scalars(select(R.id).where(R.next_attempt <= now).order_by(R.next_attempt).limit(50)))
    for rid in ids:
        reconcile(rid)
    ext.db.session.expire_all()


def actions(row):
    if not row.user_id or row.status == 'refunded':
        return []
    if row.reward_type == 'discount_coupon':
        return ['refund'] if row.status == 'completed' and row.expires_at and row.expires_at > agora_utc() else []
    if not (row.next_attempt or row.review_reason or row.status in store.WAITING):
        return []
    result = ['retry', 'verify']
    if not row.review_reason:
        result.append('review')
    elif row.status == 'manual_review':
        result.append('resolve')
    if row.status in store.WAITING:
        result.append('refund')
    return result


def _proof(row, c):
    """A declaração administrativa não substitui a verificação do servidor."""
    if row.redemption_details.get('server', store.server_key(c)) != store.server_key(c):
        return None
    if row.reward_type == SCREEN:
        plugin = getattr(ext.media_server, 'stream_limit', None)
        if plugin and plugin.esta_disponivel(incerto=None) is True:
            return plugin.limite_individual(row.user_id)
    if row.reward_type == DAYS and ext.media_server:
        return _account(row.user_id, c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin')
    return None


def _confirm_days(s, row, c, proof, actor):
    """Validação humana de entrega anterior. Nunca altera o plano ou a agenda."""
    profile = s.get(UserProfile, row.user_id, with_for_update=True)
    end = store.utc_date(profile.expiration_date) if profile else None
    info = row.redemption_details
    expected = store.utc_date(info.get('after'))
    if (proof is not True or not profile or profile.status != 'active' or profile.pending_invite_link
            or s.get(BlockedUser, row.user_id) or not end or end <= agora_utc()
            or not expected or end < expected or not row.days or not info.get('unblock')
            or _invalid(row, profile, None, c, agora_utc()) not in (None, LATER)):
        raise store.StoreError('Entrega sem confirmação suficiente. Confira o acesso e o vencimento.')
    row.redemption_details = dict(info, uncertain=False, reactivated=store.iso(agora_utc()))
    row.resolved_by, row.review_reason, row.last_error = actor, None, None
    store.transition(s, row, 'completed', c)
    if not info.get('scheduled') and profile.expiration_job_id == f'xp_end_{row.id}':
        row.next_attempt = row.recovery_started = agora_utc()
        row.attempts = 0


def _manual_refund(s, row, c, proof):
    if row.status in store.WAITING:
        profile = s.get(UserProfile, row.user_id, with_for_update=True)
        if row.redemption_details.get('server', store.server_key(c)) != store.server_key(c):
            raise store.StoreError(CHANGED)
        if not profile or row.delivered_at:
            raise store.StoreError('Conta indisponível ou benefício já entregue.')
        if row.redemption_details.get('uncertain'):
            # Histórico remoto incerto exige revisão explícita e prova complementar.
            if row.status != 'manual_review' or row.redemption_details.get('legacy'):
                raise store.StoreError('Encaminhe para revisão e verifique a entrega.')
            if row.reward_type == SCREEN:
                base = effective_limit(row.user_id, profile.screen_limit, extras([row.user_id], s))
                if type(proof) is not int or proof != base or proof == row.redemption_details.get('target'):
                    raise store.StoreError('Não foi possível comprovar a ausência da tela.')
            elif row.reward_type == DAYS:
                # O Plex mantém o bloqueio exclusivamente no painel. O estorno
                # confere também a identidade e a data desse bloqueio.
                jellyfin = c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin'
                if proof is None or (jellyfin and proof is not False):
                    raise store.StoreError('Reativação sem evidência suficiente para estorno.')
            else:
                raise store.StoreError('Não foi possível verificar este benefício.')
            row.redemption_details = dict(row.redemption_details, uncertain=False)
        row.last_error = 'Não entrega verificada pela administração.'
        store.transition(s, row, 'failed', c)
    if not store.refund(s, row, c, 'Estorno administrativo verificado.'):
        raise store.StoreError('Estorno inseguro. Verifique entrega, uso, reserva e alterações posteriores.')


def intervene(rid, actor, action, revision, confirm, reason):
    from .history import digest
    uid = _owner(rid)
    fingerprint = digest([actor, action, revision, confirm, reason])
    if action in ('resolve', 'refund', 'review') and (not confirm or len(reason) < 6):
        raise store.StoreError('Confirme a ação e informe uma justificativa de pelo menos 6 caracteres.', 400)
    try:
        with trava_por_chave('acesso', uid, timeout=2):
            with Session(ext.db.engine) as read:
                prior = read.get(R, rid)
                if not prior:
                    raise store.StoreError('Resgate não encontrado.', 404)
                if fingerprint in prior.redemption_details.get('actions', []):
                    return
                if prior.revision != revision or action not in actions(prior):
                    raise store.StoreError('Situação alterada ou ação indisponível. Atualize os detalhes.')
                read.expunge(prior)
            c = load_or_create_config()
            proof = None
            confirm_days = action == 'resolve' and prior.reward_type == DAYS
            if confirm_days or (action == 'refund' and prior.redemption_details.get('uncertain')):
                _release_reads()
                try:
                    proof = _proof(prior, c)
                except Exception:
                    raise store.StoreError(UNAVAILABLE) from None
            with ledger.transaction() as s:
                row = s.get(R, rid, with_for_update=True)
                if (not row or row.revision != revision or row.user_id != uid or action not in actions(row)):
                    raise store.StoreError('Situação alterada. Atualize os detalhes.')
                ids = row.redemption_details.get('actions', [])
                row.redemption_details = dict(row.redemption_details, actions=[*ids, fingerprint])
                store.audit_event(s, row, 'intervencao', operacao=action, justificativa=reason)
                if action == 'review':
                    review(s, row, c, 'Revisão solicitada pela administração.')
                    return
                if confirm_days:
                    _confirm_days(s, row, c, proof, actor)
                    return
                if action == 'refund':
                    _manual_refund(s, row, c, proof)
                    row.resolved_by = actor
                    return
                if row.status in ('manual_review', 'pending'):
                    store.transition(s, row, 'processing', c)
                row.review_reason = None
                row.next_attempt = row.recovery_started = agora_utc()
                row.redemption_details = dict(row.redemption_details, mode=action, operator=actor)
            _run(rid, uid, action)
    except Timeout:
        raise store.StoreError('Existe uma operação em andamento. Atualize os detalhes.') from None
    finally:
        ext.db.session.expire_all()
