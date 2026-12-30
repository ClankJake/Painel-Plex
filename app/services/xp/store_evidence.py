"""Fatos de uma apuração. Uma leitura atual não prova o uso histórico."""

from sqlalchemy import select

from ...config import load_or_create_config
from ...models import AuditLog, BlockedUser, PixPayment, UserProfile, agora_utc
from . import store
from .history import digest
from .screens import composition

MESSAGES = {
    'ACCOUNT_MISSING': 'Conta removida ou não localizada.',
    'SERVER_CHANGED': 'O servidor de mídia mudou.',
    'SUBSCRIPTION_CHANGED': 'O vencimento foi alterado após o resgate.',
    'PLAN_CHANGED': 'O plano contratado foi alterado após o resgate.',
    'SCREEN_LIMIT_CHANGED': 'A composição do limite de telas mudou durante a sincronização.',
    'REMOTE_LIMIT_MISMATCH': 'O limite remoto diverge do limite esperado.',
    'ADMIN_BLOCKED': 'A conta recebeu um bloqueio administrativo posterior.',
    'ACCOUNT_INACTIVE': 'A conta está inativa ou com um convite pendente.',
    'BENEFIT_EXPIRED': 'O prazo do benefício terminou antes da confirmação.',
    'UNLIMITED': 'O plano atual não tem limite individual.',
    'DELIVERY_UNCERTAIN': 'Não foi possível confirmar a entrega do benefício.',
    'REMOTE_UNAVAILABLE': 'O servidor de mídia está indisponível.',
    'NO_PLUGIN': 'Não foi possível confirmar o estado do StreamLimiter.',
    'SCHEDULE': 'Reagendamento pendente.',
    'ATTEMPT_LIMIT': 'Limite de recuperação atingido.',
    'PAYMENT_AFTER_REDEMPTION': 'Foi identificada uma renovação posterior ao resgate.',
    'LEGACY_INCOMPLETE': 'O registro antigo não possui evidências suficientes.',
    'OPERATOR_REVIEW': 'Revisão solicitada pela administração.',
}


def payments(s, row):
    """Não inclui códigos, dados bancários nem identificadores do provedor na resposta."""
    if not row.user_id or row.reward_type != 'extra_days':
        return []
    change = row.redemption_details.get('change', {})
    rows = s.execute(
        select(PixPayment.txid, PixPayment.created_at, PixPayment.status)
        .where(
            PixPayment.media_user_id == row.user_id,
            PixPayment.status.in_(['CONCLUIDA', 'PROCESSANDO']),
            PixPayment.is_proration.is_(False),
        )
        .order_by(PixPayment.created_at.desc(), PixPayment.txid)
    )
    result = []
    for txid, date, status in rows:
        linked = change.get('reference') == digest([txid])
        if linked or (store.utc_date(date) and store.utc_date(date) >= row.created_at):
            result.append({'date': date, 'status': status, 'linked': linked, 'identity': digest([txid])})
    return result


def basis(s, row):
    """Estado que precisa continuar idêntico entre apuração, leitura e decisão."""
    profile = s.get(UserProfile, row.user_id) if row.user_id else None
    if not profile:
        return None
    block = s.get(BlockedUser, row.user_id)
    state = {
        'status': profile.status,
        'invite': bool(profile.pending_invite_link),
        'end': profile.expiration_date,
        'job': profile.expiration_job_id,
        'server': profile.media_server_type,
        'block': (block.block_reason or 'unknown') if block else None,
        'blocked_at': block.blocked_at if block else None,
    }
    if row.reward_type == 'extra_screen_temp':
        state.update(composition(s, row.user_id, profile.screen_limit, agora_utc(), row.id))
    else:
        state['payments'] = payments(s, row)
    return state


def signature(state, config):
    return digest([state, store.server_key(config)])


def renewal(row, state):
    change = row.redemption_details.get('change') or {}
    if (
        state
        and change
        and state['job'] == change['job']
        and state['end'] == change['end']
        and any(p['linked'] and p['status'] == 'CONCLUIDA' for p in state['payments'])
    ):
        return change['result']
    return 'unknown'


def report(s, row):
    info = row.redemption_details
    state = basis(s, row)
    details = {
        key: info.get(key)
        for key in (
            'before',
            'after',
            'scheduled',
            'unblock',
            'reactivated',
            'uncertain',
            'legacy',
            'original',
            'quantity',
            'original_target',
            'target',
            'remote',
            'checked_at',
            'requested_at',
            'original_requested_at',
            'historical',
            'unblocked_at',
            'included_at',
            'resolved_at',
            'confirmed_at',
            'reason_code',
            'exception',
        )
    }
    details['context'] = signature(state, load_or_create_config())
    details['original_target'] = info.get('original_target', info.get('target'))
    details['records'] = [
        {k: entry.get(k) for k in ('finding', 'date', 'actor', 'at', 'evidence')}
        for entry in info.get('records', [])
    ]
    details['missing'] = []
    if not row.snapshot.get('payload'):
        details['missing'].append('Condições da recompensa')
    if info.get('legacy') and not details['reason_code']:
        details['reason_code'] = 'LEGACY_INCOMPLETE'
    if not state or row.reward_type == 'discount_coupon':
        if row.reward_type != 'discount_coupon':
            details['missing'].append('Perfil da conta')
        return details
    details.update(
        current_end=state['end'],
        blocked=bool(state['block']),
        active=state['status'] == 'active',
        expired=bool(store.utc_date(state['end']) and store.utc_date(state['end']) <= agora_utc()),
    )
    if row.reward_type == 'extra_screen_temp':
        remaining = row.status in store.WAITING or (
            row.status == 'completed' and row.expires_at and row.expires_at > agora_utc()
        )
        details.update(
            base=state['base'],
            others=len(state['bonuses']),
            desired=state['limit'] + int(bool(remaining)) if state['base'] else 0,
        )
        if not info.get('original'):
            details['missing'].append('Composição do plano original')
        if info.get('remote') is None:
            details['missing'].append('Leitura do limite remoto')
    else:
        change = info.get('change', {})
        details.update(
            payments=[{k: p[k] for k in ('date', 'status', 'linked')} for p in state['payments'][:10]],
            source=change.get('source'),
            change_at=change.get('at'),
            payment_base=change.get('base'),
            control=change.get('control'),
            renewal=renewal(row, state),
            changed=state['end'] != info.get('after'),
        )
        if not info.get('after'):
            details['missing'].append('Vencimento calculado')
        if info.get('unblock') is not False and not info.get('reactivated'):
            details['missing'].append('Confirmação original do desbloqueio')
        details['events'] = [
            {'action': action, 'date': store.iso(date)}
            for action, date in s.execute(
                select(AuditLog.acao, AuditLog.timestamp)
                .where(
                    AuditLog.alvo_tipo == 'utilizador',
                    AuditLog.alvo_id == row.user_id,
                    AuditLog.timestamp >= row.created_at,
                    AuditLog.acao.in_(
                        [
                            'utilizador.bloquear',
                            'utilizador.desbloquear',
                            'utilizador.renovar',
                            'utilizador.editar_perfil',
                        ]
                    ),
                )
                .order_by(AuditLog.id.desc())
                .limit(12)
            )
        ]
    return details
