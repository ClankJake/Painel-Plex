"""Loja de XP. A entrega local e seu recibo compartilham a transação do extrato."""
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select

from ... import extensions
from ...config import load_or_create_config
from ...locks import trava_por_chave
from ...models import (BlockedUser, Coupon, CouponUsage, PixPayment, Notification, RewardItem as Item,
                       RewardRedemption as R, StoreEntry, UserProfile, agora_utc)
from ...utils.identity import normalize_user_id
from ..achievements.definitions import server_key
from .. import audit
from ..media_server.administracao import vencimento_com_dias
from . import UNIT, ledger, notices, seasons
from .screens import active_screens, composition, effective_limit, extras

log = logging.getLogger(__name__)
WAITING = ('pending', 'processing', 'manual_review')
COUNTED = (*WAITING, 'completed', 'expired', 'closed')
EXPIRATION_BLOCKS = ('expired', 'trial_expired')
FIELDS = ('id', 'name', 'description', 'icon', 'reward_type', 'cost_xp', 'payload',
          'max_stock', 'max_per_user', 'limit_period', 'cooldown_days', 'sort_order', 'is_active', 'version')


class StoreError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def iso(at):
    return at.isoformat() + 'Z' if at else None


def snapshot(item):
    return {key: getattr(item, key) for key in FIELDS}


def items():
    return select(Item).where(Item.archived_at.is_(None)).order_by(Item.sort_order, Item.id)


def manage_item(item_id, values):
    with ledger.transaction() as s:
        item = s.get(Item, item_id, with_for_update=True) if item_id else Item()
        if not item or item.archived_at:
            raise StoreError('Recompensa não encontrada.', 404)
        before = snapshot(item) if item_id else None
        if values is None:
            item.archived_at, item.is_active = agora_utc(), False
            action = 'arquivar'
        else:
            if values['max_stock'] is not None and values['max_stock'] < (item.stock_used or 0):
                raise StoreError('O estoque não pode ser menor que o total já utilizado.')
            for key, value in values.items():
                setattr(item, key, value)
            action = 'editar' if item_id else 'criar'
        if item_id:
            item.version += 1
        s.add(item)
        s.flush()
        result = snapshot(item)
        audit.registar_na_transacao(s, 'loja.' + action, 'recompensa', item.id,
                                    dict(antes=before, depois=result))
    return result


def initial_credit(user_id, amount, reason):
    with ledger.transaction() as s:
        if not s.get(UserProfile, user_id, with_for_update=True):
            raise StoreError('Usuário não encontrado.', 404)
        entry = s.scalar(select(StoreEntry).filter_by(user_id=user_id, event_id='opening'))
        if entry:
            if entry.units != amount * UNIT or entry.reason != reason:
                raise StoreError('Esta conta já recebeu o crédito inicial.')
            return
        ledger.store_post(s, user_id, 'opening', 'admin_opening', amount * UNIT, reason=reason)
        audit.registar_na_transacao(s, 'loja.credito_inicial', 'perfil', user_id,
                                    dict(xp=amount, motivo=reason))


def utc_date(value):
    if not value:
        return None
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(timezone.utc).replace(tzinfo=None) if at.tzinfo else at
    except (TypeError, ValueError):
        return None


def account_reason(profile, block, c, now):
    if not c.get('XP_ENABLED', True) or not c.get('XP_STORE_ENABLED'):
        return 'Loja desativada.'
    if not profile or profile.status != 'active' or profile.pending_invite_link:
        return 'Conta inativa ou com convite pendente.'
    if profile.media_server_type and c.get('MEDIA_SERVER_TYPE') and (
            profile.media_server_type.lower() != c['MEDIA_SERVER_TYPE'].lower()):
        return 'Conta de outro servidor.'
    if block and block.block_reason not in EXPIRATION_BLOCKS:
        return 'Conta bloqueada pela administração.'
    end = utc_date(profile.expiration_date or profile.trial_end_date)
    if block or (end and end <= now):
        if not c.get('XP_STORE_EXPIRED'):
            return 'Assinatura vencida.'
    elif profile.trial_end_date and not profile.expiration_date:
        if not c.get('XP_STORE_TRIAL'):
            return 'Loja indisponível durante o teste.'
    elif not c.get('XP_STORE_ACTIVE', True):
        return 'Loja indisponível para contas ativas.'
    return None


class Eligibility:
    """Mesmo cálculo na prévia e sob bloqueio no resgate."""
    def __init__(self, s, uid, c, now, season):
        self.uid, self.c, self.now = uid, c, now
        self.profile = s.get(UserProfile, uid)
        self.block = s.get(BlockedUser, uid)
        self.reason = account_reason(self.profile, self.block, c, now)
        self.balance = ledger.store_balance(s, uid)
        self.season_id = season.id if season and season.status == 'active' else None
        start, end = seasons.periods(now)['month']
        month = (R.created_at >= start) & (R.created_at < end)
        previous = select(R.reward_item_id, func.max(R.created_at), func.count(),
                          func.count(case((month, 1))), func.count(case((R.season_id == self.season_id, 1)))
                          ).where(R.user_id == uid, R.status.in_(COUNTED)).group_by(R.reward_item_id)
        self.used = {key: (last, dict(lifetime=total, month=m, season=t))
                     for key, last, total, m, t in s.execute(previous)}
        self.total = sum(counts['lifetime'] for _, counts in self.used.values())
        self.days, self.personal = s.execute(select(func.sum(R.days),
            func.sum(case((R.user_id == uid, R.days)))).where(month, R.status.in_(COUNTED))).one()
        self.extra = extras([uid], s, now)
        self.waiting = set(s.scalars(select(R.reward_type).where(R.user_id == uid, R.status.in_(WAITING))))
        self.limit = effective_limit(uid, self.profile.screen_limit if self.profile else 0, self.extra)

    def check(self, item):
        preview = {}
        if self.reason:
            return self.reason, preview
        if not item.is_active or item.archived_at:
            return 'Item inativo.', preview
        if item.max_stock is not None and item.stock_used >= item.max_stock:
            return 'Estoque esgotado.', preview
        if item.max_per_user and item.limit_period == 'season' and not self.season_id:
            return 'Aguarde uma temporada ativa.', preview
        if item.reward_type == 'extra_days' and 'extra_days' in self.waiting:
            return 'Aguarde a reativação anterior.', preview
        if item.id in self.used:
            last, counts = self.used[item.id]
            if item.max_per_user and counts[item.limit_period] >= item.max_per_user:
                return 'Limite de resgates atingido.', preview
            until = last + timedelta(days=item.cooldown_days)
            if until > self.now:
                return 'Aguarde o intervalo entre resgates.', dict(available_at=iso(until))
        if item.reward_type == 'extra_days':
            current = utc_date(self.profile.expiration_date)
            if not current:
                return 'É preciso ter uma assinatura com vencimento.', preview
            days = item.payload['days']
            for cap, used in [('USER', self.personal), ('GLOBAL', self.days)]:
                maximum = self.c.get('XP_STORE_DAYS_' + cap)
                if maximum and (used or 0) + days > maximum:
                    return 'Limite mensal de dias atingido.', preview
            new = vencimento_com_dias(iso(current), days, seasons.local(self.now))
            preview.update(before=self.profile.expiration_date, after=new.astimezone(timezone.utc).isoformat())
        elif item.reward_type == 'extra_screen_temp':
            if not self.limit:
                return 'Plano sem limite individual de telas.', preview
            if self.block or (utc_date(self.profile.expiration_date or self.profile.trial_end_date) or
                              datetime.max) <= self.now:
                return 'Renove o acesso antes de adicionar telas.', preview
            if 'extra_screen_temp' in self.waiting:
                return 'Aguarde a ativação da tela anterior.', preview
            if self.extra and not self.c.get('XP_STORE_STACK'):
                return 'Você já tem uma tela extra ativa.', preview
            preview.update(before=self.limit, after=self.limit + 1,
                           expected_end=iso(self.now + timedelta(hours=item.payload['hours'])))
        else:
            preview.update(expected_end=iso(self.now + timedelta(days=item.payload['validity_days'])))
        if self.balance < item.cost_xp * UNIT:
            return 'Saldo insuficiente.', preview
        preview.update(balance=self.balance // UNIT, remaining=self.balance // UNIT - item.cost_xp)
        return None, preview


def reactivation_pending(uid, job):
    if not isinstance(job, str) or not job.startswith('xp_end_'):
        return False
    return any(job == f'xp_end_{rid}' for rid in extensions.db.session.scalars(
        select(R.id).where(R.user_id == uid, R.reward_type == 'extra_days', R.status.in_(WAITING))))


def pending_operations(s, uid):
    rows = s.execute(select(R.id, R.status, R.reward_type).where(
        R.user_id == uid, R.status.in_(WAITING)).order_by(R.id))
    return [{'id': rid, 'status': status, 'type': kind} for rid, status, kind in rows]


def expenditure(s, uid):
    # Débitos e estornos de recompensas são sempre números inteiros de XP.
    entries = s.execute(select(StoreEntry.source, func.sum(StoreEntry.units)).where(
        StoreEntry.user_id == uid, StoreEntry.source.in_(['reward_redeem', 'reward_refund'])
    ).group_by(StoreEntry.source)).all()
    totals = dict(entries)
    debited = -totals.get('reward_redeem', 0) // UNIT
    refunded = totals.get('reward_refund', 0) // UNIT
    reserved = s.scalar(select(func.sum(R.cost_xp)).where(R.user_id == uid, R.status.in_((*WAITING, 'failed')))) or 0
    return {'debited': debited, 'refunded': refunded, 'reserved': reserved,
            'net': debited - refunded - reserved, 'spent': debited - refunded}


def catalog(uid):
    s = extensions.db.session
    c, now = load_or_create_config(), agora_utc()
    season = seasons.current()
    if c.get('XP_STORE_ENABLED') and c.get('XP_RESET_ENABLED') and (
            not season or (season.end_date and season.end_date <= now)):
        seasons.reset(c)
        season = seasons.current()
    state = Eligibility(s, uid, c, now, season)
    rows = []
    enabled = c.get('XP_ENABLED', True) and c.get('XP_STORE_ENABLED', False)
    if enabled:
        for item in s.scalars(items().where(Item.is_active.is_(True))):
            reason, preview = state.check(item)
            rows.append(dict(snapshot(item), stock_used=item.stock_used, reason=reason, preview=preview))
    active = [dict(name=(row.snapshot or {}).get('name') or 'Recompensa anterior', expires_at=iso(row.expires_at))
              for row in s.scalars(select(R).where(R.user_id == uid, *active_screens(now)))]
    outstanding = pending_operations(s, uid)
    watching = [r['id'] for r in outstanding if r['status'] != 'manual_review']
    history = bool(state.total) or (not enabled and s.scalar(
        select(R.id).where(R.user_id == uid).limit(1)) is not None)
    return dict(watching=watching, outstanding=outstanding, **expenditure(s, uid),
                contracted=state.profile.screen_limit if state.profile else None, has_history=history,
                enabled=enabled, server_time=iso(now), items=rows,
                balance=state.balance // UNIT, balance_units=str(state.balance),
                total=state.total, active=active, reason=state.reason, screens=state.limit)


def notify(s, row, c, kind):
    # Falhas de formatação/enfileiramento ficam isoladas da entrega do benefício.
    try:
        with s.begin_nested():
            profile = s.get(UserProfile, row.user_id) if row.user_id else None
            if not profile and kind != 'STORE_FAILURE':
                return
            values = dict(reward_name=(row.snapshot or {}).get('name') or 'Recompensa anterior', xp_reward=row.cost_xp,
                          expires_at=iso(row.expires_at) or '', redemption_id=row.id)
            if kind == 'STORE_FAILURE':
                if row.redemption_details.get('alerted'):
                    return
                row.redemption_details = dict(row.redemption_details, alerted=True)
                from ...xp_settings import DEFAULTS, VARIABLES
                channels = notices.enabled(c, kind)
                message = c.get('XP_TEMPLATE_' + kind, DEFAULTS['XP_TEMPLATE_' + kind]).format_map(
                    dict(dict.fromkeys(VARIABLES, ''), username=profile.username if profile else 'Conta removida', **values))
                if 'INTERNAL' in channels:
                    s.add(Notification(message=message, category='error', link='/settings'))
                external = [ch for ch in channels if ch != 'INTERNAL']
                if external and profile:
                    # O administrador pode não ter perfil. O registro pertence à
                    # conta do evento, os destinos são resolvidos no envio.
                    notices.enqueue(s, row.user_id, kind, row.id, message, external)
            else:
                notices.queue(s, c, profile, kind, event=row.id, **values)
    except Exception:
        log.warning('Falha ao enfileirar aviso %s do resgate %s.', kind, row.id)


def audit_event(s, row, event, **fields):
    row.revision += 1
    audit.registar_na_transacao(s, 'loja.' + event, 'resgate', row.id, dict(
        usuario=row.user_id, item=row.reward_item_id, xp=row.cost_xp,
        estado=row.status, tentativa=row.attempts, **fields))


def subscription_change(s, profile, fields, *, source='edit', payment=None, basis=None):
    """Liga a mudança à prorrogação ainda pendente, dentro do commit do perfil."""
    from .history import digest
    job = profile.expiration_job_id or ''
    if (not job.startswith('xp_end_') or not job[7:].isdigit() or len(job) > 17
            or 'expiration_date' not in fields):
        return
    row = s.get(R, int(job[7:]), with_for_update=True)
    if not row or row.user_id != profile.media_user_id or row.status not in WAITING or row.reward_type != 'extra_days':
        return
    info = row.redemption_details
    if info.get('change') or profile.expiration_date != info.get('after'):
        return
    end = fields['expiration_date']
    if end == profile.expiration_date and fields.get('expiration_job_id', job) == job:
        return
    from . import store_evidence
    now = utc_date(basis[2]) if basis and len(basis) == 3 else agora_utc()
    change = {'source': source, 'at': iso(now), 'end': end, 'job': fields.get('expiration_job_id'),
              'reference': digest([payment]) if payment else None, 'result': 'unknown'}
    if payment and basis and end:
        change.update(base=iso(utc_date(basis[0])), control=iso(utc_date(basis[1])), end=iso(utc_date(end)))
    facts = store_evidence.period(row, change, store_evidence.blocks(s, row))
    change.update(result=facts['result'], period=facts)
    row.redemption_details = dict(info, change=change)
    audit_event(s, row, 'assinatura', origem=source, resultado=change['result'])


def transition(s, row, status, c, *, delivered_at=None):
    allowed = {'pending': ('processing', 'manual_review'),
               'processing': ('completed', 'failed', 'manual_review'),
               'manual_review': ('processing', 'completed', 'failed', 'closed'),
               'failed': ('refunded', 'manual_review'),
               'completed': {'extra_days': (), 'extra_screen_temp': ('expired',),
                             'discount_coupon': ('expired', 'refunded')}[row.reward_type]}
    if status not in allowed.get(row.status, ()):
        raise ValueError('Transição inválida.')
    details = row.redemption_details
    if status == 'completed':
        if row.reward_type == 'extra_days' and details.get('change', {}).get('result') == 'partial':
            raise ValueError('Período parcialmente comprovado.')
        if details.get('unblock') and not (details.get('reactivated') or details.get('included_at')):
            raise ValueError('Reativação sem confirmação.')
        if row.reward_type != 'extra_days' and not row.expires_at:
            raise ValueError('Falta validade.')
        row.delivered_at = delivered_at or agora_utc()
    if status == 'closed' and not (details.get('exception') and details.get('closure', {}).get('acknowledged')):
        raise ValueError('É necessária uma decisão excepcional registrada.')
    if status == 'refunded' and not details.get('compensated'):
        raise ValueError('Compensação sem lançamento.')
    if status in ('failed', 'refunded', 'manual_review', 'closed'):
        row.next_attempt = None
    row.status = status
    audit_event(s, row, status, before=details.get('before'), after=details.get('after'),
                motivo=row.review_reason or row.last_error)
    kind = {'completed': 'STORE_REDEEM', 'failed': 'STORE_FAILURE', 'manual_review': 'STORE_REVIEW',
            'expired': 'STORE_EXPIRE', 'refunded': 'STORE_REFUND'}.get(status)
    if kind:
        notify(s, row, c, kind)


def coupon_state(s, row, coupon):
    if not coupon or not row.coupon_id:
        return {'used': False, 'reserved': False, 'refundable': False}
    used = bool(coupon.use_count or s.scalar(select(CouponUsage.id).where(
        CouponUsage.coupon_id == coupon.id).limit(1)))
    reserved = bool(s.scalar(select(PixPayment.txid).where(func.upper(PixPayment.coupon_code) == coupon.code,
                    PixPayment.status.in_(['ATIVA', 'PROCESSANDO', 'CONCLUIDA'])).limit(1)))
    eligible = (coupon.owner_id == row.user_id and row.user_id and coupon.is_active and
                not coupon.deleted_at and coupon.expires_at and coupon.expires_at > agora_utc())
    return {'used': used, 'reserved': reserved, 'refundable': bool(eligible and not used and not reserved)}


def valid_reservation(s, row, *, lock=True):
    rows = s.execute(select(StoreEntry.source, StoreEntry.units, StoreEntry.hundredths).where(
        StoreEntry.user_id == row.user_id,
        StoreEntry.event_id.in_([f'redeem:{row.id}', f'refund:{row.id}']))).all()
    item = s.get(Item, row.reward_item_id, with_for_update=lock)
    if rows != [('reward_redeem', -row.cost_xp * UNIT, 0)] or not item or not item.stock_used:
        return False
    consumed = s.scalar(select(func.count(R.id)).where(
        R.reward_item_id == item.id, R.status != 'refunded'))
    return consumed == item.stock_used


def refund(s, row, c, reason='Falha local confirmada.', *, preserve_expiry=False):
    """Única compensação, na transação serializada do resgate."""
    if (not row.user_id or row.reverted_at or row.status not in ('failed', 'completed')
            or not valid_reservation(s, row)):
        return False
    details = row.redemption_details
    from .store_evidence import has_delivery
    if details.get('uncertain') or has_delivery(details):
        return False
    if row.status == 'completed':
        if row.reward_type != 'discount_coupon' or not row.coupon_id:
            return False
        coupon = s.get(Coupon, row.coupon_id, with_for_update=True)
        if not coupon_state(s, row, coupon)['refundable']:
            return False
        coupon.is_active = False
    elif row.delivered_at or row.coupon_id:
        return False
    elif row.reward_type == 'extra_days' and preserve_expiry:
        if not details.get('absence_verified') or details.get('change', {}).get('result') == 'included':
            return False
    elif row.reward_type == 'extra_days' and row.days:
        # Só desfaz uma prorrogação ainda nossa, sem acesso desde o vencimento.
        profile = s.get(UserProfile, row.user_id, with_for_update=True)
        block = s.get(BlockedUser, row.user_id)
        if (not profile or not block or not details.get('unblock') or
                block.block_reason not in EXPIRATION_BLOCKS or block.blocked_at != details.get('blocked_at') or
                profile.expiration_job_id != f'xp_end_{row.id}' or profile.expiration_date != details.get('after') or
                profile.trial_job_id or profile.trial_end_date or
                not utc_date(details.get('before')) or utc_date(details['before']) > row.created_at):
            return False
        profile.expiration_date = details['before']
        profile.expiration_job_id = details.get('old_job')
        profile.trial_job_id = details.get('old_trial')
        profile.trial_end_date = details.get('trial_end')
    ledger.store_post(s, row.user_id, f'refund:{row.id}', 'reward_refund', row.cost_xp * UNIT, reason=reason)
    s.get(Item, row.reward_item_id, with_for_update=True).stock_used -= 1
    row.reverted_at = agora_utc()
    row.redemption_details = dict(details, compensated=True)
    row.last_error = reason
    row.review_reason = None
    transition(s, row, 'refunded', c)
    return True


def apply_benefit(s, row, state, preview):
    payload = row.snapshot['payload']
    row.redemption_details = dict(preview, server=server_key(state.c))
    if row.reward_type == 'extra_days':
        profile = state.profile
        row.days = payload['days']
        row.redemption_details = dict(row.redemption_details, trial_end=profile.trial_end_date,
                                      period_zone=str(seasons.zone()),
                                      blocked_at=state.block.blocked_at if state.block else None,
                                      old_job=profile.expiration_job_id,
                                      old_trial=profile.trial_job_id, unblock=bool(state.block))
        profile.expiration_date = preview['after']
        profile.trial_end_date = profile.trial_job_id = None
        profile.expiration_job_id = f'xp_end_{row.id}'
        row.next_attempt = state.now
    elif row.reward_type == 'extra_screen_temp':
        initial = composition(s, row.user_id, state.profile.screen_limit, state.now)
        row.redemption_details = dict(row.redemption_details, original=initial, quantity=1)
        if (state.c.get('MEDIA_SERVER_TYPE', 'plex').lower() == 'jellyfin'
                or getattr(extensions.media_server, 'stream_limit', None) is not None):
            row.next_attempt = state.now
        else:
            row.expires_at = state.now + timedelta(hours=payload['hours'])
    elif row.reward_type == 'discount_coupon':
        row.expires_at = state.now + timedelta(days=payload['validity_days'])
        coupon = Coupon(owner_id=row.user_id, code='XP' + secrets.token_hex(16).upper(),
                        discount_type='percentage', value=payload['percent'], max_uses=1,
                        expires_at=row.expires_at)
        s.add(coupon)
        s.flush()
        row.coupon_id = coupon.id
    else:
        raise ValueError('Tipo de recompensa inválido.')


def redeem_reward(user_id, item_id, key, version):
    uid = normalize_user_id(user_id)
    # Compartilhada com renovação Pix/manual e com o bloqueio por vencimento.
    with trava_por_chave('acesso', uid):
        with ledger.transaction() as s:
            s.get(UserProfile, uid, with_for_update=True)
            existing = s.scalar(select(R).filter_by(user_id=uid, idempotency_key=key))
            if existing:
                if existing.reward_item_id != item_id or (existing.snapshot or {}).get('version') != version:
                    raise StoreError('Esta chave já foi usada para outra operação.')
                return existing.response
            item = s.get(Item, item_id, with_for_update=True)
            if not item or item.archived_at:
                raise StoreError('Recompensa não encontrada.', 404)
            if item.version != version:
                raise StoreError('A recompensa mudou. Confira as condições e confirme novamente.')
            c, now = load_or_create_config(), agora_utc()
            season, _ = seasons.reconcile(s, c, now)
            state = Eligibility(s, uid, c, now, season)
            reason, preview = state.check(item)
            if reason:
                raise StoreError(reason)
            from ...xp_settings import DEFAULTS
            conditions = {k: c.get(k, v) for k, v in DEFAULTS.items() if k.startswith('XP_STORE_')}
            row = R(user_id=uid, idempotency_key=key, reward_item_id=item.id,
                    cost_xp=item.cost_xp, snapshot=dict(snapshot(item), conditions=conditions),
                    reward_type=item.reward_type, season_id=state.season_id, created_at=now)
            s.add(row)
            s.flush()
            transition(s, row, 'processing', c)
            ledger.store_post(s, uid, f'redeem:{row.id}', 'reward_redeem', -row.cost_xp * UNIT)
            item.stock_used += 1
            s.flush()
            try:
                # Nenhuma chamada externa neste savepoint. Se falhar, sabemos que não entregou.
                with s.begin_nested():
                    apply_benefit(s, row, state, preview)
            except Exception as error:
                log.warning('Entrega local %s revertida (%s).', row.id, type(error).__name__)
                transition(s, row, 'failed', c)
                refund(s, row, c)
            else:
                audit_event(s, row, 'registro')
                if row.next_attempt:
                    row.recovery_started = now
                if not row.redemption_details.get('unblock') and not (
                        row.reward_type == 'extra_screen_temp' and row.next_attempt):
                    transition(s, row, 'completed', c)
            row.response = dict(id=row.id, status=row.status, balance=ledger.store_balance(s, uid) // UNIT,
                                name=item.name, cost_xp=row.cost_xp, expires_at=iso(row.expires_at))
        extensions.db.session.expire_all()
    if row.next_attempt and (row.reward_type != 'extra_days' or getattr(extensions.scheduler, 'running', False)):
        from .store_jobs import reconcile
        reconcile(row.id)
    return row.response
