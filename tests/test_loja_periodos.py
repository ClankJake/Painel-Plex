"""Atribuição do período de uma recompensa e apuração dos registros incompletos."""
import sqlite3
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from flask import g

from app.extensions import db
from app.models import (
    AuditLog,
    BlockedUser,
    PixPayment,
    RewardItem,
    StoreEntry,
    agora_utc,
)
from app.models import RewardRedemption as R
from app.services.media_server.plex.subscription_manager import PlexSubscriptionManager
from app.services.xp import UNIT, store
from app.services.xp import store_evidence as evidence
from app.services.xp import store_jobs as jobs
from tests import test_xp_store
from tests.test_arranque_migracoes import executar
from tests.test_loja_conflitos import act, conflict, document
from tests.test_loja_recuperacao import REASON, admin, expired
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_store import ADMIN, API, add, balance, race, redeem

pytestmark = pytest.mark.integration
setup = test_xp_store.setup
shop = test_xp_store.shop
ORIGIN = datetime(2026, 12, 27, 13)
NOTE = 'Apuração do histórico de acesso no chamado 158'
REF = 'Relatório de atendimento 158'


def paid(config_file, monkeypatch, elapsed=71, added=1, access=None):
    profile, server = expired(config_file, monkeypatch)
    redeem(add())
    row = R.query.one()
    end = ORIGIN + timedelta(days=3)
    when = ORIGIN + timedelta(hours=elapsed)
    control = when + timedelta(days=31)
    result = control + timedelta(hours=added)
    row.created_at = ORIGIN
    row.redemption_details = dict(row.redemption_details, before=store.iso(ORIGIN - timedelta(days=1)),
                                  after=store.iso(end))
    if access is not None:
        start = when - timedelta(hours=access)
        row.redemption_details = dict(row.redemption_details, reactivated=store.iso(start),
                                      unblocked_at=store.iso(start))
    profile.expiration_date = store.iso(end)
    db.session.add(PixPayment(txid='teste', media_user_id='2', username='Ana', value=30,
                              status='CONCLUIDA', created_at=store.iso(when)))
    fields = {'expiration_date': store.iso(result), 'expiration_job_id': 'renovacao'}
    with monkeypatch.context() as clock:
        clock.setattr(store, 'agora_utc', lambda: when)
        store.subscription_change(db.session, profile, fields, source='pix', payment='teste',
                                  basis=(store.iso(end if added else when), store.iso(control)))
    profile.expiration_date = fields['expiration_date']
    profile.expiration_job_id = fields['expiration_job_id']
    db.session.delete(db.session.get(BlockedUser, '2'))
    db.session.commit()
    server.get_user_by_id.return_value = {'id': '2'}
    return row, profile


def test_uma_hora_nao_entrega_tres_dias(shop, config_file, monkeypatch):
    row, _ = paid(config_file, monkeypatch)
    assert row.redemption_details['change']['result'] == 'partial'


def test_legado_com_uso_e_sem_prazo_tem_saida(shop, config_file, monkeypatch):
    row, _, _ = conflict(config_file, monkeypatch)
    row.snapshot = {}
    row.redemption_details = {'legacy': True, 'uncertain': True}
    db.session.commit()
    with pytest.raises(store.StoreError):
        document(row, 'delivered', agora_utc())


def test_encerramento_exige_confirmacao_especifica(shop, config_file, monkeypatch):
    row, _, _ = conflict(config_file, monkeypatch)
    row.redemption_details = {'legacy': True, 'uncertain': True}
    db.session.commit()
    document(row, 'inconclusive')
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id, '1', 'exception', row.revision, True, REASON)


@pytest.mark.parametrize('elapsed,access,gain,expected,missing', [
    (71, None, 1, 'partial', 71),
    (24, 24, 48, 'included', 0),
    (0, None, 72, 'included', 0),
    (24, 24, 12, 'partial', 36),
    (73, None, 0, 'independent', 72),
    (73, 24, 0, 'partial', 49),
])
def test_vigencia_e_pagamento(shop, config_file, monkeypatch, elapsed, access, gain, expected, missing):
    row, profile = paid(config_file, monkeypatch, elapsed, gain, access)
    end = profile.expiration_date
    monkeypatch.setattr(jobs, 'agora_utc', lambda: ORIGIN + timedelta(days=5))
    row.next_attempt = ORIGIN
    db.session.commit()
    jobs.process()
    assert row.status == 'manual_review'
    data = evidence.report(db.session, row)
    assert data['renewal'] == expected
    assert data['period']['missing'] == missing * 3600
    assert data['period']['added'] == gain * 3600
    assert data['period']['total'] == 72 * 3600
    if expected == 'included':
        act(row, 'resolve')
        assert row.status == 'completed' and row.delivered_at == ORIGIN
        assert store.utc_date(row.redemption_details['confirmed_at']) > row.delivered_at
    elif expected == 'independent':
        act(row, 'refund')
        assert row.status == 'refunded' and balance() == 100 * UNIT
    else:
        for action in ('resolve', 'refund', 'apply', 'retry'):
            with pytest.raises(store.StoreError):
                act(row, action)
        with pytest.raises(store.StoreError):
            document(row, 'independent')
        assert row.status == 'manual_review' and row.review_reason == evidence.MESSAGES['PARTIAL_PERIOD']
        assert store.catalog('2')['reserved'] == 50 and RewardItem.query.one().stock_used == 1
    assert profile.expiration_date == end and profile.expiration_job_id == 'renovacao'
    assert PixPayment.query.one().status == 'CONCLUIDA' and PixPayment.query.one().value == 30
    assert StoreEntry.query.filter_by(source='reward_redeem').count() == 1
    assert balance() == (100 if expected == 'independent' else 50) * UNIT


def test_intervalos_sem_sobreposicao_e_bloqueio(shop, config_file, monkeypatch):
    row, _ = paid(config_file, monkeypatch, 24, 48, 24)
    intervals = [(ORIGIN, ORIGIN + timedelta(hours=24)),
                 (ORIGIN + timedelta(hours=12), ORIGIN + timedelta(hours=60))]
    assert evidence._covered(intervals * 2) == timedelta(hours=60)
    db.session.add(AuditLog(acao='utilizador.bloquear', alvo_tipo='utilizador', alvo_id='2',
                           timestamp=ORIGIN + timedelta(hours=12), ator='admin'))
    db.session.commit()
    facts = evidence.report(db.session, row)['period']
    assert facts['access'] == 12 * 3600 and facts['missing'] == 12 * 3600
    assert facts['result'] == 'partial'


@pytest.mark.parametrize('days_delta,expected', [(1, 'included'), (2, 'partial')])
def test_precisao_temporal_sem_arredondar_a_favor(shop, config_file, monkeypatch, days_delta, expected):
    row, _ = paid(config_file, monkeypatch, 0, 72)
    change = row.redemption_details['change']
    change = dict(change, end=store.iso(store.utc_date(change['end']) - timedelta(seconds=days_delta)))
    assert evidence.period(row, change)['result'] == expected
    change['end'] = store.iso(store.utc_date(change['control']) + timedelta(hours=72, microseconds=-10))
    assert evidence.period(row, change)['result'] == 'included'


@pytest.mark.parametrize('base,billing,hour,expected', [
    ('2024-01-31T14:30:00', 31, '', '2024-02-29T14:30:00'),
    ('2025-01-31T14:30:00', 31, '', '2025-02-28T14:30:00'),
    ('2026-03-31T14:30:00', 31, '18:45', '2026-04-30T18:45:00'),
    ('2026-04-30T14:30:00', 31, '05:01', '2026-05-31T05:01:00'),
])
def test_projecao_mes_com_ancora_e_horario_universal(shop, config_file, base, billing, hour, expected):
    config_file(UNIVERSAL_EXPIRATION_ENABLED=bool(hour), UNIVERSAL_EXPIRATION_TIME=hour or '23:59')
    manager = PlexSubscriptionManager(shop, scheduler=Mock())
    now = datetime.fromisoformat(base)
    profile = {'expiration_job_id': 'xp_end_1', 'billing_day': billing}
    basis = manager._xp_basis(profile, now, now + timedelta(days=3), 1, '', None, False)
    assert basis[1] == expected and basis[2] == base
    assert manager._xp_basis(profile, now, now, 1, '', '2026-01-01', False) is None


@pytest.mark.parametrize('month,day,hours', [(3, 7, 71), (10, 31, 73)])
def test_dias_de_calendario_em_fuso_com_horario_de_verao(month, day, hours):
    start = datetime(2026, month, day, 17)
    row = R(days=3, created_at=start, redemption_details={
        'before': store.iso(start - timedelta(days=1)), 'period_zone': 'America/New_York',
        'after': store.iso(start + timedelta(hours=hours)),
    })
    assert evidence.period(row, {})['total'] == hours * 3600


@pytest.mark.parametrize('complete', [False, True])
@pytest.mark.parametrize('incomplete', [False, True])
def test_reclassificacao_antiga_sem_efeito_financeiro(shop, config_file, monkeypatch, complete, incomplete):
    row, profile = paid(config_file, monkeypatch)
    change = dict(row.redemption_details['change'], result='included')
    del change['period']
    if incomplete:
        del change['control']
    row.redemption_details = dict(row.redemption_details, change=change)
    row.status = 'completed' if complete else 'manual_review'
    row.next_attempt = None
    db.session.commit()
    original_end = profile.expiration_date
    old_version = row.revision
    for _ in range(2):
        jobs.process()
    data = evidence.report(db.session, row)
    assert data['renewal'] == ('unknown' if incomplete else 'partial')
    if complete:
        assert row.status == 'completed' and row.revision == old_version and data['suspect']
        assert row.redemption_details['change'] == change
    else:
        assert row.status == 'manual_review'
        assert data['prior'][0]['result'] == 'included'
        assert AuditLog.query.filter_by(acao='loja.reclassificacao').count() == 1
        with pytest.raises(store.StoreError):
            act(row, 'resolve')
    assert profile.expiration_date == original_end and balance() == 50 * UNIT
    assert StoreEntry.query.filter_by(source='reward_refund').count() == 0


def test_vinculo_alterado_por_edicao_ou_outro_credito(shop, config_file, monkeypatch):
    row, profile = paid(config_file, monkeypatch, 0, 72)
    assert evidence.renewal(row, evidence.basis(db.session, row)) == 'included'
    profile.expiration_date = store.iso(ORIGIN + timedelta(days=40))
    db.session.commit()
    assert evidence.renewal(row, evidence.basis(db.session, row)) == 'unknown'
    for source in ('edit', 'referral'):
        change = dict(row.redemption_details['change'], source=source)
        assert evidence.period(row, change)['result'] == 'unknown'


def legacy_screen(config_file, monkeypatch, snapshot=None, previous=False):
    row, profile, remote = conflict(config_file, monkeypatch)
    row.snapshot = snapshot if snapshot is not None else {}
    row.redemption_details = {'legacy': True, 'uncertain': True}
    db.session.commit()
    if previous:
        records = [{'finding': 'delivered', 'date': store.iso(agora_utc()), 'actor': '7',
                    'evidence': 'Histórico de uso anterior', 'at': store.iso(agora_utc())}]
        row.redemption_details = dict(row.redemption_details, records=records)
        db.session.commit()
    return row, profile, remote


def close_args(row, action='exception'):
    return {'action': action, 'revision': row.revision, 'confirm': True, 'acknowledge': True,
            'reason': NOTE, 'reference': REF, 'context': evidence.report(db.session, row)['context']}


@pytest.mark.parametrize('snapshot', [{}, {'payload': {}}, {'payload': None}, {'name': 'Antiga'}])
def test_uso_documentado_reconstroi_sem_modificar_snapshot(shop, config_file, monkeypatch, snapshot):
    row, profile, remote = legacy_screen(config_file, monkeypatch, snapshot, previous=True)
    original = row.redemption_details['records'][0]
    start = store.utc_date(original['date'])
    store.manage_item(row.reward_item_id, None)
    assert RewardItem.query.one().archived_at
    assert 'close_usage' in jobs.actions(row) and 'resolve' not in jobs.actions(row)
    for hours in (None, 0, -1, 8761, True):
        with pytest.raises(store.StoreError):
            act(row, 'record', finding='delivered', delivered_at=original['date'], reference=REF,
                historical_hours=hours)
    act(row, 'record', finding='delivered', delivered_at=original['date'], reference=REF, historical_hours=12)
    assert row.redemption_details['reconstructed']['hours'] == 12
    assert row.redemption_details['records'][0] == original
    assert row.snapshot == snapshot and 'close_usage' not in jobs.actions(row)
    remote.limite_individual.return_value = 4
    act(row, 'resolve')
    assert row.status == 'completed' and row.delivered_at == start
    assert row.expires_at == start + timedelta(hours=12)
    assert profile.screen_limit == 3 and balance() == 50 * UNIT
    assert remote.definir_limite.call_count == 1 and StoreEntry.query.count() == 3


@pytest.mark.parametrize('previous', [True, False])
def test_uso_sem_duracao_preserva_provas(shop, config_file, monkeypatch, previous):
    row, profile, remote = legacy_screen(config_file, monkeypatch, previous=previous)
    if not previous:
        act(row, 'record', finding='used_unknown', reference=REF)
    records = row.redemption_details['records']
    for finding in ('absent', 'inconclusive'):
        with pytest.raises(store.StoreError):
            document(row, finding)
    assert 'refund' not in jobs.actions(row)
    args = close_args(row, 'close_usage')
    for _ in range(2):
        jobs.intervene(row.id, '1', **args)
    jobs.process()
    assert row.status == 'closed' and not row.delivered_at and not row.expires_at
    assert row.redemption_details['records'] == records and row.snapshot == {}
    assert row.redemption_details['closure']['kind'] == 'usage_without_term'
    assert AuditLog.query.filter_by(acao='loja.closed').count() == 1
    assert profile.screen_limit == 3 and remote.definir_limite.call_count == 1
    assert not StoreEntry.query.filter_by(source='reward_refund').count()
    assert RewardItem.query.one().stock_used == 1 and balance() == 50 * UNIT


def test_datas_coerentes_obrigatorias(shop, config_file, monkeypatch):
    row, _, _ = legacy_screen(config_file, monkeypatch, {'payload': {'hours': 12}})
    for value in ('', 'invalida', store.iso(agora_utc() + timedelta(days=1))):
        with pytest.raises(store.StoreError):
            act(row, 'record', finding='delivered', delivered_at=value, reference=REF)
    row.expires_at = agora_utc() + timedelta(hours=6)
    db.session.commit()
    with pytest.raises(store.StoreError):
        document(row, 'delivered', agora_utc())
    assert 'records' not in row.redemption_details


def test_legacy_conta_removida_nao_recria_saldo(shop, config_file, monkeypatch):
    row, profile, remote = legacy_screen(config_file, monkeypatch)
    db.session.delete(profile)
    db.session.commit()
    db.session.expire_all()
    assert not row.user_id
    document(row, 'inconclusive')
    jobs.intervene(row.id, '1', **close_args(row))
    assert row.status == 'closed' and not row.delivered_at
    assert StoreEntry.query.filter_by(source='reward_refund').count() == 0
    assert remote.definir_limite.call_count == 1


def test_encerramento_autorizacao_privacidade_e_metricas(shop, config_file, monkeypatch, client):
    row, profile, _ = legacy_screen(config_file, monkeypatch)
    document(row, 'inconclusive')
    path = ADMIN + '/redemptions/1/actions'
    data = close_args(row)
    assert client.post(path, json=data).status_code == 403
    admin(client)
    for field, invalid in [('reason', ''), ('reason', 'curto'), ('reference', ''), ('reference', 'http://privado'),
                           ('acknowledge', False), ('context', None), ('confirm', False), ('revision', 1)]:
        assert client.post(path, json={**data, field: invalid}).status_code in (400, 409, 422)
    assert row.status == 'manual_review' and balance() == 50 * UNIT
    profile.screen_limit = 4
    db.session.commit()
    assert client.post(path, json=data).status_code == 409
    document(row, 'inconclusive')
    data = close_args(row)
    for _ in range(2):
        assert client.post(path, json=data).status_code == 200
    metrics = client.get(ADMIN + '/redemptions').json['metrics']
    assert metrics['closed'] == 1 and metrics['net'] == metrics['debited'] == 50
    assert metrics['spent'] == metrics['refunded'] == metrics['reserved'] == metrics['delivered'] == 0
    assert row.resolved_by == '1' and row.redemption_details['closure']['reference'] == REF
    assert AuditLog.query.filter_by(acao='loja.closed').count() == 1
    assert profile.xp == 123 and profile.lifetime_xp == 500 and profile.screen_limit == 4
    g.pop('_login_user', None)
    _autenticar(client, 2, 'user')
    history = client.get(API + '/redemptions')
    assert history.json['rows'][0]['status'] == 'closed' and NOTE not in history.text and REF not in history.text
    assert 'evidence' not in history.text and 'closure' not in history.text
    totals = client.get(API + '/entries').json['totals']
    assert totals['net'] == totals['debited'] == 50 and totals['refunded'] == totals['reserved'] == 0
    assert store.catalog('2')['total'] == 1


def test_encerramento_com_concorrencia_sqlite(app, shop, config_file, monkeypatch):
    row, _, remote = legacy_screen(config_file, monkeypatch)
    document(row, 'inconclusive')
    args, rid = close_args(row), row.id
    race(app, lambda: jobs.intervene(rid, '1', **args), lambda: jobs.intervene(rid, '3', **args), jobs.process)
    assert row.status == 'closed' and row.resolved_by in ('1', '3')
    assert AuditLog.query.filter_by(acao='loja.closed').count() == 1
    assert remote.definir_limite.call_count == 1
    assert RewardItem.query.one().stock_used == 1 and balance() == 50 * UNIT


@pytest.mark.parametrize('case', ['debit', 'stock', 'absence', 'normal'])
def test_recusa_encerramento_inadequado(shop, config_file, monkeypatch, case):
    row, _, _ = legacy_screen(config_file, monkeypatch)
    if case == 'absence':
        document(row, 'absent')
        with pytest.raises(store.StoreError):
            document(row, 'inconclusive')
    elif case == 'normal':
        row.redemption_details = {'uncertain': True, 'reason_code': 'REMOTE_UNAVAILABLE'}
        db.session.commit()
        with pytest.raises(store.StoreError):
            document(row, 'inconclusive')
    else:
        document(row, 'inconclusive')
        if case == 'debit':
            StoreEntry.query.filter_by(source='reward_redeem').one().hundredths = -1
        else:
            RewardItem.query.one().stock_used = 0
        db.session.commit()
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id, '1', **close_args(row))
    assert row.status == 'manual_review'


def test_encerramento_parcial_fundamentado(shop, config_file, monkeypatch):
    row, profile = paid(config_file, monkeypatch)
    paid_end = profile.expiration_date
    row.next_attempt = ORIGIN
    db.session.commit()
    monkeypatch.setattr(jobs, 'agora_utc', lambda: ORIGIN + timedelta(days=5))
    jobs.process()
    document(row, 'inconclusive')
    assert row.status == 'manual_review' and store.catalog('2')['reserved'] == 50
    jobs.intervene(row.id, '1', **close_args(row))
    assert row.status == 'closed' and profile.expiration_date == paid_end and not row.delivered_at
    assert row.redemption_details['change']['result'] == 'partial'
    assert balance() == 50 * UNIT and RewardItem.query.one().stock_used == 1


def test_prazo_legado_expirado_sem_servidor_anterior(shop, config_file, monkeypatch):
    row, profile, remote = legacy_screen(config_file, monkeypatch)
    start = agora_utc() - timedelta(days=2)
    row.created_at = start - timedelta(minutes=1)
    row.redemption_details = dict(row.redemption_details, server='anterior')
    db.session.commit()
    act(row, 'record', finding='delivered', delivered_at=store.iso(start), reference=REF, historical_hours=24)
    remote.esta_disponivel.side_effect = TimeoutError()
    remote.esta_disponivel.reset_mock()
    act(row, 'resolve')
    assert row.status == 'expired' and row.expires_at == start + timedelta(hours=24)
    assert row.delivered_at == start and row.next_attempt is None
    assert balance() == 50 * UNIT and profile.screen_limit == 3
    assert remote.definir_limite.call_count == 1
    remote.esta_disponivel.assert_not_called()


@pytest.mark.parametrize('date', [None, 'data incorreta'])
def test_uso_legado_sem_ativacao_confiavel(shop, config_file, monkeypatch, date):
    row, _, _ = legacy_screen(config_file, monkeypatch, {'payload': {'hours': 12}}, previous=True)
    record = dict(row.redemption_details['records'][0], date=date)
    row.redemption_details = dict(row.redemption_details, records=[record])
    db.session.commit()
    assert 'resolve' not in jobs.actions(row)
    jobs.intervene(row.id, '1', **close_args(row, 'close_usage'))
    assert row.status == 'closed' and row.redemption_details['records'] == [record]
    assert not row.expires_at and not row.delivered_at and balance() == 50 * UNIT


def test_apuracao_completa_apenas_o_periodo_faltante(shop, config_file, monkeypatch):
    row, profile = paid(config_file, monkeypatch, 24, 48)
    paid_end = profile.expiration_date
    monkeypatch.setattr(jobs, 'agora_utc', lambda: ORIGIN + timedelta(days=5))
    row.next_attempt = ORIGIN
    db.session.commit()
    jobs.process()
    assert row.redemption_details['change']['result'] == 'partial'
    act(row, 'record', finding='delivered', delivered_at=store.iso(ORIGIN),
        access_until=store.iso(ORIGIN + timedelta(hours=24)), reference=REF)
    assert row.redemption_details['change']['result'] == 'included'
    act(row, 'resolve')
    assert row.status == 'completed' and row.delivered_at == ORIGIN
    assert profile.expiration_date == paid_end and balance() == 50 * UNIT
    assert row.redemption_details['change']['classifications'][0]['result'] == 'partial'


def test_upgrade_preserva_encerramento_e_auditoria(tmp_path):
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'c50ae81f94d2')
    path = tmp_path / 'app_data.db'
    with sqlite3.connect(path) as conn:
        conn.executescript("""
          INSERT INTO reward_items (id,name,description,icon,reward_type,payload,cost_xp,stock_used,
            limit_period,cooldown_days,sort_order,is_active,version,created_at,updated_at)
            VALUES (1,'Teste','','+','extra_screen_temp','{}',5,1,'month',0,0,0,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP);
          INSERT INTO reward_redemptions (reward_item_id,idempotency_key,snapshot,reward_type,cost_xp,status,
            days,redemption_details,attempts,created_at,resolved_by,revision)
            VALUES (1,'a','{}','extra_screen_temp',5,'closed',0,'{"exception":true,"actions":["antiga"]}',
            2,CURRENT_TIMESTAMP,'7',5);
          INSERT INTO xp_store_entries (event_id,source,units,hundredths,created_at)
            VALUES ('redeem:1','reward_redeem',-300000000,0,CURRENT_TIMESTAMP);
          INSERT INTO audit_logs (timestamp,ator_id,acao,alvo_tipo,alvo_id)
            VALUES (CURRENT_TIMESTAMP,'7','loja.intervencao','resgate','1');
        """)
        # A revisão seguinte altera apenas a estrutura PIX e a versão do Alembic.
        def fora_do_pix(db):
            return [sql for sql in db.iterdump()
                    if 'pix_payments' not in sql and 'alembic_version' not in sql]

        legado = fora_do_pix(conn)
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    with sqlite3.connect(path) as conn:
        assert fora_do_pix(conn) == legado
        assert conn.execute('SELECT version_num FROM alembic_version').fetchone() == ('d3b2174fa900',)
        before = list(conn.iterdump())
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    with sqlite3.connect(path) as conn:
        assert list(conn.iterdump()) == before
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_uso_legado_exige_ciencia_do_plano_atual(shop, config_file, monkeypatch):
    row, profile, remote = legacy_screen(config_file, monkeypatch, previous=True)
    record = dict(row.redemption_details['records'][0], basis=evidence.report(db.session, row)['context'])
    row.redemption_details = dict(row.redemption_details, records=[record])
    db.session.commit()
    stale = close_args(row, 'close_usage')
    profile.screen_limit = 5
    db.session.commit()
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id, '1', **stale)
    current = close_args(row, 'close_usage')
    jobs.intervene(row.id, '1', **current)
    assert row.status == 'closed' and row.redemption_details['records'] == [record]
    assert row.redemption_details['closure']['context'] == current['context'] != record['basis']
    assert profile.screen_limit == 5 and remote.definir_limite.call_count == 1
