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
from .screens import composition
from . import store_evidence as evidence
from .history import digest

log = logging.getLogger(__name__)
SCREEN = 'extra_screen_temp'
DAYS = 'extra_days'
MISSING = 'ACCOUNT_MISSING'
CHANGED = 'SERVER_CHANGED'
SUBSCRIPTION = 'SUBSCRIPTION_CHANGED'
PLAN = 'PLAN_CHANGED'
SCREENS = 'SCREEN_LIMIT_CHANGED'
MISMATCH = 'REMOTE_LIMIT_MISMATCH'
BLOCKED = 'ADMIN_BLOCKED'
EXPIRED = 'BENEFIT_EXPIRED'
UNLIMITED = 'UNLIMITED'
UNKNOWN = 'DELIVERY_UNCERTAIN'
UNAVAILABLE = 'REMOTE_UNAVAILABLE'
NO_PLUGIN = 'NO_PLUGIN'
SCHEDULE = 'SCHEDULE'
LIMIT = 'ATTEMPT_LIMIT'
PAYMENT = 'PAYMENT_AFTER_REDEMPTION'
LEGACY = 'LEGACY_INCOMPLETE'


def review(s, row, c, reason):
    row.review_reason = evidence.MESSAGES[reason]
    row.redemption_details = dict(row.redemption_details, reason_code=reason)
    if reason in (PLAN, SCREENS, UNLIMITED) and row.redemption_details.get('uncertain'):
        row.redemption_details = dict(row.redemption_details, composition_conflict=reason)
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
    if info.get('legacy') and not info.get('authorized_delivery') and not info.get('reissued'):
        return LEGACY
    if profile.status != 'active' or profile.pending_invite_link:
        return 'ACCOUNT_INACTIVE'
    end = store.utc_date(profile.expiration_date or profile.trial_end_date)
    if row.reward_type == SCREEN:
        if block:
            return BLOCKED
        if not evidence.screen_hours(row):
            return LEGACY
        if not profile.screen_limit or profile.screen_limit < 0:
            return UNLIMITED
    elif row.reward_type == DAYS:
        if not info.get('unblock') or not end:
            return UNKNOWN
        if block and (block.block_reason not in store.EXPIRATION_BLOCKS or
                      block.blocked_at != info.get('blocked_at')):
            return BLOCKED
        if profile.expiration_date != info.get('after') or profile.expiration_job_id != f'xp_end_{row.id}':
            return PAYMENT if info.get('change', {}).get('reference') else SUBSCRIPTION
    else:
        return UNKNOWN
    return EXPIRED if end and end <= now else None


def _stop(s, row, c, reason):
    row.last_error = evidence.MESSAGES[reason]
    if (row.status == 'processing' and not row.redemption_details.get('uncertain')
            and not row.redemption_details.get('operator')
            and reason not in (MISSING, CHANGED, SUBSCRIPTION, PAYMENT, LEGACY, UNKNOWN, PLAN, SCREENS, 'PARTIAL_PERIOD')
            and (row.reward_type == SCREEN or row.redemption_details.get('unblock'))):
        store.transition(s, row, 'failed', c)
        if store.refund(s, row, c, row.last_error):
            return
    review(s, row, c, reason)


def _deadline(row, c):
    return (row.recovery_started or row.created_at) + timedelta(minutes=c.get('XP_STORE_TIMEOUT_MINUTES', 1440))


def _claim(s, row, c, now, mode):
    profile = s.get(UserProfile, row.user_id) if row.user_id else None
    block = s.get(BlockedUser, row.user_id) if profile else None
    invalid = _invalid(row, profile, block, c, now)
    if row.status in store.WAITING and row.reward_type == DAYS and row.redemption_details.get('change'):
        evidence.reassess(s, row)
        if row.redemption_details['change']['result'] == 'partial':
            invalid = 'PARTIAL_PERIOD'
    if invalid == SUBSCRIPTION and evidence.payments(s, row):
        invalid = PAYMENT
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
                hours=evidence.screen_hours(row),
                revision=row.revision, blocked=bool(block), delivery=row.status == 'processing',
                active=row.status == 'completed' and row.expires_at and row.expires_at > now,
                job=profile.expiration_job_id, end=store.utc_date(profile.expiration_date),
                current=composition(s, uid, profile.screen_limit, now, row.id) if row.reward_type == SCREEN else None)


def _checkpoint(plan, **changes):
    """Antes de uma escrita remota, até uma queda do processo passa a ser incerta."""
    with ledger.transaction() as s:
        row = s.get(R, plan['id'], with_for_update=True)
        if not row or row.revision != plan['revision'] or row.user_id != plan['uid']:
            raise ValueError('Operação alterada.')
        if changes.get('uncertain'):
            profile = s.get(UserProfile, row.user_id)
            block = s.get(BlockedUser, row.user_id)
            if _invalid(row, profile, block, load_or_create_config(), agora_utc()):
                raise ValueError('Condições alteradas.')
            if row.reward_type == DAYS and not block:
                raise ValueError('Bloqueio alterado.')
            if row.reward_type == SCREEN and composition(
                    s, row.user_id, profile.screen_limit, agora_utc(), row.id) != plan['current']:
                raise ValueError('Limite alterado.')
        row.redemption_details = dict(row.redemption_details, **changes)
        event = 'agendamento' if changes.get('scheduled') else 'desbloqueio' if changes.get('unblocked_at') else 'envio'
        store.audit_event(s, row, event)
        plan['details'] = row.redemption_details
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
    current, details = plan['current'], plan['details']
    if (plan['delivery'] and details.get('requested_at') and
            store.utc_date(details['requested_at']) + timedelta(hours=plan['hours']) <= agora_utc()):
        return EXPIRED
    target = current['limit'] + int(bool(plan['delivery'] or plan['active'])) if current['base'] else 0
    if details.get('uncertain') or verify or details.get('authorized_delivery'):
        actual = plugin.limite_individual(plan['uid'])
        if type(actual) is int and actual >= 0:
            plan.update(remote=actual, checked_at=store.iso(agora_utc()))
        previous = details.get('sent_plan')
        if plan['delivery'] and details.get('uncertain'):
            if not previous:
                return LEGACY
            if details.get('composition_conflict'):
                return details['composition_conflict']
            if previous['base'] != current['base']:
                return PLAN
            if previous != current or details.get('target') != target:
                return SCREENS
        if details.get('authorized_delivery') and not details.get('uncertain'):
            if current != details['authorized_delivery'] or actual != current['limit']:
                return MISMATCH
        elif 'remote' in plan and actual == target and (details.get('target') == target or not plan['delivery']):
            return None
        elif verify:
            return MISMATCH if 'remote' in plan else UNAVAILABLE
        elif 'remote' in plan and actual != current['limit'] and plan['delivery']:
            return MISMATCH
    if plan['delivery']:
        requested_at = details.get('requested_at') or store.iso(agora_utc())
        _checkpoint(plan, uncertain=True, target=target, sent_plan=current,
                    original_target=details.get('original_target') or details.get('target') or target,
                    original_requested_at=details.get('original_requested_at') or requested_at,
                    requested_at=requested_at,
                    authorized_delivery=None)
    if plugin.definir_limite(plan['uid'], target) is not True:
        return UNKNOWN
    plan.update(remote=target, checked_at=store.iso(agora_utc()))
    return None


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
        return None if enabled and details.get('unblocked_at') else UNKNOWN
    if verify:
        return UNKNOWN
    _checkpoint(plan, uncertain=True)
    result = ext.media_server.unblock_user(uid)
    if not isinstance(result, dict) or result.get('success') is not True:
        return UNKNOWN
    _checkpoint(plan, unblocked_at=store.iso(agora_utc()))
    return None if _account(uid, jellyfin) is True else UNKNOWN


def _finish(s, plan, c, error, mode):
    row = s.get(R, plan['id'], with_for_update=True)
    if not row or row.revision != plan['revision'] or row.user_id != plan['uid']:
        return
    now = agora_utc()
    profile, block = s.get(UserProfile, row.user_id), s.get(BlockedUser, row.user_id)
    invalid = _invalid(row, profile, block, c, now)
    if row.status in store.WAITING and row.reward_type == DAYS and row.redemption_details.get('change'):
        evidence.reassess(s, row)
        if row.redemption_details['change']['result'] == 'partial':
            invalid = 'PARTIAL_PERIOD'
    if invalid == SUBSCRIPTION and evidence.payments(s, row):
        invalid = PAYMENT
    if invalid:
        _stop(s, row, c, invalid)
        return
    if plan['delivery'] and row.reward_type == DAYS and block:
        error = error or UNKNOWN
    if row.reward_type == SCREEN:
        current = composition(s, row.user_id, profile.screen_limit, now, row.id)
        if current != plan['current']:
            error = PLAN if current['base'] != plan['current']['base'] else SCREENS
        if 'remote' in plan:
            row.redemption_details = dict(row.redemption_details, remote=plan['remote'], checked_at=plan['checked_at'])
    row.last_error = evidence.MESSAGES.get(error)
    if mode != 'auto':
        row.redemption_details = dict(row.redemption_details, mode='auto')
        if not error:
            row.redemption_details = dict(row.redemption_details, resolved_at=store.iso(now))
            row.resolved_by = row.redemption_details.get('operator')
    if error:
        store.audit_event(s, row, 'pendente', motivo=error)
        if mode in ('verify', 'resolve', 'apply') or error in (PLAN, SCREENS, MISMATCH, LEGACY, EXPIRED):
            review(s, row, c, error)
        elif row.attempts >= c.get('XP_STORE_ATTEMPTS', 8) or now >= _deadline(row, c):
            _stop(s, row, c, error)
        return
    row.next_attempt = row.review_reason = None
    row.redemption_details = dict(row.redemption_details, uncertain=False, reason_code=None)
    if plan['delivery']:
        info = row.redemption_details
        if row.reward_type == SCREEN:
            start = store.utc_date(info.get('requested_at')) or now
            row.expires_at = start + timedelta(hours=plan['hours'])
        else:
            start = store.utc_date(info['unblocked_at'])
            info = dict(info, reactivated=store.iso(now))
        row.redemption_details = dict(info, confirmed_at=store.iso(now))
        store.transition(s, row, 'completed', c, delivered_at=start)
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
        # Atualização incremental dos antigos "included". A revisão de
        # concorrência invalida os modais abertos antes da reclassificação.
        change = R.redemption_details['change']
        old = select(R).where(R.status.in_(store.WAITING), R.reward_type == DAYS,
                              change['result'].as_string() == 'included',
                              change['period'].as_string().is_(None)).order_by(R.id).limit(40)
        for row in s.scalars(old):
            evidence.reassess(s, row)
            result = row.redemption_details['change']['result']
            if result != 'included':
                review(s, row, config, 'PARTIAL_PERIOD' if result == 'partial' else 'MISSING_LINK')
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


def _finding(info):
    if info.get('records') and not info.get('reissued'):
        return info['records'][-1]
    return {}


def exceptional(info):
    if not (info.get('legacy') or info.get('uncertain') or info.get('change') or evidence.has_delivery(info)):
        return False
    if info.get('absence_verified') or any(r.get('finding') in ('absent', 'independent')
                                            for r in info.get('records', [])):
        return False
    result = info.get('change', {}).get('result')
    if result == 'included' or (result == 'independent' and not info.get('uncertain')):
        return False
    return bool(info.get('legacy') or result in ('partial', 'unknown')
                or info.get('reason_code') in (SUBSCRIPTION, PAYMENT, CHANGED, MISSING, PLAN, SCREENS,
                                               MISMATCH, LEGACY, UNLIMITED, EXPIRED, BLOCKED))


def _screen_period(row, record):
    start = store.utc_date(record.get('date'))
    hours = evidence.screen_hours(row)
    if not hours or not start or not row.created_at <= start <= agora_utc():
        return None
    end = start + timedelta(hours=hours)
    if row.expires_at:
        if row.expires_at <= start or abs(row.expires_at - end) > evidence.PRECISION:
            return None
        end = min(row.expires_at, end)
    return start, end


def actions(row):
    info = row.redemption_details
    if row.status in ('refunded', 'closed'):
        return []
    if row.status == 'manual_review':
        finding = _finding(info).get('finding')
        result = ['record']
        if finding == 'inconclusive' and exceptional(info):
            result.append('exception')
        if (finding in ('delivered', 'used_unknown') and row.reward_type == SCREEN and info.get('legacy')
                and (not _screen_period(row, _finding(info)) or not row.user_id)):
            return result + ['close_usage']
        if not row.user_id or row.reward_type == 'discount_coupon':
            return result
        if row.reward_type == DAYS and info.get('change', {}).get('result') == 'partial':
            return result
        if finding == 'delivered':
            return result + ['resolve']
        if finding in ('absent', 'independent'):
            return result + ['refund'] + (['apply'] if row.reward_type == SCREEN else [])
        if finding == 'inconclusive' and exceptional(info):
            return result
        if info.get('legacy') and not info.get('reissued'):
            return result + ['verify']
        return result + ['retry', 'verify', 'resolve', 'refund']
    if not row.user_id:
        return []
    if row.reward_type == 'discount_coupon':
        return ['refund'] if row.status == 'completed' and row.expires_at and row.expires_at > agora_utc() else []
    if not (row.next_attempt or row.review_reason or row.status in store.WAITING):
        return []
    result = ['retry', 'verify']
    if not row.review_reason:
        result.append('review')
    if row.status in store.WAITING:
        result.append('refund')
    return result


def _proof(row, c):
    if row.redemption_details.get('server', store.server_key(c)) != store.server_key(c):
        return None
    if row.reward_type == SCREEN:
        plugin = getattr(ext.media_server, 'stream_limit', None)
        if plugin and plugin.esta_disponivel(incerto=None) is True:
            actual = plugin.limite_individual(row.user_id)
            return actual if type(actual) is int and actual >= 0 else None
    if row.reward_type == DAYS and ext.media_server:
        return _account(row.user_id, c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin')
    return None


def _record(s, row, actor, state, c, finding, note, date, hours, access_until):
    info = row.redemption_details
    if len(note.strip()) < 12 or finding not in ('delivered', 'absent', 'independent', 'inconclusive', 'used_unknown'):
        raise store.StoreError('Registre a conclusão e a referência verificada durante a apuração.', 400)
    previous = _finding(info)
    if previous.get('finding') in ('delivered', 'used_unknown'):
        old_date = store.utc_date(previous.get('date'))
        partial_review = (finding == 'inconclusive' and row.reward_type == DAYS
                          and (info.get('legacy') or info.get('change', {}).get('result') in ('partial', 'unknown')))
        same_usage = finding == previous['finding'] == 'used_unknown'
        if not partial_review and not same_usage and (finding != 'delivered' or (old_date and old_date != store.utc_date(date))):
            raise store.StoreError('Já há evidência de utilização registrada.')
    if previous.get('finding') in ('absent', 'independent') and finding not in ('absent', 'independent'):
        raise store.StoreError('Apure a ausência já comprovada antes de prosseguir.')
    if finding == 'used_unknown' and (row.reward_type != SCREEN or not info.get('legacy')
                                     or evidence.screen_hours(row)):
        raise store.StoreError('Use esta conclusão apenas para tela antiga sem duração verificável.')
    if hours is not None and (finding != 'delivered' or row.reward_type != SCREEN or not info.get('legacy')
                              or evidence.screen_hours(row) or type(hours) is not int or not 1 <= hours <= 8760):
        raise store.StoreError('Informe de 1 a 8760 horas somente para reconstruir uma duração ausente.', 400)
    if access_until and (finding != 'delivered' or row.reward_type != DAYS):
        raise store.StoreError('O período comprovado se aplica somente aos dias extras.', 400)
    if finding == 'inconclusive' and not exceptional(info):
        raise store.StoreError('A ocorrência não exige uma decisão excepcional.')
    if finding != 'inconclusive' and (not row.user_id or row.reward_type == 'discount_coupon'):
        raise store.StoreError('Não há como atribuir essa entrega à conta.')
    if finding == 'independent' and (row.reward_type != DAYS or not state or not any(
            p['status'] == 'CONCLUIDA' for p in state['payments'])):
        raise store.StoreError('Não foi localizada uma renovação concluída.')
    if finding in ('absent', 'independent') and state and any(
            p['status'] == 'PROCESSANDO' for p in state.get('payments', [])):
        raise store.StoreError('Aguarde o processamento do pagamento.')
    if finding in ('absent', 'independent') and (
            row.delivered_at or evidence.has_delivery(info) or row.coupon_id):
        raise store.StoreError('Os dados registrados contradizem a ausência de entrega.')
    if finding == 'delivered':
        at = store.utc_date(date)
        end = store.utc_date(info.get('after')) if row.reward_type == DAYS else None
        if not at or at < row.created_at or at > agora_utc() or (end and at >= end):
            raise store.StoreError('A entrega precisa estar dentro do período original do resgate.', 400)
        if row.reward_type == SCREEN:
            requested = store.utc_date(info.get('requested_at'))
            if requested and at < requested:
                raise store.StoreError('A ativação não pode anteceder o envio ao servidor.')
            duration = evidence.screen_hours(row) or hours
            if not duration:
                raise store.StoreError('Informe a duração original verificada ou registre uso sem duração.', 400)
            if row.expires_at and (row.expires_at <= at or
                                   abs(row.expires_at - at - timedelta(hours=duration)) > evidence.PRECISION):
                raise store.StoreError('A duração diverge da expiração já registrada.')
            if hours:
                info = dict(info, reconstructed={'hours': hours, 'at': store.iso(agora_utc()),
                                                  'actor': actor, 'evidence': note})
        if row.reward_type == DAYS:
            until = store.utc_date(access_until)
            changed_at = store.utc_date(info.get('change', {}).get('at'))
            if not until or not end or not at < until <= min(end, changed_at or end, agora_utc()):
                raise store.StoreError('Informe o início e o fim comprovados dentro do prazo da recompensa.', 400)
            if any(at <= store.utc_date(b) < until for b in state['blocks'] if store.utc_date(b)):
                raise store.StoreError('O intervalo inclui um bloqueio registrado.')
            access_until = store.iso(until)
        date = store.iso(at)
    elif date:
        raise store.StoreError('Informe a data apenas para uma entrega comprovada.', 400)
    record = {'actor': actor, 'at': store.iso(agora_utc()), 'finding': finding,
              'evidence': note, 'date': date, 'basis': evidence.signature(state, c),
              'access_until': access_until}
    row.redemption_details = dict(info, records=[*info.get('records', []), record], reissued=False)
    store.audit_event(s, row, 'evidencia', conclusao=finding, referencia=note, data=date,
                      administrador=actor, horas=hours, fim=access_until)
    evidence.reassess(s, row)


def _confirm_days(s, row, c, state, proof, record):
    """Atribui o benefício à operação original ou a uma incorporação rastreável."""
    info = row.redemption_details
    start = store.utc_date(record.get('date') or info.get('unblocked_at') or info.get('reactivated'))
    end = store.utc_date(state['end'])
    facts = evidence.assessment(row, state)
    included = facts['result'] == 'included'
    if facts['result'] == 'partial':
        raise store.StoreError(evidence.MESSAGES['PARTIAL_PERIOD'])
    if not row.days or state['block'] or state['status'] != 'active' or state['invite']:
        raise store.StoreError('Confira a assinatura e o bloqueio da conta.')
    if proof is True and end and end > agora_utc() and included:
        start = store.utc_date(facts.get('access_start') or info['change']['at'])
        info = dict(info, included_at=info['change']['at'])
    elif record.get('finding') == 'delivered':
        # Uma data de início isolada não comprova todo o intervalo.
        until = store.utc_date(record.get('access_until'))
        original = evidence.original_period(row)
        if (not start or not until or not original or start > original[0] + evidence.PRECISION
                or until < original[1] - evidence.PRECISION):
            raise store.StoreError('O período integral ainda não foi comprovado.')
        info = dict(info, reactivated=store.iso(start), historical=True)
    elif (proof is True and start and end and row.created_at <= start < end and end > agora_utc()
          and state['job'] == f'xp_end_{row.id}' and state['end'] == info.get('after')):
        info = dict(info, reactivated=store.iso(start))
    else:
        raise store.StoreError('O acesso atual não comprova a entrega anterior. Registre a evidência verificada.')
    row.redemption_details = dict(info, uncertain=False, reason_code=None, confirmed_at=store.iso(agora_utc()))
    row.review_reason = row.last_error = None
    store.transition(s, row, 'completed', c, delivered_at=start)
    if not info.get('scheduled') and state['job'] == f'xp_end_{row.id}' and end and end > agora_utc():
        row.next_attempt = row.recovery_started = agora_utc()
        row.attempts = 0


def _confirm_screen(s, row, c, state, proof, record):
    """Uma ativação passada mantém seu fim original, inclusive após mudança de plano."""
    now, info = agora_utc(), row.redemption_details
    interval = _screen_period(row, record)
    if not interval:
        raise store.StoreError('Confira a ativação, a duração e a expiração históricas.')
    start, end = interval
    if end > now and (state['block'] or state['status'] != 'active' or state['invite']
                      or (state['end'] and store.utc_date(state['end']) <= now)):
        raise store.StoreError('Conta sem acesso para o período restante.')
    desired = state['limit'] + int(end > now) if state['base'] else 0
    # Uma apuração histórica já provou o uso. Um limite obsoleto conhecido
    # pode exigir sincronização, inclusive ao fim do prazo original.
    if ((proof is None and (end > now or not info.get('legacy'))) or
            (proof is not None and proof not in (state['limit'], desired, info.get('target')))):
        raise store.StoreError(evidence.MESSAGES[MISMATCH])
    row.expires_at = end
    row.redemption_details = dict(info, uncertain=False, historical=True, reason_code=None,
                                  confirmed_at=store.iso(now))
    row.review_reason = row.last_error = None
    store.transition(s, row, 'completed', c, delivered_at=start)
    if end <= now:
        row.reverted_at = now
        store.transition(s, row, 'expired', c)
    if proof is not None and proof != desired:
        # Normalização complementar pelo mesmo caminho usado na expiração.
        row.attempts, row.next_attempt, row.recovery_started = 0, now, now


def _manual_refund(s, row, c, state, proof, record):
    preserve = False
    info = row.redemption_details
    if row.status in store.WAITING:
        if not state or row.delivered_at or evidence.has_delivery(info):
            raise store.StoreError('Conta indisponível ou benefício já entregue.')
        if info.get('uncertain') or info.get('legacy'):
            if row.status != 'manual_review' or record.get('finding') not in ('absent', 'independent'):
                raise store.StoreError('Registre evidência de ausência de entrega antes do estorno.')
            if row.reward_type == SCREEN and proof != state['limit']:
                raise store.StoreError('O servidor não confirmou o limite atual sem a recompensa.')
        if row.reward_type == DAYS:
            if any(p['status'] == 'PROCESSANDO' for p in state['payments']):
                raise store.StoreError('Aguarde o processamento do pagamento.')
            unchanged = state['job'] == f'xp_end_{row.id}' and state['end'] == info.get('after')
            if not unchanged or info.get('legacy'):
                independent = evidence.renewal(row, state) == 'independent' and not info.get('uncertain')
                historical = record.get('finding') == 'independent' or (
                    record.get('finding') == 'absent' and info.get('legacy') and not state['payments'])
                if not (independent or historical) or info.get('change', {}).get('result') == 'included':
                    raise store.StoreError('Confira se a renovação preservou os dias da loja.')
                if unchanged and (store.utc_date(state['end']) or agora_utc()) > agora_utc():
                    raise store.StoreError('A prorrogação ainda consta na assinatura.')
                preserve = True
            elif info.get('uncertain') and (proof is None or (
                    c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin' and proof is not False)):
                raise store.StoreError('Reativação sem evidência suficiente para estorno.')
        row.redemption_details = dict(info, uncertain=False, absence_verified=True)
        row.last_error = 'Não entrega verificada pela administração.'
        store.transition(s, row, 'failed', c)
    if not store.refund(s, row, c, 'Estorno administrativo verificado.', preserve_expiry=preserve):
        raise store.StoreError('Estorno inseguro. Verifique entrega, uso, reserva e alterações posteriores.')


CLOSING = ('exception', 'close_usage')


def _close(s, row, c, state, action, actor, record, reference, reason):
    info = row.redemption_details
    used = action == 'close_usage'
    if used:
        if (not info.get('legacy') or row.reward_type != SCREEN
                or record.get('finding') not in ('delivered', 'used_unknown')
                or (_screen_period(row, record) and row.user_id)):
            raise store.StoreError('É necessária evidência de uso sem prazo histórico reconstruível.')
    elif record.get('finding') != 'inconclusive' or not exceptional(info):
        raise store.StoreError('A decisão excepcional exige um conflito inconclusivo documentado.')
    if (row.status != 'manual_review' or row.next_attempt or row.reverted_at or row.coupon_id or (row.delivered_at and not used)
            or not record.get('evidence') or not store.valid_reservation(s, row)):
        raise store.StoreError('Confira a apuração, o débito, o estoque e as reservas antes de encerrar.')
    if state and row.reward_type == DAYS:
        result = evidence.renewal(row, state)
        if (result == 'included' or (result == 'independent' and not info.get('uncertain'))
                or any(p['status'] == 'PROCESSANDO' for p in state['payments'])):
            raise store.StoreError('A renovação exige verificação ou compensação.')
    now = store.iso(agora_utc())
    kind = 'usage_without_term' if used else 'inconclusive'
    decision = {'kind': kind, 'actor': actor, 'at': now, 'reference': reference, 'reason': reason,
                'acknowledged': True, 'review_reason': row.review_reason, 'context': evidence.signature(state, c)}
    row.redemption_details = dict(info, exception=True, closure=decision, resolved_at=now)
    row.review_reason = row.last_error = None
    row.resolved_by = actor
    store.transition(s, row, 'closed', c)


def _decide(s, row, c, state, action, actor, proof, reference, reason):
    info = row.redemption_details
    record = _finding(info) if row.status == 'manual_review' else {}
    now = store.iso(agora_utc())
    # No uso legado sem prazo, uma mudança de plano não invalida o fato
    # histórico. A ciência obrigatória é vinculada ao contexto atual em intervene.
    if record and action != 'close_usage' and record.get('basis') != evidence.signature(state, c):
        raise store.StoreError('A conta mudou desde a apuração. Verifique e registre a evidência novamente.')
    if action in CLOSING:
        _close(s, row, c, state, action, actor, record, reference, reason)
        return False
    if action == 'resolve' and row.reward_type == SCREEN and info.get('legacy') and state:
        interval = _screen_period(row, record)
        if interval and interval[1] <= agora_utc():
            # Uma entrega histórica expirada não requer acesso ao antigo servidor.
            _confirm_screen(s, row, c, state, None, record)
            row.resolved_by = actor
            row.redemption_details = dict(row.redemption_details, resolved_at=now)
            return False
    if (not state or info.get('server', store.server_key(c)) != store.server_key(c)
            or (state.get('server') and c.get('MEDIA_SERVER_TYPE') and
                state['server'].lower() != c['MEDIA_SERVER_TYPE'].lower())):
        raise store.StoreError(evidence.MESSAGES[CHANGED])
    if row.reward_type == SCREEN and type(proof) is int:
        row.redemption_details = info = dict(info, remote=proof, checked_at=now)
    if action == 'apply':
        if (record.get('finding') != 'absent' or not state['base'] or proof != state['limit']
                or state['block'] or state['status'] != 'active' or state['invite']
                or not evidence.screen_hours(row)):
            raise store.StoreError('A aplicação exige comprovação de ausência e o limite sem este bônus.')
        current = {k: state[k] for k in ('base', 'bonuses', 'limit')}
        row.redemption_details = dict(info, authorized_delivery=current, requested_at=None,
                                      uncertain=False, reissued=True, composition_conflict=None)
    elif action == 'refund':
        _manual_refund(s, row, c, state, proof, record)
    elif action == 'resolve' and row.reward_type == DAYS:
        _confirm_days(s, row, c, state, proof, record)
    elif action == 'resolve' and record.get('finding') == 'delivered':
        _confirm_screen(s, row, c, state, proof, record)
    else:
        return True
    if action != 'apply':
        row.resolved_by = actor
        row.redemption_details = dict(row.redemption_details, resolved_at=now)
        return False
    return True


def intervene(rid, actor, action, revision, confirm, reason, finding=None, reference='', delivered_at=None,
              context=None, historical_hours=None, access_until=None, acknowledge=False):
    uid = _owner(rid)
    key = [actor, action, revision, confirm, reason, finding, reference, delivered_at, context]
    if historical_hours is not None or access_until or acknowledge:
        key.extend([historical_hours, access_until, acknowledge])
    fingerprint = digest(key)
    if action in CLOSING and (not actor or not acknowledge or not context or len(reason.strip()) < 24
                              or len(reference.strip()) < 12):
        raise store.StoreError('Confirme as consequências, justifique com 24 caracteres e informe a referência.', 400)
    if action not in ('verify', 'retry') and (not confirm or len(reason.strip()) < 6):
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
                before = evidence.basis(read, prior)
                read.expunge(prior)
            c = load_or_create_config()
            if context and context != evidence.signature(before, c):
                raise store.StoreError('A conta mudou. Atualize os detalhes antes de continuar.')
            proof = None
            prior_info = prior.redemption_details
            interval = (_screen_period(prior, _finding(prior_info))
                        if prior.reward_type == SCREEN and action == 'resolve' and prior_info.get('legacy') else None)
            historical = interval and interval[1] <= agora_utc()
            legacy_read = action == 'verify' and prior.redemption_details.get('legacy') and not prior.redemption_details.get('reissued')
            if (legacy_read or action == 'apply' or action == 'resolve' and not historical and (
                    prior.reward_type == DAYS or _finding(prior.redemption_details))
                    or action == 'refund' and prior.redemption_details.get('uncertain')):
                _release_reads()
                try:
                    proof = _proof(prior, c)
                except Exception:
                    raise store.StoreError(evidence.MESSAGES[UNAVAILABLE]) from None
            with ledger.transaction() as s:
                row = s.get(R, rid, with_for_update=True)
                if (not row or row.revision != revision or row.user_id != uid or action not in actions(row)):
                    raise store.StoreError('Situação alterada. Atualize os detalhes.')
                state = evidence.basis(s, row)
                if before != state or store.server_key(c) != store.server_key(load_or_create_config()):
                    raise store.StoreError('Conta alterada durante a consulta. Verifique novamente.')
                ids = row.redemption_details.get('actions', [])
                row.redemption_details = dict(row.redemption_details, actions=[*ids, fingerprint])
                store.audit_event(s, row, 'intervencao', operacao=action, justificativa=reason, administrador=actor,
                                  referencia=reference if action in CLOSING else None, ciente=acknowledge)
                evidence.reassess(s, row)
                if legacy_read:
                    if row.reward_type == SCREEN and type(proof) is int:
                        row.redemption_details = dict(row.redemption_details, remote=proof, checked_at=store.iso(agora_utc()))
                    review(s, row, c, LEGACY)
                    return
                if action == 'review':
                    review(s, row, c, 'OPERATOR_REVIEW')
                    return
                if action == 'record':
                    _record(s, row, actor, state, c, finding, reference, delivered_at, historical_hours, access_until)
                    return
                if not _decide(s, row, c, state, action, actor, proof, reference, reason):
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
