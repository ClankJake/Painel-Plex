"""Conflitos de plano e de vigência após uma entrega inconclusiva."""

from datetime import UTC, timedelta
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import (
    AuditLog,
    BlockedUser,
    Coupon,
    PixPayment,
    RewardItem,
    StoreEntry,
    UserProfile,
    agora_utc,
)
from app.models import RewardRedemption as R
from app.services.media_server.plex.subscription_manager import PlexSubscriptionManager
from app.services.xp import UNIT, screens, store
from app.services.xp import store_jobs as jobs
from tests import test_xp_store
from tests.test_loja_recuperacao import REASON, admin, expired, force, plugin
from tests.test_xp_store import ADMIN, API, COUPON, SCREEN, add, balance, race, redeem

pytestmark = pytest.mark.integration
setup = test_xp_store.setup
shop = test_xp_store.shop


def conflict(config_file, monkeypatch, base=3):
    remote = plugin(monkeypatch, True)
    config_file(XP_STORE_ATTEMPTS=1)
    remote.definir_limite.side_effect = TimeoutError()
    redeem(add(SCREEN, max_stock=1))
    row = R.query.filter_by(status='manual_review').one()
    profile = db.session.get(UserProfile, '2')
    profile.screen_limit = base
    db.session.commit()
    remote.limite_individual.return_value = base
    return row, profile, remote


def act(row, action, **args):
    return jobs.intervene(row.id, '1', action, row.revision, True, REASON, **args)


def test_alvo_antigo_agora_contratado(shop, config_file, monkeypatch):
    row, profile, remote = conflict(config_file, monkeypatch)
    for action in ('verify', 'retry'):
        act(row, action)
        assert row.status == 'manual_review'
        assert 'plano' in row.review_reason.lower()
    assert remote.definir_limite.call_count == 1
    assert profile.screen_limit == 3


def test_acesso_posterior_nao_prova_entrega(shop, config_file, monkeypatch):
    profile, server = expired(config_file, monkeypatch)
    redeem(add())
    row = R.query.one()
    profile.expiration_date = (agora_utc() + timedelta(days=60)).isoformat()
    profile.expiration_job_id = 'compra'
    force(row)
    server.get_user_by_id.return_value = {'id': '2'}
    shop.remove_blocked_user('2')
    with pytest.raises(store.StoreError):
        act(row, 'resolve')
    assert row.status == 'manual_review' and not row.delivered_at


def document(row, finding='absent', start=None):
    act(
        row,
        'record',
        finding=finding,
        reference='Registro de suporte e histórico conferidos',
        delivered_at=store.iso(start),
    )


@pytest.mark.parametrize('base', [1, 3, 4])
def test_aplicar_sobre_plano_atual_sem_novo_debito(shop, config_file, monkeypatch, base):
    row, profile, remote = conflict(config_file, monkeypatch, base)
    act(row, 'verify')
    assert row.redemption_details['remote'] == base and row.redemption_details['original_target'] == 3
    with pytest.raises(store.StoreError):
        act(row, 'refund')
    document(row)
    remote.definir_limite.side_effect = None
    remote.definir_limite.return_value = True
    args = (row.id, '1', 'apply', row.revision, True, REASON)
    for _ in range(2):
        jobs.intervene(*args)
    assert row.status == 'completed' and row.delivered_at and profile.screen_limit == base
    assert screens.effective_limit('2', base) == base + 1
    remote.definir_limite.assert_called_with('2', base + 1)
    assert remote.definir_limite.call_count == 2 and balance() == 50 * UNIT
    assert StoreEntry.query.filter_by(source='reward_redeem').count() == 1
    with pytest.raises(store.StoreError):
        act(row, 'refund')


@pytest.mark.parametrize('base', [0, 3, 4])
def test_estorno_confirmado_plano_novo_concorrente(app, shop, config_file, monkeypatch, base):
    row, profile, remote = conflict(config_file, monkeypatch, base)
    document(row)
    if base == 0:
        with pytest.raises(store.StoreError):
            act(row, 'apply')
    rid, revision = row.id, row.revision
    args = (rid, '1', 'refund', revision, True, REASON)
    race(
        app,
        lambda: jobs.intervene(*args),
        lambda: jobs.intervene(rid, '3', 'refund', revision, True, REASON),
        jobs.process,
    )
    db.session.expire_all()
    assert row.status == 'refunded' and balance() == 100 * UNIT and profile.screen_limit == base
    assert (profile.xp, profile.lifetime_xp) == (123, 500)
    assert sum(e.units for e in StoreEntry.query.filter_by(user_id='2')) == balance()
    assert StoreEntry.query.filter_by(source='reward_refund').count() == 1
    assert RewardItem.query.one().stock_used == 0 and remote.definir_limite.call_count == 1


@pytest.mark.parametrize('expire', [True, False])
def test_outro_bonus_preservado_ou_expira(shop, config_file, monkeypatch, expire):
    config_file(XP_STORE_STACK=True)
    redeem(add(SCREEN, cost_xp=10), 'primeira')
    other = R.query.one()
    row, profile, remote = conflict(config_file, monkeypatch, 3)
    assert row.redemption_details['original'] == {'base': 2, 'bonuses': [other.id], 'limit': 3}
    assert row.redemption_details['target'] == 4
    if expire:
        other.expires_at = agora_utc() - timedelta(seconds=1)
        db.session.commit()
    remote.limite_individual.return_value = 3 if expire else 4
    act(row, 'verify')
    assert row.status == 'manual_review'
    document(row)
    remote.definir_limite.side_effect = None
    remote.definir_limite.return_value = True
    act(row, 'apply')
    expected = 4 if expire else 5
    remote.definir_limite.assert_called_with('2', expected)
    assert screens.effective_limit('2', 3) == expected and profile.screen_limit == 3


def test_uso_anterior_nao_reinicia_prazo(shop, config_file, monkeypatch):
    row, profile, remote = conflict(config_file, monkeypatch)
    start = agora_utc() - timedelta(hours=7)
    row.created_at = start - timedelta(minutes=1)
    row.redemption_details = dict(row.redemption_details, requested_at=store.iso(start))
    db.session.commit()
    document(row, 'delivered', start)
    with pytest.raises(store.StoreError):
        act(row, 'refund')
    with pytest.raises(store.StoreError):
        document(row)
    act(row, 'resolve')
    end = start + timedelta(hours=24)
    assert row.expires_at == end and row.delivered_at == start and row.status == 'completed'
    remote.definir_limite.side_effect = None
    remote.definir_limite.return_value = True
    jobs.process()
    assert row.expires_at == end and row.next_attempt is None and profile.screen_limit == 3
    remote.definir_limite.assert_called_with('2', 4)


def test_plano_muda_durante_a_leitura(shop, config_file, monkeypatch):
    row, profile, remote = conflict(config_file, monkeypatch)
    document(row)

    def change(uid):
        shop.set_user_profile(uid, {'screen_limit': 4})
        return 3

    remote.limite_individual.side_effect = change
    with pytest.raises(store.StoreError):
        act(row, 'apply')
    with pytest.raises(store.StoreError):
        act(row, 'refund')
    assert row.status == 'manual_review' and profile.screen_limit == 4 and remote.definir_limite.call_count == 1


@pytest.mark.parametrize('action', ['refund', 'apply'])
def test_resultado_inconclusivo_exige_apuracao(shop, config_file, monkeypatch, action):
    row, _, remote = conflict(config_file, monkeypatch)
    document(row)
    remote.limite_individual.return_value = None
    with pytest.raises(store.StoreError):
        act(row, action)
    assert row.status == 'manual_review' and balance() == 50 * UNIT and row.next_attempt is None


def renewal(shop, config_file, monkeypatch, independent):
    profile, server = expired(config_file, monkeypatch)
    redeem(add())
    row = R.query.one()
    if independent:
        profile.expiration_date = (agora_utc() - timedelta(days=1)).replace(tzinfo=UTC).isoformat()
        row.created_at = agora_utc() - timedelta(days=4)
        row.redemption_details = dict(
            row.redemption_details,
            after=profile.expiration_date,
            before=(row.created_at - timedelta(days=1)).isoformat(),
        )
    db.session.add(
        PixPayment(
            txid='pedido',
            media_user_id='2',
            username='Ana',
            value=39,
            status='PROCESSANDO',
            created_at=agora_utc().isoformat(),
        )
    )
    db.session.commit()
    server.get_user_by_id.return_value = {'id': '2'}
    server.unblock_user.side_effect = lambda uid: {'success': shop.remove_blocked_user(uid)}
    manager = PlexSubscriptionManager(shop, scheduler=Mock())
    manager.plex_manager = server
    manager.renew_subscription('2', 1, pagamento_pix='pedido')
    db.session.expire_all()
    force(row)
    assert row.status == 'manual_review' and row.redemption_details['reason_code'] == 'PAYMENT_AFTER_REDEMPTION'
    return profile, row


@pytest.mark.parametrize('independent', [False, True])
def test_renovacao_pix_com_base_registrada(shop, config_file, monkeypatch, independent):
    profile, row = renewal(shop, config_file, monkeypatch, independent)
    change = row.redemption_details['change']
    end, job = profile.expiration_date, profile.expiration_job_id
    if independent:
        assert change['result'] == 'independent'
        with pytest.raises(store.StoreError):
            act(row, 'resolve')
        act(row, 'refund')
        assert balance() == 100 * UNIT and row.status == 'refunded'
    else:
        assert change['result'] == 'included'
        with pytest.raises(store.StoreError):
            act(row, 'refund')
        with pytest.raises(store.StoreError):
            document(row, 'independent')
        act(row, 'resolve')
        assert row.status == 'completed' and row.delivered_at == store.utc_date(change['at'])
        assert row.redemption_details.get('included_at') and not row.redemption_details.get('reactivated')
        assert balance() == 50 * UNIT
    assert (profile.expiration_date, profile.expiration_job_id) == (end, job)
    assert PixPayment.query.one().status == 'CONCLUIDA' and PixPayment.query.one().value == 39


def test_edicao_manual_e_bloqueio_posterior(shop, config_file, monkeypatch):
    profile, server = expired(config_file, monkeypatch)
    redeem(add())
    row = R.query.one()
    end = (agora_utc() + timedelta(days=45)).isoformat()
    shop.set_user_profile('2', {'expiration_date': end, 'expiration_job_id': 'editado'})
    db.session.get(BlockedUser, '2').block_reason = 'manual'
    force(row)
    assert row.redemption_details['change']['source'] == 'edit'
    assert row.redemption_details['reason_code'] == 'ADMIN_BLOCKED'
    for action in ('resolve', 'refund'):
        with pytest.raises(store.StoreError):
            act(row, action)
    assert profile.expiration_date == end
    server.unblock_user.assert_not_called()


@pytest.mark.parametrize('finding', ['delivered', 'absent', 'inconclusive'])
def test_legado_apuracao_auditada(shop, config_file, monkeypatch, client, finding):
    row, profile, remote = conflict(config_file, monkeypatch)
    row.redemption_details = {'legacy': True, 'uncertain': True}
    db.session.commit()
    path = ADMIN + '/redemptions/1'
    data = {
        'action': 'record',
        'revision': row.revision,
        'confirm': True,
        'reason': REASON,
        'finding': finding,
        'reference': 'Chamado 123 e registros do servidor',
    }
    if finding == 'delivered':
        data.update(delivered_at=store.iso(agora_utc()))
        remote.limite_individual.return_value = 4
    assert client.post(path + '/actions', json=data).status_code == 403
    admin(client)
    detail = client.get(path).json['row']
    assert detail['evidence']['legacy'] and detail['evidence']['missing']
    assert client.post(path + '/actions', json=dict(data, reference='https://interna')).status_code == 400
    assert client.post(path + '/actions', json=dict(data, reference='')).status_code == 400
    assert client.post(path + '/actions', json=data).status_code == 200
    op, status = {
        'delivered': ('resolve', 'completed'),
        'absent': ('refund', 'refunded'),
        'inconclusive': ('exception', 'closed'),
    }[finding]
    params = {'action': op, 'revision': row.revision, 'confirm': True, 'reason': REASON}
    if op == 'exception':
        # O encerramento agora exige ciência específica e uma nova referência.
        assert client.post(path + '/actions', json=params).status_code == 400
        params.update(acknowledge=True, reference='Conferência do chamado 123',
                      context=client.get(path).json['row']['evidence']['context'])
    assert client.post(path + '/actions', json=dict(params, confirm=False)).status_code == 400
    for _ in range(2):
        assert client.post(path + '/actions', json=params).status_code == 200
    assert row.status == status and row.resolved_by == '1'
    assert AuditLog.query.filter_by(acao='loja.evidencia').count() == 1
    assert AuditLog.query.filter_by(acao='loja.intervencao').count() == 2
    assert profile.screen_limit == 3 and balance() == (100 if finding == 'absent' else 50) * UNIT
    assert RewardItem.query.one().stock_used == int(finding != 'absent')
    if finding == 'inconclusive':
        assert not row.delivered_at and not row.reverted_at and not jobs.actions(row)
        assert client.get(ADMIN + '/redemptions').json['metrics']['spent'] == 0


def test_consulta_multipla_e_privacidade(shop, config_file, monkeypatch, client):
    expired(config_file, monkeypatch)
    redeem(add())
    row = R.query.one()
    assert client.get(API + '/pending').json['rows'] == [
        {'id': row.id, 'status': 'processing', 'type': 'extra_days'}
    ]
    act(row, 'review')
    assert client.get(API).json['outstanding'][0]['status'] == 'manual_review'
    redeem(add(COUPON), 'outro')
    coupon = Coupon.query.one()
    admin(client)
    assert client.get(ADMIN + '/attention').json['count'] == 1
    assert client.get(API + '/pending').json['rows'] == []
    path = ADMIN + '/redemptions/2'
    assert coupon.code not in client.get(path).text and client.get(path).json['row']['refundable']
    db.session.add(
        PixPayment(
            txid='reserva',
            media_user_id='2',
            username='Ana',
            value=10,
            status='ATIVA',
            coupon_code=coupon.code,
            created_at=agora_utc().isoformat(),
        )
    )
    db.session.commit()
    result = client.get(path).json['row']
    assert result['reserved'] and not result['refundable'] and 'refund' not in result['actions']


def test_apuracao_invalida_se_perfil_mudar_antes_do_envio(shop, config_file, monkeypatch, client):
    row, profile, remote = conflict(config_file, monkeypatch)
    admin(client)
    path = f'{ADMIN}/redemptions/{row.id}'
    view = client.get(path).json['row']
    profile.screen_limit = 4
    db.session.commit()
    response = client.post(
        path + '/actions',
        json={
            'action': 'record',
            'revision': view['revision'],
            'context': view['evidence']['context'],
            'confirm': True,
            'reason': REASON,
            'finding': 'absent',
            'reference': 'Histórico de limites verificado',
        },
    )
    assert response.status_code == 409 and 'mudou' in response.json['message']
    assert 'records' not in row.redemption_details and remote.definir_limite.call_count == 1


@pytest.mark.parametrize('elapsed', [6, 30])
def test_plano_novo_com_limite_antigo_e_uso_comprovado(shop, config_file, monkeypatch, elapsed):
    row, profile, remote = conflict(config_file, monkeypatch, 4)
    start = agora_utc() - timedelta(hours=elapsed)
    row.created_at = start - timedelta(minutes=1)
    row.redemption_details = dict(row.redemption_details, requested_at=store.iso(start))
    db.session.commit()
    remote.limite_individual.return_value = 3
    act(row, 'verify')
    assert row.status == 'manual_review'
    document(row, 'delivered', start)
    act(row, 'resolve')
    assert row.status == ('completed' if elapsed < 24 else 'expired')
    assert row.delivered_at == start and row.expires_at == start + timedelta(hours=24)
    remote.definir_limite.side_effect = None
    remote.definir_limite.return_value = True
    jobs.process()
    remote.definir_limite.assert_called_with('2', 5 if elapsed < 24 else 4)
    assert profile.screen_limit == 4 and balance() == 50 * UNIT and not row.next_attempt


@pytest.mark.parametrize('legacy', [True, False])
def test_dias_com_evidencia_anterior_ao_pagamento(shop, config_file, monkeypatch, legacy):
    profile, row = renewal(shop, config_file, monkeypatch, True)
    # Uma data de ativação dez minutos depois deixava parte do período sem prova.
    # Para confirmar o uso integral, documente também o fim, desde o início real.
    start = row.created_at
    paid = profile.expiration_date
    if legacy:
        row.redemption_details = {'uncertain': True, 'legacy': True, 'after': row.redemption_details['after'],
                                  'before': row.redemption_details['before']}
        db.session.commit()
    with pytest.raises(store.StoreError):
        document(row, 'delivered', agora_utc())
    with pytest.raises(store.StoreError):
        document(row, 'delivered', start + timedelta(minutes=10))
    act(row, 'record', finding='delivered', delivered_at=store.iso(start),
        access_until=row.redemption_details['after'], reference='Histórico de acesso original conferido')
    with pytest.raises(store.StoreError):
        act(row, 'refund')
    act(row, 'resolve')
    assert row.status == 'completed' and row.delivered_at == start
    assert store.utc_date(row.redemption_details['confirmed_at']) > start
    assert profile.expiration_date == paid and balance() == 50 * UNIT
    assert PixPayment.query.one().status == 'CONCLUIDA'


def test_ausencia_apurada_apos_renovacao_independente_incerta(shop, config_file, monkeypatch):
    profile, row = renewal(shop, config_file, monkeypatch, True)
    paid = profile.expiration_date
    row.redemption_details = dict(row.redemption_details, uncertain=True)
    db.session.commit()
    with pytest.raises(store.StoreError):
        act(row, 'refund')
    document(row, 'independent')
    act(row, 'refund')
    assert row.status == 'refunded' and not row.delivered_at
    assert profile.expiration_date == paid and PixPayment.query.one().status == 'CONCLUIDA'
    assert balance() == 100 * UNIT


def test_banco_legado_sem_snapshot_preserva_apuracao(shop, config_file, monkeypatch, client):
    row, _, remote = conflict(config_file, monkeypatch)
    row.snapshot = {}
    row.redemption_details = {'legacy': True, 'uncertain': True}
    db.session.commit()
    act(row, 'verify')
    assert row.redemption_details['remote'] == 3 and row.status == 'manual_review'
    admin(client)
    view = client.get(f'{ADMIN}/redemptions/{row.id}').json['row']
    assert view['evidence']['reason_code'] == 'LEGACY_INCOMPLETE' and view['payload'] == {}
    document(row)
    with pytest.raises(store.StoreError):
        act(row, 'apply')
    act(row, 'refund')
    assert balance() == 100 * UNIT and remote.definir_limite.call_count == 1


def test_retorno_ao_plano_original_nao_apaga_conflito(shop, config_file, monkeypatch):
    row, profile, remote = conflict(config_file, monkeypatch)
    act(row, 'verify')
    profile.screen_limit = 2
    db.session.commit()
    act(row, 'resolve')
    assert row.status == 'manual_review' and not row.delivered_at
    assert remote.definir_limite.call_count == 1
    assert row.redemption_details['reason_code'] == 'PLAN_CHANGED'


def test_consulta_simultanea_de_tela_e_dias(shop, config_file, monkeypatch, client):
    row, _, remote = conflict(config_file, monkeypatch)
    before = client.get(API).json
    assert before['spent'] == 50
    expired(config_file, monkeypatch)
    config_file(XP_STORE_ATTEMPTS=3)
    second = redeem(add(), 'dias')
    result = client.get(API + '/pending').json['rows']
    assert result == [
        {'id': row.id, 'status': 'manual_review', 'type': 'extra_screen_temp'},
        {'id': second['id'], 'status': 'processing', 'type': 'extra_days'},
    ]
    assert client.get(API).json['outstanding'] == result
    assert R.query.count() == 2 and remote.definir_limite.call_count == 1
    assert client.get(API).json['spent'] == 100


def test_estorno_sai_do_debito_liquido(shop, client):
    redeem(add(COUPON))
    row = R.query.one()
    assert client.get(API).json['spent'] == 50
    act(row, 'refund')
    assert client.get(API).json['spent'] == 0 and not Coupon.query.one().is_active
    assert [e['source'] for e in client.get(API + '/entries').json['rows']] == [
        'reward_refund',
        'reward_redeem',
        'admin_opening',
    ]
