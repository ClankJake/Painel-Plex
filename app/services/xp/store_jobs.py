"""Reconciliação por estado desejado. Nunca repete o débito nem soma dias."""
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


def sync_access(plan):
    """Fora de qualquer transação. Uma nova tentativa relê o plano atual."""
    uid = plan['uid']
    if plan['type'] == 'extra_screen_temp':
        plugin = getattr(ext.media_server, 'stream_limit', None)
        if plugin is None:
            return True
        installed = plugin.esta_disponivel(incerto=None)
        return installed is False or (installed and plugin.definir_limite(uid, plan['limit']))

    from ...scheduler import end_subscription_job
    # Um worker sem scheduler só colocaria o job em memória.
    if not getattr(ext.scheduler, 'running', False):
        return False
    if plan['job'] == f"xp_end_{plan['id']}" and plan['end']:
        ext.scheduler.add_job(id=plan['job'], func=end_subscription_job, args=[uid],
                              trigger='date', run_date=plan['end'].replace(tzinfo=timezone.utc),
                              replace_existing=True, misfire_grace_time=None)
    for obsolete in ('old_job', 'old_trial'):
        old = plan['details'].get(obsolete)
        if old and old != plan['job']:
            _remover_agendamento(ext.scheduler, old)
    if plan['unblock']:
        result = ext.media_server.unblock_user(uid)
        return isinstance(result, dict) and result.get('success')
    return True


def reconcile(rid):
    with Session(ext.db.engine) as read:
        uid = read.scalar(select(R.user_id).where(R.id == rid))
    try:
        with trava_por_chave('acesso', uid, timeout=0):
            with ledger.transaction() as s:
                row, now = s.get(R, rid, with_for_update=True), agora_utc()
                if not row or not row.next_attempt or row.next_attempt > now or row.user_id != uid:
                    return
                profile = s.get(UserProfile, uid) if uid else None
                if not profile:
                    row.next_attempt = None
                    return
                server = load_or_create_config().get('MEDIA_SERVER_TYPE')
                if server and profile.media_server_type and server.lower() != profile.media_server_type.lower():
                    row.next_attempt = now + timedelta(minutes=5)
                    return
                block = s.get(BlockedUser, uid)
                end = store.utc_date(profile.expiration_date)
                plan = dict(uid=uid, type=row.reward_type, id=rid, details=row.redemption_details,
                            job=profile.expiration_job_id, end=end,
                            limit=effective_limit(uid, profile.screen_limit, extras([uid], s, now)),
                            unblock=bool(row.redemption_details.get('unblock') and end and end > now and
                                         block and block.block_reason in store.EXPIRATION_BLOCKS))
                if row.reward_type == 'extra_screen_temp' and row.status == 'processing':
                    # Uma tela remota só começa a contar após a confirmação.
                    valid_until = end or store.utc_date(profile.trial_end_date)
                    if (not plan['limit'] or block or profile.status != 'active' or
                            (valid_until and valid_until <= now) or ext.media_server is None):
                        row.next_attempt = now + timedelta(minutes=5)
                        return
                    plan['limit'] += 1
                row.attempts += 1
                attempt = row.attempts
                row.next_attempt = now + timedelta(seconds=min(3600, 30 * 2**min(attempt, 7)))
            if not sync_access(plan):
                return
            with ledger.transaction() as s:
                row = s.get(R, rid, with_for_update=True)
                if row and row.attempts == attempt and row.user_id == uid:
                    row.next_attempt = None
                    if row.status == 'processing':
                        if row.reward_type == 'extra_screen_temp':
                            row.expires_at = agora_utc() + timedelta(hours=row.snapshot['payload']['hours'])
                        store.transition(s, row, 'completed', load_or_create_config())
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
            if row.reward_type == 'extra_screen_temp':
                row.attempts, row.next_attempt = 0, now
            store.transition(s, row, 'expired', config)
        ids = list(s.scalars(select(R.id).where(R.next_attempt <= now).order_by(R.next_attempt).limit(50)))
    for rid in ids:
        reconcile(rid)
    ext.db.session.expire_all()
