"""Integração da loja, inclusive em workers com conexões SQLite independentes."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, get_ident
from unittest.mock import Mock

import pytest
from flask import g
from sqlalchemy import event, select
from sqlalchemy.exc import DisconnectionError

from app import extensions, scheduler
from app.extensions import db
from app.models import (AuditLog, BlockedUser, Coupon, CouponUsage, Notification, PixPayment, RewardItem,
                        RewardRedemption as R, StoreEntry, UserProfile, XPDelivery, agora_utc)
from app.services.media_server.plex.subscription_manager import PlexSubscriptionManager
from app.services.pricing_manager import PricingManager
from app.services.xp import UNIT, ledger, maintenance, notices, screens, seasons, store, store_jobs
from tests.test_arranque_migracoes import executar
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_closing import MANUAL
from tests.test_xp_ledger import NOW, play, setup, sync

pytestmark = pytest.mark.integration
API = '/api/xp/store'
ADMIN = '/api/admin/xp/store'
DAYS = dict(reward_type='extra_days', payload={'days': 3}, name='Mais três dias', cost_xp=50)
SCREEN = dict(reward_type='extra_screen_temp', payload={'hours': 24}, name='Tela', cost_xp=50)
COUPON = dict(reward_type='discount_coupon', payload={'percent': 25, 'validity_days': 30},
              name='Cupom', cost_xp=50)


def add(data=DAYS, **changes):
    from app.blueprints.api.schemas import RewardItemSchema
    return store.manage_item(None, RewardItemSchema(**(data | changes)).model_dump())['id']


def redeem(item, key='intent', uid='2', version=1):
    return store.redeem_reward(uid, item, key, version)


def post(client, item, key='intent', **changes):
    return client.post(f'{API}/{item}/redeem', json=dict(version=1) | changes,
                       headers={'Idempotency-Key': key})


def balance(uid='2'):
    return ledger.store_balance(db.session, uid)


@pytest.fixture
def shop(client, setup, config_file, monkeypatch):
    config_file(XP_STORE_ENABLED=True, XP_ENABLED=True)
    monkeypatch.setattr(extensions, 'scheduler', Mock())
    monkeypatch.setattr(extensions, 'media_server', None)
    end = (datetime.now(timezone.utc) + timedelta(days=60)).replace(day=10).isoformat()
    for uid in ('2', '3'):
        setup.set_user_profile(uid, dict(username='ana'+uid, screen_limit=2, expiration_date=end,
                                         xp=123, lifetime_xp=500, allow_downloads=True))
        store.initial_credit(uid, 100, 'Boas-vindas')
    _autenticar(client, 2, 'user')
    return setup


def test_dias_recibo_timeout_estoque_e_auditoria(shop, client):
    item = add()
    p = db.session.get(UserProfile, '2')
    end = p.expiration_date
    first = post(client, item)
    assert first.status_code == 200 and first.json['status'] == 'completed'
    # Perdeu a resposta e repetiu após edição, inclusive com outra sessão HTTP.
    store.manage_item(item, dict(DAYS, cost_xp=100, max_stock=None))
    assert post(client, item).json == first.json
    assert post(client, item, version=2).status_code == 409
    assert post(client, add(SCREEN)).status_code == 409
    assert post(client, item, 'other').status_code == 409
    assert client.post(f'{API}/{item}/redeem', json=dict(version=2)).status_code == 400
    assert post(client, item, cost_xp=0).status_code == 400
    db.session.refresh(p)
    assert datetime.fromisoformat(p.expiration_date) == datetime.fromisoformat(end) + timedelta(days=3)
    assert (p.xp, p.lifetime_xp, p.screen_limit, p.allow_downloads) == (123, 500, 2, True)
    assert extensions.scheduler.add_job.call_args.kwargs['id'] == p.expiration_job_id
    assert balance() == 50*UNIT and not PixPayment.query.count()
    assert R.query.one().snapshot['cost_xp'] == 50 and db.session.get(RewardItem, item).stock_used == 1
    assert AuditLog.query.filter_by(acao='loja.completed').one().detalhes.count(end) == 1
    assert XPDelivery.query.filter_by(kind='STORE_REDEEM').count() == 1


@pytest.mark.parametrize('rules,reason', [
    ({'is_active': False}, 'inativo'), ({'cost_xp': 101}, 'insuficiente'),
    ({'max_stock': 0}, 'esgotado'), ({'max_per_user': 1}, 'Limite'),
    ({'max_per_user': 1, 'limit_period': 'month'}, 'Limite'),
    ({'cooldown_days': 1}, 'intervalo')])
def test_recusas(shop, rules, reason):
    item = add(**rules)
    if 'max_per_user' in rules or 'cooldown_days' in rules:
        redeem(item)
    before = balance()
    with pytest.raises(store.StoreError, match=reason):
        redeem(item, 'second')
    assert balance() == before


@pytest.mark.parametrize('change,reason', [
    (dict(XP_STORE_ENABLED=False), 'desativada'), (dict(XP_STORE_DAYS_USER=2), 'mensal'),
    (dict(XP_STORE_DAYS_GLOBAL=2), 'mensal'), (dict(XP_STORE_ACTIVE=False), 'ativas')])
def test_regras_globais(shop, config_file, change, reason):
    config_file(**change)
    with pytest.raises(store.StoreError, match=reason):
        redeem(add())
    assert not R.query.count()


def test_bloqueio_teste_vencido_e_sem_vencimento(shop, config_file):
    item = add()
    coupon = add(COUPON)
    p = db.session.get(UserProfile, '2')
    p.expiration_date = None
    db.session.commit()
    with pytest.raises(store.StoreError, match='vencimento'):
        redeem(item)
    p.trial_end_date = (agora_utc()+timedelta(days=2)).isoformat()
    db.session.commit()
    with pytest.raises(store.StoreError, match='teste'):
        redeem(coupon)
    config_file(XP_STORE_TRIAL=True)
    redeem(coupon)
    p.expiration_date = '2020-01-01'
    db.session.commit()
    with pytest.raises(store.StoreError, match='vencida'):
        redeem(item, 'b')
    config_file(XP_STORE_EXPIRED=True)
    db.session.add(BlockedUser(media_user_id='2', username='ana2', block_reason='manual'))
    db.session.commit()
    with pytest.raises(store.StoreError, match='bloqueada'):
        redeem(item, 'b')
    db.session.delete(db.session.get(BlockedUser, '2'))
    db.session.commit()
    redeem(item, 'b')
    assert store.utc_date(p.expiration_date) > agora_utc()+timedelta(days=2)


def test_tela_ativa_sem_scheduler_com_plano_alterado(shop, monkeypatch, app, config_file):
    item = add(SCREEN)
    redeem(item)
    assert screens.effective_limit('2', 2) == 3
    assert screens.effective_limit('2', 0) == 0
    with pytest.raises(store.StoreError, match='ativa'):
        redeem(item, '2')
    config_file(XP_STORE_STACK=True)
    redeem(item, '2')
    shop.set_user_profile('2', dict(screen_limit=4))
    assert screens.effective_limit('2', shop.get_user_profile('2')['screen_limit']) == 6
    R.query.update({R.expires_at: agora_utc()-timedelta(seconds=1)})
    db.session.commit()
    assert screens.effective_limit('2', 4) == 4
    monkeypatch.setattr(scheduler, '_app', app)
    scheduler.xp_store()
    scheduler.xp_store()
    db.session.expire_all()
    assert all(r.reverted_at and r.status == 'expired' for r in R.query.all())
    assert shop.get_user_profile('2')['screen_limit'] == 4
    assert XPDelivery.query.filter_by(kind='STORE_EXPIRE').count() == 2


def test_reinicio_reconcilia_sem_repetir_debito(shop, monkeypatch):
    plugin = Mock()
    plugin.esta_disponivel.return_value = True
    plugin.definir_limite.side_effect = [TimeoutError(), True]
    monkeypatch.setattr(extensions, 'media_server', Mock(stream_limit=plugin))
    item = add(SCREEN)
    first = redeem(item)
    assert first['status'] == 'processing' and balance() == 50*UNIT
    db.session.remove()
    row = R.query.one()
    assert row.next_attempt and row.status == 'processing'
    assert not row.expires_at and screens.effective_limit('2', 2) == 2
    with pytest.raises(store.StoreError, match='ativação'):
        redeem(item, 'outro')
    row.next_attempt = agora_utc()
    db.session.commit()
    store_jobs.process()
    assert R.query.one().status == 'completed' and balance() == 50*UNIT
    assert screens.effective_limit('2', 2) == 3
    assert row.expires_at > agora_utc() + timedelta(hours=23)
    assert redeem(item) == first and plugin.definir_limite.call_count == 2
    assert XPDelivery.query.count() == 1


def test_falha_local_estorno_unico_e_aviso(shop, monkeypatch):
    def fail(s, row, state, preview):
        state.profile.expiration_date = '2030-01-01'
        s.flush()
        raise RuntimeError()
    monkeypatch.setattr(store, 'apply_benefit', fail)
    item = add()
    before = shop.get_user_profile('2')['expiration_date']
    assert redeem(item)['status'] == redeem(item)['status'] == 'refunded'
    with ledger.transaction() as s:
        assert not store.refund(s, s.scalar(select(R)), {})
    assert shop.get_user_profile('2')['expiration_date'] == before
    assert balance() == 100*UNIT and RewardItem.query.one().stock_used == 0
    assert StoreEntry.query.filter_by(source='reward_refund').count() == 1
    assert XPDelivery.query.one().kind == 'STORE_REFUND'
    assert AuditLog.query.filter_by(acao='loja.failed').count() == 1


def race(app, *calls):
    assert db.engine.dialect.name == 'sqlite' and db.engine.url.database != ':memory:'
    gate = Barrier(len(calls))
    connections = {}

    def separate(connection, record, proxy):
        # A trava de renovação pode serializar as chamadas antes do checkout.
        # Não deixe o pool emprestar ao segundo worker a conexão do primeiro.
        if connections.setdefault(connection, get_ident()) != get_ident():
            raise DisconnectionError()

    def worker(call):
        with app.app_context():
            gate.wait(timeout=10)
            try:
                return call()
            except (store.StoreError, ValueError):
                return None

    event.listen(db.engine, 'checkout', separate)
    try:
        with ThreadPoolExecutor(len(calls)) as pool:
            results = list(pool.map(worker, calls))
    finally:
        event.remove(db.engine, 'checkout', separate)
    assert len(set(connections.values())) == len(calls)
    db.session.expire_all()
    return [result for result in results if result is not None]


@pytest.mark.parametrize('case', ['balance', 'stock', 'key'])
def test_concorrencia_sqlite(shop, app, case):
    item = add(COUPON, cost_xp=100, max_stock=1 if case == 'stock' else None)
    results = race(app, lambda: redeem(item), lambda: redeem(
        item, 'intent' if case == 'key' else 'second', '3' if case == 'stock' else '2'))
    assert len(results) == (2 if case == 'key' else 1)
    assert R.query.count() == Coupon.query.count() == RewardItem.query.one().stock_used == 1
    assert balance()+balance('3') == 100*UNIT


def test_renovacao_e_resgate_simultaneos(app, shop):
    manager = PlexSubscriptionManager(shop, scheduler=extensions.scheduler)
    old = datetime.fromisoformat(shop.get_user_profile('2')['expiration_date'])
    item = add()
    results = race(app, lambda: redeem(item),
                   lambda: manager.renew_subscription('2', 1, base_mode='expiry_date'))
    assert len(results) == 2
    assert datetime.fromisoformat(shop.get_user_profile('2')['expiration_date']) == (
        old.replace(month=old.month % 12 + 1, year=old.year + int(old.month == 12)) + timedelta(days=3))


def test_cupom_exclusivo_pagamentos_concorrentes_e_privacidade(app, shop, client):
    redeem(add(COUPON))
    code = Coupon.query.one().code
    assert code == client.get(API+'/redemptions').json['rows'][0]['code']
    assert not any(code in str(row.detalhes) for row in AuditLog.query.all())
    assert not PricingManager(shop)._validate_coupon(code, '3')[0]
    assert PricingManager(shop)._validate_coupon(code, '2')[0]
    with pytest.raises(ValueError):
        shop.record_coupon_usage(code, '3')
    with pytest.raises(ValueError):
        shop.create_pix_payment('invalid', '3', 'B', 20, 'Pix', 2, 'invalid', code)
    results = race(app, *[lambda tx=tx: shop.create_pix_payment(tx, '2', 'A', 20, 'Pix', 2, tx, code)
                          for tx in ('a', 'b')])
    assert len(results) == 1
    tx = results[0]['txid']
    assert shop.confirmar_recebimento_pix(tx)
    assert shop.concluir_pagamento_pix(tx)
    assert not shop.concluir_pagamento_pix(tx)
    assert Coupon.query.one().use_count == CouponUsage.query.count() == 1
    assert not PricingManager(shop)._validate_coupon(code, '2')[0]
    g.pop('_login_user', None)
    _autenticar(client, 3, 'user')
    assert client.get(API+'/redemptions?user=2').json['rows'] == []


def test_permissoes_crud_credito_historico_e_metricas(client, shop):
    for path in (ADMIN, ADMIN+'/redemptions'):
        assert client.get(path).status_code == 403
    assert client.post(ADMIN, json=DAYS).status_code == 403
    g.pop('_login_user', None)
    _autenticar(client, 1, 'admin')
    for invalid in [dict(cost_xp=0), dict(cost_xp=-2), dict(payload=dict(days=0)),
                    dict(payload=dict(hours=4)), dict(payload=dict(days=True)),
                    COUPON | dict(payload=dict(percent=101, validity_days=1))]:
        assert client.post(ADMIN, json=DAYS | invalid).status_code == 400
    data = dict(user_id='2', amount=100, reason='Boas-vindas')
    assert client.post(ADMIN+'/credit', json=data).status_code == 200
    assert client.post(ADMIN+'/credit', json=data | dict(amount=20)).status_code == 409
    item = client.post(ADMIN, json=DAYS).json['item']['id']
    redeem(item)
    path = f'{ADMIN}/{item}'
    assert client.put(path, json=DAYS | dict(name='Editado')).status_code == 200
    assert client.delete(path, json={}).status_code == 200
    assert client.get(ADMIN).json['items'] == []
    result = client.get(ADMIN+'/redemptions?user=2&status=completed').json
    assert result['metrics']['days'] == 3 and result['metrics']['spent'] == 50
    assert result['rows'][0]['name'] == DAYS['name']
    assert client.get(ADMIN+'/redemptions?user=3').json['metrics']['total'] == 0


def test_sugestoes_privadas_e_filtro_de_resgates_por_nome(shop, client):
    path = ADMIN+'/users'
    assert client.get(path+'?q=ana').status_code == 403
    g.pop('_login_user', None)
    _autenticar(client, 1, 'admin')
    shop.set_user_profile('2', dict(name='Ana Silva', email='privado@example.com'))
    shop.set_user_profile('3', dict(name='Ana Souza'))
    for i in range(12):
        shop.set_user_profile(str(i+10), dict(username='ana_'+str(i)))
    assert client.get(path+'?q=  ').json['users'] == []
    assert client.get(path+'?q='+'a'*101).status_code == 400
    assert client.get(path+'?q=%25').json['users'] == []
    assert len(client.get(path+'?q=ana').json['users']) == 10
    result = client.get(path+'?q=SilV').json['users']
    assert result == [dict(username='ana2', name='Ana Silva', id='2')]
    assert client.get(path+'?q=2').json['users'][0] == result[0]
    assert client.get(path+'?q=ANA2').json['users'][0] == result[0]
    item = add(COUPON)
    redeem(item)
    redeem(item, uid='3')
    history = ADMIN+'/redemptions'
    assert client.get(history+'?q=ana').json['metrics']['total'] == 2
    filtered = client.get(history+'?q=silva').json
    assert [row['user_id'] for row in filtered['rows']] == ['2']
    assert filtered['metrics']['spent'] == 50 and filtered['metrics']['popular'][0]['count'] == 1
    assert client.get(history+'?user=3&q=ana').json['metrics']['total'] == 1


def test_creditos_fracionarios_recalculo_ranking_e_temporada(setup, config_file, client, monkeypatch):
    c = dict(MANUAL, XP_STORE_ENABLED=True, XP_STORE_CARRY=False, XP_STORE_RATE=33,
             XP_STORE_ADJUSTMENTS=True)
    config_file(**c)
    monkeypatch.setattr(store, 'agora_utc', lambda: NOW)
    sync(setup, [play(1, 7)], c)
    sync(setup, [play(1, 7)], c)
    assert balance() == 7_000_000 * 33 // 100
    assert StoreEntry.query.count() == 1
    maintenance.adjust('2', 1000, 'Ajuste', 'a', c)
    _autenticar(client, 2, 'user')
    before = client.get('/api/xp/progress').json
    ranking = client.get('/api/xp/ranking').json
    redeem(add(COUPON, max_per_user=1, limit_period='season'))
    assert balance() == 280*UNIT + 2_310_000
    maintenance.recalculate('2', False)
    assert balance() == 280*UNIT + 2_310_000
    assert client.get('/api/xp/progress').json['level'] == before['level']
    assert client.get('/api/xp/ranking').json == ranking
    old = seasons.current().id
    seasons.reset(c, force=True)
    assert seasons.current().id != old and balance() == 0
    assert db.session.get(UserProfile, '2').lifetime_xp == 1000


def test_notificacao_independente_de_telegram(shop, config_file, monkeypatch):
    config_file(XP_NOTIFY_STORE_REDEEM_PUSH=True, XP_NOTIFY_STORE_REDEEM_TELEGRAM=False,
                XP_NOTIFY_STORE_REDEEM_WHATSAPP=True, WHATSAPP_ENABLED=True, PUSH_ENABLED=True)
    item = add()
    redeem(item)
    redeem(item)
    assert {d.channel for d in XPDelivery.query.all()} == {'PUSH', 'WHATSAPP', 'INTERNAL'}
    monkeypatch.setattr(notices, 'queue', Mock(side_effect=RuntimeError))
    assert redeem(item, 'b')['status'] == 'completed' and balance() == 0


def test_falha_notifica_apenas_administracao_e_estorno_avisa_titular(shop, config_file, monkeypatch):
    config_file(ADMIN_USER_ID='1', XP_NOTIFY_STORE_FAILURE_PUSH=True, PUSH_ENABLED=True,
                XP_NOTIFY_STORE_FAILURE_WHATSAPP=True, WHATSAPP_ENABLED=True)
    shop.set_user_profile('1', dict(username='Admin', phone_number='5511999991234'))
    shop.set_user_profile('2', dict(phone_number='5511999999999'))
    push, notifier = Mock(), Mock()
    push.enviar_ao_administrador.return_value = 1
    notifier._send_whatsapp_notification.return_value = True
    monkeypatch.setattr(extensions, 'push_manager', push)
    monkeypatch.setattr(extensions, 'notifier_manager', notifier)
    monkeypatch.setattr(store, 'apply_benefit', Mock(side_effect=ValueError))
    item = add(COUPON)
    assert redeem(item)['status'] == redeem(item)['status'] == 'refunded'
    notices.deliver()
    notices.deliver()
    push.enviar_ao_administrador.assert_called_once()
    push.enviar.assert_not_called()
    notifier._send_whatsapp_notification.assert_called_once()
    assert notifier._send_whatsapp_notification.call_args.args[0] == '5511999991234'
    assert Notification.query.filter_by(media_user_id=None, category='error').count() == 1
    assert 'Devolvemos' in Notification.query.filter_by(media_user_id='2').one().message


def test_upgrade_com_dados_existentes(tmp_path):
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'f62c97b1ae03')
    path = tmp_path / 'app_data.db'
    with sqlite3.connect(path) as con:
        con.execute("""INSERT INTO coupons (code, discount_type, value, max_uses, use_count, is_active, created_at)
                       VALUES ('PUBLICO', 'percentage', 10, 3, 1, 1, CURRENT_TIMESTAMP)""")
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    with sqlite3.connect(path) as con:
        assert con.execute('SELECT owner_id, use_count FROM coupons').fetchall() == [(None, 1)]
        assert con.execute('SELECT COUNT(*) FROM xp_store_entries').fetchone() == (0,)
        assert not con.execute('PRAGMA foreign_key_check').fetchall()


def test_loja_desativada_por_padrao_e_corte_na_ativacao(setup, client):
    from app.config import load_or_create_config
    _autenticar(client, 1, 'admin')
    assert load_or_create_config()['XP_STORE_ENABLED'] is False
    sync(setup, [play()], {})
    assert balance() == 0
    assert client.post('/api/system/settings', json=dict(XP_STORE_ENABLED=True)).status_code == 200
    c = load_or_create_config()
    assert c['XP_STORE_SINCE']
    sync(setup, [play(), play(2)], dict(c, XP_STORE_SINCE=(NOW+timedelta(days=1)).isoformat()))
    assert balance() == 0


def test_missoes_e_conquistas_sem_creditos_duplicados(setup):
    from tests.test_conquistas import sync as medals, films
    c = dict(XP_STORE_ENABLED=True, XP_STORE_MISSIONS=True, XP_MISSIONS=True,
             XP_STORE_ACHIEVEMENTS=True)
    rows = [play(duration=1800, percent_complete=100)]
    for _ in range(2):
        sync(setup, rows, c)
        medals(films(20), **c)
    assert StoreEntry.query.filter_by(source='mission').count() == 2
    assert StoreEntry.query.filter_by(source='achievement').count() == 3
    assert balance() == (90+250)*UNIT


def test_virada_preserva_fracoes_e_limite_por_temporada(shop, config_file, monkeypatch):
    c = dict(MANUAL, XP_STORE_CARRY=True)
    config_file(**c)
    monkeypatch.setattr(store, 'agora_utc', lambda: NOW)
    item = add(COUPON, max_per_user=1, limit_period='season')
    redeem(item)
    with pytest.raises(store.StoreError, match='Limite'):
        redeem(item, 'b')
    seasons.reset(c, force=True)
    assert balance() == 50*UNIT
    redeem(item, 'b')
    assert balance() == 0


def test_monitor_de_sessoes_usa_horario_real(shop):
    from app.services.stream_manager import StreamManager
    from tests.test_stream_manager import ProviderFalso, sessao
    from tests.conftest import FakeDataManager
    monitor = StreamManager(sessions_provider=ProviderFalso(), data_manager=FakeDataManager(), user_manager=None)
    redeem(add(SCREEN))
    streams = [sessao(session_key=str(n), user_id=2) for n in range(3)]
    profile = shop.get_user_profile('2')
    monitor._enforce_screen_limits('2', 'ana2', streams, profile, {})
    assert not monitor.sessions.terminadas
    R.query.one().expires_at = agora_utc() - timedelta(seconds=2)
    db.session.commit()
    monitor._enforce_screen_limits('2', 'ana2', streams, profile, {})
    assert len(monitor.sessions.terminadas) == 1


def test_pagamentos_confirmados_concorrentes_mesmo_cupom(app, shop):
    redeem(add(COUPON))
    code = Coupon.query.one().code
    for tx in ('1', '2', '3'):
        db.session.add(PixPayment(txid=tx, media_user_id='3' if tx == '3' else '2', username='a',
                                  status='PROCESSANDO', value=10, created_at=agora_utc().isoformat(),
                                  coupon_code=code))
    db.session.commit()
    with pytest.raises(ValueError):
        shop.concluir_pagamento_pix('3')
    results = race(app, lambda: shop.concluir_pagamento_pix('1'), lambda: shop.concluir_pagamento_pix('2'))
    assert results == [True]
    assert PixPayment.query.filter_by(status='CONCLUIDA').count() == CouponUsage.query.count() == 1


def test_recebimento_pix_incompativel_fica_em_revisao_sem_entregar_acesso(app, shop):
    from app.services import pendencias
    redeem(add(COUPON))
    code = Coupon.query.one().code
    # Simula duas cobranças antigas confirmadas pelo banco e uma de outro titular.
    for tx in ('a', 'b', 'c'):
        db.session.add(PixPayment(txid=tx, media_user_id='3' if tx == 'c' else '2', username='a',
                                  status='ATIVA', value=10, created_at=agora_utc().isoformat(),
                                  coupon_code=code))
    db.session.commit()
    assert not shop.confirmar_recebimento_pix('c')
    assert pendencias.existe('pix_revisao', 'c') and not pendencias.existe('pix', 'c')
    results = race(app, lambda: shop.confirmar_recebimento_pix('a'), lambda: shop.confirmar_recebimento_pix('b'))
    assert sorted(results) == [False, True]
    assert len(pendencias.pendentes('pix_revisao')) == 2
    accepted, = pendencias.pendentes('pix')
    assert shop.concluir_pagamento_pix(accepted)
    assert CouponUsage.query.count() == 1


def test_retomada_do_agendamento_apos_worker_sem_scheduler(shop):
    extensions.scheduler.running = False
    item = add()
    redeem(item)
    row = R.query.one()
    assert row.next_attempt and not extensions.scheduler.add_job.called
    extensions.scheduler.running = True
    store_jobs.process()
    assert row.next_attempt is None and extensions.scheduler.add_job.call_count == 1
    assert redeem(item)['status'] == 'completed'
    assert extensions.scheduler.add_job.call_count == 1
