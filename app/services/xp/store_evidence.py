"""Fatos de uma apuração. Uma leitura atual não prova o uso histórico."""

from datetime import UTC, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from ...config import load_or_create_config
from ...models import AuditLog, BlockedUser, PixPayment, UserProfile, agora_utc
from . import seasons, store
from .history import digest
from .screens import composition

MESSAGES = {
    'PARTIAL_PERIOD': 'Somente parte do período da recompensa foi comprovada.',
    'FULL_PERIOD': 'O período integral foi comprovado.',
    'MISSING_PERIOD': 'O prazo original está ausente ou é inconsistente.',
    'MISSING_LINK': 'Não foi possível comprovar o vínculo da renovação com os dias da loja.',
    'DIFFERENT_BASIS': 'A base de cálculo diverge do vencimento da recompensa.',
    'NO_PROVEN_GAIN': 'A projeção não demonstra ganho de prazo.',
    'INDEPENDENT_RENEWAL': 'A renovação não incorporou os dias da loja.',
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
        if row.reward_type == 'extra_days':
            state['blocks'] = blocks(s, row)
            if block and block.blocked_at:
                state['blocks'].append(block.blocked_at)
    return state


def signature(state, config):
    return digest([state, store.server_key(config)])


# A tolerância é aplicada uma só vez, ao total, para acomodar a precisão
# diferente das datas legadas e o intervalo entre cálculo e persistência.
PRECISION = timedelta(seconds=1)
SECOND = timedelta(seconds=1)


def screen_hours(row):
    hours = ((row.snapshot or {}).get('payload') or {}).get('hours')
    if type(hours) is not int or not 1 <= hours <= 8760:
        hours = row.redemption_details.get('reconstructed', {}).get('hours')
    return hours if type(hours) is int and 1 <= hours <= 8760 else None


def blocks(s, row):
    """Uma confirmação pontual não autoriza atravessar um novo bloqueio."""
    return [store.iso(at) for at in s.scalars(select(AuditLog.timestamp).where(
        AuditLog.alvo_tipo == 'utilizador', AuditLog.alvo_id == row.user_id,
        AuditLog.acao == 'utilizador.bloquear', AuditLog.timestamp >= row.created_at,
    ).order_by(AuditLog.timestamp))]


def _covered(intervals):
    """União de intervalos semiabertos em UTC, sem arredondar cada parcela."""
    total, last = timedelta(), None
    for start, end in sorted(intervals):
        if last is not None:
            start = max(start, last)
        if end > start:
            total += end - start
            last = end
    return total


def original_period(row):
    info = row.redemption_details
    before, end = store.utc_date(info.get('before')), store.utc_date(info.get('after'))
    if not row.created_at or not row.days or not 1 <= row.days <= 365 or not before or not end:
        return None
    start = max(row.created_at, before)
    # O prazo nasce no calendário comercial. Em horário de verão um dia pode
    # durar 23 ou 25 horas. A duração persistida sobrevive a trocas de fuso.
    try:
        zone = ZoneInfo(info['period_zone']) if info.get('period_zone') else seasons.zone()
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None
    local = start.replace(tzinfo=UTC).astimezone(zone)
    expected = (local + timedelta(days=row.days)).astimezone(UTC).replace(tzinfo=None)
    if abs(expected - end) > PRECISION or end <= start:
        return None
    return start, end


def period(row, change, blocked=()):
    """Mede apenas acesso atribuído à loja e a diferença entre duas projeções da mesma compra."""
    info = row.redemption_details
    result = {'result': 'unknown', 'reason': 'MISSING_PERIOD'}
    original = original_period(row)
    if not original:
        return result
    start, end = original
    duration = end - start
    result.update(total=duration // SECOND, reason='MISSING_LINK')
    at, base, control, actual = (store.utc_date(change.get(k)) for k in ('at', 'base', 'control', 'end'))
    if (not all((at, base, control, actual)) or change.get('source') not in ('pix', 'manual', 'credit')
            or not change.get('reference') or not change.get('job') or at < row.created_at
            or at < start or control < at or actual < control or not isinstance(info.get('unblock'), bool)):
        return result
    independent = actual == control and abs(base - at) <= PRECISION and at >= end
    if not independent and (abs(base - end) > PRECISION or at > end + PRECISION):
        result.update(reason='DIFFERENT_BASIS')
        return result

    # Usar o ganho somente na ponta final da renovação. O próprio período
    # pago nunca entra no cálculo. Uma mudança de âncora pode comprimir o ganho.
    added = min(duration, actual - control)
    spans = [(actual - added, actual)]
    activation = store.utc_date(info.get('reactivated'))
    activated = store.utc_date(info.get('unblocked_at'))
    if activation and activated:
        if not row.created_at <= activated <= activation:
            return result
        activation = activated
    if info.get('unblock') is False:
        activation = start
    records = info.get('records', [])
    documented = next((r for r in reversed(records) if r.get('finding') == 'delivered'), {})
    documented_start = store.utc_date(documented.get('date'))
    verified_end = store.utc_date(documented.get('access_until'))
    if documented_start and verified_end:
        if not row.created_at <= documented_start < verified_end <= min(end, at):
            return result
        activation = documented_start
    cutoff = min(end, at)
    if activation and row.created_at <= activation < cutoff:
        begin = max(start, activation)
        stop = min(cutoff, verified_end or cutoff)
        for value in blocked:
            block = store.utc_date(value)
            if block and activation <= block < stop:
                stop = block
        if begin < stop:
            spans.append((begin, stop))
            result['access_start'] = store.iso(begin)
    access = _covered(spans[1:])
    proven = min(duration, _covered(spans))
    missing = duration - proven
    if proven and missing <= PRECISION:
        missing = timedelta()
        classification, reason = 'included', 'FULL_PERIOD'
    elif proven:
        classification, reason = 'partial', 'PARTIAL_PERIOD'
    elif independent:
        classification, reason = 'independent', 'INDEPENDENT_RENEWAL'
    else:
        classification, reason = 'unknown', 'NO_PROVEN_GAIN'
    result.update(result=classification, reason=reason, access=access // SECOND,
                  added=added // SECOND, missing=(missing + SECOND - timedelta(microseconds=1)) // SECOND)
    return result


def assessment(row, state):
    change = row.redemption_details.get('change') or {}
    if (state and change.get('job') and state['job'] == change['job']
            and store.utc_date(state['end']) == store.utc_date(change.get('end'))
            and any(p['linked'] and p['status'] == 'CONCLUIDA' for p in state['payments'])
            and not any(p['status'] == 'PROCESSANDO' for p in state['payments'])
            and store.utc_date(change.get('at'))
            and not any(not p['linked'] and store.utc_date(p['date']) >= store.utc_date(change['at'])
                        for p in state['payments'])):
        return period(row, change, state['blocks'])
    return period(row, {})


def renewal(row, state):
    return assessment(row, state)['result']


def reassess(s, row):
    """Reavalia pendências na transação da loja. Consultas e registros finais são somente leitura."""
    info = row.redemption_details
    change = info.get('change') or {}
    if row.status not in store.WAITING or row.reward_type != 'extra_days' or not change:
        return
    facts = assessment(row, basis(s, row))
    old = change.get('result')
    if change.get('period') == facts and old == facts['result']:
        return
    history = change.get('classifications', [])
    if old != facts['result']:
        history = [*history, {'result': old, 'period': change.get('period'), 'at': store.iso(agora_utc())}]
    change = dict(change, result=facts['result'], period=facts, classifications=history)
    row.redemption_details = dict(info, change=change)
    store.audit_event(s, row, 'reclassificacao', anterior=old, resultado=facts['result'], motivo=facts['reason'])


def has_delivery(info):
    change = info.get('change') or {}
    return bool(info.get('reactivated') or info.get('unblocked_at') or info.get('included_at')
                or change.get('result') in ('partial', 'included')
                or any(h['result'] in ('partial', 'included') for h in change.get('classifications', []))
                or any(r.get('finding') in ('delivered', 'used_unknown') for r in info.get('records', [])))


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
        {k: entry.get(k) for k in ('finding', 'date', 'access_until', 'actor', 'at', 'evidence')}
        for entry in info.get('records', [])
    ]
    details['missing'] = []
    if not (row.snapshot or {}).get('payload'):
        details['missing'].append('Condições da recompensa')
    details['closure'] = info.get('closure')
    if row.reward_type == 'extra_screen_temp':
        details['hours'] = screen_hours(row)
        details['reconstructed'] = info.get('reconstructed')
        if not details['hours']:
            details['missing'].append('Duração original em horas')
        if not row.delivered_at and not any(r.get('date') for r in details['records']):
            details['missing'].append('Data de ativação')
        if not row.expires_at:
            details['missing'].append('Data de expiração')
    if info.get('legacy') and not details['reason_code']:
        details['reason_code'] = 'LEGACY_INCOMPLETE'
    if row.reward_type == 'extra_days' and info.get('change'):
        if not original_period(row):
            details['missing'].append('Intervalo original verificável')
        if not info['change'].get('control'):
            details['missing'].append('Projeção sem a recompensa')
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
        facts = assessment(row, state)
        details.update(period=facts, explanation=MESSAGES[facts['reason']], paid_end=change.get('end'),
                       days=row.days, prior=change.get('classifications', []),
                       suspect=bool(row.status == 'completed' and change.get('result') == 'included'
                                    and facts['result'] != 'included'))
        details.update(
            payments=[{k: p[k] for k in ('date', 'status', 'linked')} for p in state['payments'][:10]],
            source=change.get('source'),
            change_at=change.get('at'),
            payment_base=change.get('base'),
            control=change.get('control'),
            renewal=facts['result'],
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
