"""Loja de XP. A entrega local e seu recibo compartilham a transação do extrato."""
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select

from ... import extensions
from ...config import load_or_create_config
from ...locks import trava_por_chave
from ...models import (BlockedUser, Coupon, Notification, RewardItem as Item,
                       RewardRedemption as R, StoreEntry, UserProfile, agora_utc)
from ...utils.identity import normalize_user_id
from .. import audit
from ..media_server.administracao import vencimento_com_dias
from . import UNIT, ledger, notices, seasons
from .screens import active_screens, effective_limit, extras

log = logging.getLogger(__name__)
COUNTED = ('pending', 'processing', 'completed', 'expired')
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
        self.pending_screen = s.scalar(select(R.id).where(
            R.user_id == uid, R.reward_type == 'extra_screen_temp', R.status == 'processing').limit(1))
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
            if self.pending_screen:
                return 'Aguarde a ativação da tela anterior.', preview
            if self.extra and not self.c.get('XP_STORE_STACK'):
                return 'Você já tem uma tela extra ativa.', preview
            preview.update(before=self.limit, after=self.limit + 1)
        if self.balance < item.cost_xp * UNIT:
            return 'Saldo insuficiente.', preview
        return None, preview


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
    active = [dict(name=row.snapshot['name'], expires_at=iso(row.expires_at))
              for row in s.scalars(select(R).where(R.user_id == uid, *active_screens(now)))]
    return dict(enabled=enabled, server_time=iso(now), items=rows, balance=state.balance // UNIT, balance_units=str(state.balance),
                total=state.total, active=active, reason=state.reason, screens=state.limit)


def notify(s, row, c, kind):
    # Falhas de formatação/enfileiramento ficam isoladas da entrega do benefício.
    try:
        with s.begin_nested():
            profile = s.get(UserProfile, row.user_id) if row.user_id else None
            if not profile:
                return
            values = dict(reward_name=row.snapshot['name'], xp_reward=row.cost_xp,
                          expires_at=iso(row.expires_at) or '', redemption_id=row.id)
            if kind == 'STORE_FAILURE':
                from ...xp_settings import DEFAULTS, VARIABLES
                channels = notices.enabled(c, kind)
                message = c.get('XP_TEMPLATE_' + kind, DEFAULTS['XP_TEMPLATE_' + kind]).format_map(
                    dict(dict.fromkeys(VARIABLES, ''), username=profile.username, **values))
                if 'INTERNAL' in channels:
                    s.add(Notification(message=message, category='error', link='/settings'))
                external = [ch for ch in channels if ch != 'INTERNAL']
                if external:
                    # O administrador pode não ter perfil. O registro pertence à
                    # conta do evento, os destinos são resolvidos no envio.
                    notices.enqueue(s, row.user_id, kind, row.id, message, external)
            else:
                notices.queue(s, c, profile, kind, event=row.id, **values)
    except Exception:
        log.warning('Falha ao enfileirar aviso %s do resgate %s.', kind, row.id)


def transition(s, row, status, c):
    allowed = {'pending': ('processing',), 'processing': ('completed', 'failed'),
               'failed': ('refunded',), 'completed': ('expired',) if row.reward_type != 'extra_days' else ()}
    if status not in allowed.get(row.status, ()):
        raise ValueError('Transição inválida.')
    row.status = status
    audit.registar_na_transacao(s, 'loja.' + status, 'resgate', row.id, dict(
        usuario=row.user_id, item=row.reward_item_id, xp=row.cost_xp, **row.redemption_details))
    kind = {'completed': 'STORE_REDEEM', 'failed': 'STORE_FAILURE',
            'expired': 'STORE_EXPIRE', 'refunded': 'STORE_REFUND'}.get(status)
    if kind:
        notify(s, row, c, kind)


def refund(s, row, c):
    # Somente o rollback confirmado da entrega local permite este caminho.
    if row.status != 'failed':
        return False
    ledger.store_post(s, row.user_id, f'refund:{row.id}', 'reward_refund', row.cost_xp * UNIT)
    s.get(Item, row.reward_item_id).stock_used -= 1
    row.reverted_at = agora_utc()
    transition(s, row, 'refunded', c)
    return True


def apply_benefit(s, row, state, preview):
    payload = row.snapshot['payload']
    row.redemption_details = preview
    if row.reward_type == 'extra_days':
        profile = state.profile
        row.days = payload['days']
        row.redemption_details = dict(preview, old_job=profile.expiration_job_id,
                                      old_trial=profile.trial_job_id, unblock=bool(state.block))
        profile.expiration_date = preview['after']
        profile.trial_end_date = profile.trial_job_id = None
        profile.expiration_job_id = f'xp_end_{row.id}'
        row.next_attempt = state.now
    elif row.reward_type == 'extra_screen_temp':
        if getattr(extensions.media_server, 'stream_limit', None) is not None:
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
                if existing.reward_item_id != item_id or existing.snapshot['version'] != version:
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
            conditions = {k: v for k, v in c.items() if k.startswith('XP_STORE_')}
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
