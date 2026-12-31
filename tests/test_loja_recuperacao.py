"""Recuperação local, respostas perdidas e intervenção com conexões distintas."""
import json
import sqlite3
from datetime import timedelta
from unittest.mock import Mock

import pytest
from flask import g

from app import extensions
from app.extensions import db
from app.models import (AuditLog, BlockedUser, Coupon, CouponUsage, PixPayment, RewardItem,
                        RewardRedemption as R, StoreEntry, UserProfile, XPDelivery, agora_utc)
from app.services.xp import UNIT, screens, store, store_jobs as jobs
from tests.test_arranque_migracoes import executar
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_store import ADMIN, API, COUPON, SCREEN, add, balance, race, redeem, setup as setup, shop as shop

pytestmark = pytest.mark.integration
REASON = 'Conferência de entrega pelo suporte'


def admin(client):
    g.pop('_login_user', None)
    _autenticar(client, 1, 'admin')


def force(row):
    row.next_attempt = agora_utc()
    db.session.commit()
    jobs.process()
    db.session.expire_all()


def expired(config_file, monkeypatch):
    config_file(XP_STORE_EXPIRED=True, MEDIA_SERVER_TYPE='plex')
    server = Mock(stream_limit=None)
    server.get_user_by_id.return_value = None
    monkeypatch.setattr(extensions, 'media_server', server)
    profile = db.session.get(UserProfile, '2')
    profile.expiration_date = (agora_utc()-timedelta(hours=2)).isoformat()
    db.session.add(BlockedUser(media_user_id='2', username='ana2', block_reason='expired'))
    db.session.commit()
    return profile, server


def plugin(monkeypatch, installed=None):
    remote = Mock()
    remote.esta_disponivel.return_value = installed
    monkeypatch.setattr(extensions, 'media_server', Mock(stream_limit=remote))
    return remote


@pytest.mark.parametrize('case', ['prazo', 'manual', 'pix', 'remoção', 'servidor', 'limite', 'tempo'])
def test_reativacao_sem_acesso_nao_conclui(shop, config_file, monkeypatch, case):
    profile, server = expired(config_file, monkeypatch)
    old = profile.expiration_date
    item = add()
    receipt = redeem(item)
    row = R.query.one()
    assert receipt['status'] == 'processing' and row.redemption_details['unblock']
    assert row.last_attempt and row.next_attempt and row.redemption_details['scheduled']
    expected = profile.expiration_date
    if case == 'prazo':
        monkeypatch.setattr(jobs, 'agora_utc', lambda: store.utc_date(expected)+timedelta(hours=1))
    elif case == 'manual':
        db.session.get(BlockedUser, '2').block_reason = 'manual'
    elif case == 'pix':
        expected = (agora_utc()+timedelta(days=40)).isoformat()
        profile.expiration_date, profile.expiration_job_id = expected, 'pagamento'
        db.session.add(PixPayment(txid='novo', media_user_id='2', username='ana2', status='CONCLUIDA',
                                  value=15, created_at=agora_utc().isoformat()))
        db.session.delete(db.session.get(BlockedUser,'2'))
    elif case == 'remoção':
        db.session.delete(profile)
    elif case == 'servidor':
        config_file(MEDIA_SERVER_TYPE='jellyfin')
    elif case == 'tempo':
        row.recovery_started = agora_utc()-timedelta(days=3)
    else:
        config_file(XP_STORE_ATTEMPTS=2)
    force(row)
    assert row.delivered_at is None and row.next_attempt is None
    if case in ('limite', 'tempo', 'prazo'):
        assert row.status == 'refunded' and balance() == 100*UNIT
        assert profile.expiration_date == old
    else:
        assert row.status == 'manual_review' and row.review_reason
        if case != 'remoção':
            assert profile.expiration_date == expected and balance() == 50*UNIT
        if case == 'pix':
            assert PixPayment.query.one().value == 15 and profile.expiration_job_id == 'pagamento'
    server.unblock_user.assert_not_called()


@pytest.mark.parametrize('jellyfin', [False, True])
def test_confirmacao_exige_estado_real_e_nao_soma_dias(shop, config_file, monkeypatch, jellyfin):
    profile, server = expired(config_file, monkeypatch)
    if jellyfin:
        config_file(MEDIA_SERVER_TYPE='jellyfin')
        profile.media_server_type = 'jellyfin'
        db.session.commit()
        server.users._get_policy.side_effect = [{'IsDisabled': True}, {'IsDisabled': True}, {'IsDisabled': False}]
    else:
        server.get_user_by_id.side_effect = [dict(id='2'), None, dict(id='2')]
    def activate(uid):
        shop.remove_blocked_user(uid)
        return {'success': True}
    server.unblock_user.side_effect = activate
    item = add()
    receipt = redeem(item)
    row, end = R.query.one(), profile.expiration_date
    assert row.status == 'processing'
    force(row)
    assert row.status == 'completed' and row.redemption_details['reactivated']
    assert profile.expiration_date == end and redeem(item) == receipt
    assert server.unblock_user.call_count == 1
    assert XPDelivery.query.filter_by(kind='STORE_REDEEM').count() == 1


def test_prazo_durante_resultado_incerto(shop, config_file, monkeypatch):
    profile, server = expired(config_file, monkeypatch)
    server.get_user_by_id.return_value = dict(id='2')
    server.unblock_user.side_effect = TimeoutError('Token-privado')
    item = add()
    redeem(item)
    row = R.query.one()
    now = store.utc_date(profile.expiration_date)+timedelta(minutes=3)
    monkeypatch.setattr(jobs, 'agora_utc', lambda: now)
    force(row)
    assert row.status == 'manual_review' and row.next_attempt is None and balance() == 50*UNIT
    with pytest.raises(store.StoreError):
        redeem(item, 'other')
    assert 'Token-privado' not in str(row.last_error)


@pytest.mark.parametrize('case', ['ilimitado', 'expirado', 'bloqueado', 'indisponível', 'plugin_removido'])
def test_tela_sem_envio_tem_recuperacao_finita(shop, config_file, monkeypatch, case):
    config_file(XP_STORE_ATTEMPTS=2)
    remote = plugin(monkeypatch)
    item = add(SCREEN, max_stock=1, max_per_user=1)
    redeem(item)
    row = R.query.one()
    profile = db.session.get(UserProfile, '2')
    if case == 'ilimitado':
        profile.screen_limit = 0
    elif case == 'expirado':
        profile.expiration_date = '2020-01-01'
    elif case == 'bloqueado':
        db.session.add(BlockedUser(media_user_id='2',username='ana2',block_reason='manual'))
    elif case == 'plugin_removido':
        remote.esta_disponivel.return_value = False
    force(row)
    if case == 'plugin_removido':
        assert row.status == 'completed' and screens.effective_limit('2', 2) == 3
    else:
        assert row.status == 'refunded' and balance() == 100*UNIT
        assert RewardItem.query.one().stock_used == 0 and store.catalog('2')['total'] == 0
        assert (profile.xp, profile.lifetime_xp) == (123,500)
    remote.definir_limite.assert_not_called()


def test_timeout_apos_aplicacao_e_revisao_admin(shop, config_file, monkeypatch, client):
    config_file(XP_STORE_ATTEMPTS=1)
    remote = plugin(monkeypatch, True)
    remote.definir_limite.side_effect = TimeoutError('https://private.example/token')
    item = add(SCREEN)
    receipt = redeem(item)
    row = R.query.one()
    assert row.status == 'manual_review' and row.attempts == 1
    assert row.next_attempt is None and row.last_attempt and row.review_reason
    assert store.catalog('2')['items'][0]['reason']
    path = ADMIN+'/redemptions/'+str(row.id)
    data = dict(action='resolve', revision=row.revision, reason=REASON, confirm=True)
    assert client.get(path).status_code == client.post(path+'/actions', json=data).status_code == 403
    admin(client)
    detail = client.get(path)
    assert 'private.example' not in detail.text and len(detail.json['row']['entries']) == 1
    assert client.post(path+'/actions',json={**data,'confirm':False}).status_code == 400
    remote.limite_individual.return_value = 3
    assert client.post(path+'/actions',json={**data,'action':'refund'}).status_code == 409
    for _ in range(2):
        assert client.post(path+'/actions',json=data).status_code == 200
    assert row.status == 'completed' and row.delivered_at and row.resolved_by == '1'
    assert redeem(item) == receipt and receipt['status'] == 'processing'
    assert remote.definir_limite.call_count == 1
    assert XPDelivery.query.filter_by(kind='STORE_REDEEM').count() == 1
    assert XPDelivery.query.filter_by(kind='STORE_REVIEW').count() == 1
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id, '1', 'refund', row.revision, True, REASON)


def test_consulta_por_chave_e_reserva(shop, client):
    headers = {'Idempotency-Key':'intent'}
    path = API+'/status'
    assert client.get(path).status_code == 400
    assert not client.get(path, headers=headers).json['found']
    redeem(add(COUPON))
    result = client.get(path, headers=headers).json
    assert result['row']['code'] == Coupon.query.one().code
    g.pop('_login_user', None)
    _autenticar(client, 3, 'user')
    assert client.get(path,headers=headers).json == dict(success=True,found=False)
    assert client.get(API+'/redemptions/1').status_code == 404
    admin(client)
    assert Coupon.query.one().code not in client.get(ADMIN+'/redemptions/1').text
    assert R.query.count() == 1


@pytest.mark.parametrize('state', ['ATIVA','PROCESSANDO','CONCLUIDA','uso'])
def test_estorno_cupom_comprometido(shop, state):
    redeem(add(COUPON))
    coupon, row = Coupon.query.one(), R.query.one()
    if state == 'uso':
        db.session.add(CouponUsage(coupon_id=coupon.id, media_user_id='2'))
    else:
        db.session.add(PixPayment(txid='ativo', media_user_id='2', username='Ana', status=state, value=20,
                       coupon_code=coupon.code, created_at=agora_utc().isoformat()))
    db.session.commit()
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id,'1','refund',row.revision,True,REASON)
    assert coupon.is_active and balance() == 50*UNIT


@pytest.mark.parametrize('scheduler', [False,True])
def test_compensacao_concorrente(app, shop, scheduler, monkeypatch, config_file, client):
    if scheduler:
        plugin(monkeypatch)
        config_file(XP_STORE_ATTEMPTS=2)
    item = add(SCREEN if scheduler else COUPON, max_stock=1, cooldown_days=1, max_per_user=1)
    redeem(item)
    row = R.query.one()
    if scheduler:
        row.next_attempt = agora_utc()
        db.session.commit()
    rid, revision = row.id, row.revision
    def refund(who):
        return jobs.intervene(rid, who,'refund',revision,True,REASON)
    race(app,lambda:refund('1'), jobs.process if scheduler else lambda:refund('4'))
    jobs.process()
    assert row.status == 'refunded' and balance() == 100*UNIT
    assert sum(e.units for e in StoreEntry.query.filter_by(user_id='2')) == balance()
    assert StoreEntry.query.filter_by(source='reward_refund').count() == 1
    assert RewardItem.query.one().stock_used == store.catalog('2')['total'] == 0
    assert store.catalog('2')['items'][0]['reason'] is None
    assert XPDelivery.query.filter_by(kind='STORE_REFUND').count() == 1
    assert AuditLog.query.filter_by(acao='loja.refunded').count() == 1
    if not scheduler:
        assert not Coupon.query.one().is_active
        with pytest.raises(ValueError):
            shop.record_coupon_usage(Coupon.query.one().code, '2')
    admin(client)
    stats = client.get(ADMIN+'/redemptions').json['metrics']
    assert stats['spent'] == 0 and stats['refunded'] == 50


def test_migracao_pendencia_legada(tmp_path):
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'a47b820cd135')
    path = tmp_path / 'app_data.db'
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO reward_items
            (id,name,description,icon,reward_type,payload,cost_xp,stock_used,limit_period,cooldown_days,
            sort_order,is_active,version,created_at,updated_at) VALUES
            (1,'Teste','','+','extra_days','{}',5,1,'month',0,0,1,1,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)""")
        conn.execute("""INSERT INTO reward_redemptions (reward_item_id,idempotency_key,snapshot,
            reward_type,cost_xp,status,days,redemption_details,attempts,created_at)
            VALUES(1,'abc','{}','extra_days',5,'processing',1,?,2,CURRENT_TIMESTAMP)""",
                     (json.dumps({'unblock':True}),))
        conn.execute("""INSERT INTO coupons (code, owner_id,discount_type,value,max_uses,use_count,is_active,created_at)
                        VALUES ('PRIVADO','2','percentage',10,1,0,1,CURRENT_TIMESTAMP)""")
        conn.execute("""INSERT INTO pix_payments (txid, media_user_id, username, value, status, created_at,
                        referral_credit_used, is_proration, coupon_code)
                        VALUES ('pago','2','Ana',20,'CONCLUIDA',CURRENT_TIMESTAMP,0,0,'PRIVADO')""")
        conn.execute("""INSERT INTO xp_store_entries (event_id,source,units,hundredths,created_at)
                        VALUES ('redeem:1','reward_redeem',-300000000,0,CURRENT_TIMESTAMP)""")
    executar(tmp_path,'-m','flask','db','upgrade')
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT status,idempotency_key FROM reward_redemptions').fetchone()==('manual_review','abc')
        assert conn.execute('SELECT owner_id FROM coupons').fetchone()==('2',)
        assert conn.execute('SELECT value, coupon_code FROM pix_payments').fetchall()==[(20,'PRIVADO')]
        assert conn.execute('SELECT units FROM xp_store_entries').fetchone()==(-300000000,)
        assert conn.execute('SELECT version_num FROM alembic_version').fetchall()==[('d3b2174fa900',)]
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


@pytest.mark.parametrize('caso', ['aplicada', 'removido', 'falha', 'servidor', 'exclusão'])
def test_retomada_apos_timeout_externo(shop, monkeypatch, config_file, caso):
    config_file(XP_STORE_ATTEMPTS=2)
    remote = plugin(monkeypatch, True)
    def lost(*_):
        assert not db.session().in_transaction()
        raise TimeoutError()
    remote.definir_limite.side_effect = lost
    redeem(add(SCREEN))
    db.session.remove()
    row = R.query.one()
    assert row.redemption_details['uncertain']
    remote.limite_individual.return_value = 3
    if caso == 'removido':
        remote.esta_disponivel.return_value = False
    elif caso == 'falha':
        remote.limite_individual.return_value = None
    elif caso == 'servidor':
        config_file(MEDIA_SERVER_TYPE='jellyfin')
    elif caso == 'exclusão':
        db.session.delete(db.session.get(UserProfile, '2'))
    force(row)
    if caso == 'aplicada':
        assert row.status == 'completed' and row.expires_at and row.delivered_at
        assert remote.definir_limite.call_count == 1 and screens.effective_limit('2', 2) == 3
    else:
        assert row.status == 'manual_review' and row.next_attempt is None and row.delivered_at is None
        assert not StoreEntry.query.filter_by(source='reward_refund').count()


def test_intervencao_depois_de_renovacao_exige_evidencia(shop, config_file, monkeypatch):
    profile, server = expired(config_file, monkeypatch)
    redeem(add())
    row = R.query.one()
    end = (agora_utc()+timedelta(days=60)).isoformat()
    profile.expiration_date, profile.expiration_job_id = end, 'compra'
    force(row)
    assert row.status == 'manual_review'
    server.get_user_by_id.return_value = dict(id='2')
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id,'1','resolve',row.revision,True,REASON)
    shop.remove_blocked_user('2')
    # A compra posterior pode explicar todo o acesso atual. Sem vínculo com
    # os dias originais, a confirmação anterior era um falso positivo.
    with pytest.raises(store.StoreError):
        jobs.intervene(row.id,'1','resolve',row.revision,True,REASON)
    assert row.status == 'manual_review' and not row.delivered_at and not row.resolved_by
    assert profile.expiration_date == end and profile.expiration_job_id == 'compra'
    assert extensions.scheduler.add_job.call_count == 1
    server.unblock_user.assert_not_called()


def test_job_da_loja_nao_substitui_bloqueio_ou_renovacao(app, shop, config_file, monkeypatch):
    from app import scheduler
    monkeypatch.setattr(scheduler, '_app', app)
    profile, server = expired(config_file, monkeypatch)
    server.get_user_by_id.return_value = dict(id='2', username='Ana')
    profile.expiration_job_id = 'xp_end_5'
    db.session.get(BlockedUser,'2').block_reason = 'manual'
    db.session.commit()
    scheduler.end_subscription_job('2','xp_end_5')
    server.block_user.assert_not_called()
    assert db.session.get(BlockedUser, '2').block_reason == 'manual'
    profile.expiration_job_id = 'outra'
    db.session.commit()
    scheduler.end_subscription_job('2','xp_end_5')
    db.session.refresh(profile)
    assert profile.expiration_job_id == 'outra'
    server.block_user.assert_not_called()


def test_revisao_conserva_reserva_e_notifica_uma_vez(shop, monkeypatch, config_file):
    remote = plugin(monkeypatch)
    item = add(SCREEN,max_stock=1,max_per_user=1)
    redeem(item)
    row = R.query.one()
    jobs.intervene(row.id,'1','review',row.revision,True,REASON)
    assert row.status == 'manual_review' and balance() == 50*UNIT
    assert RewardItem.query.one().stock_used == 1 and store.catalog('2')['total'] == 1
    jobs.intervene(row.id,'1','verify',row.revision,False,'')
    assert row.status == 'manual_review' and XPDelivery.query.filter_by(kind='STORE_REVIEW').count() == 1
    remote.esta_disponivel.return_value = True
    remote.definir_limite.return_value = True
    jobs.intervene(row.id,'1','retry',row.revision,False,'')
    assert row.status == 'completed' and row.resolved_by == '1'
    assert XPDelivery.query.filter_by(kind='STORE_REDEEM').count() == 1
    assert StoreEntry.query.filter_by(source='reward_redeem').count() == 1


def test_transicao_sem_evidencia_e_falha_de_notificacao(shop, monkeypatch):
    plugin(monkeypatch)
    redeem(add(SCREEN))
    row = R.query.one()
    with pytest.raises(ValueError):
        store.transition(db.session, row, 'completed', {})
    with pytest.raises(ValueError):
        store.transition(db.session, row, 'refunded', {})
    monkeypatch.setattr(store.notices,'queue',Mock(side_effect=RuntimeError('erro de aviso')))
    jobs.intervene(row.id,'1','refund',row.revision,True,REASON)
    assert row.status == 'refunded' and balance() == 100*UNIT
    with pytest.raises(ValueError):
        store.transition(db.session, row, 'processing', {})


def test_jellyfin_sem_cliente_nao_equivale_a_plugin_ausente(shop, config_file, client):
    config_file(MEDIA_SERVER_TYPE='jellyfin',XP_STORE_ATTEMPTS=2)
    db.session.get(UserProfile,'2').media_server_type = 'jellyfin'
    db.session.commit()
    redeem(add(SCREEN))
    row = R.query.one()
    assert row.status == 'processing' and not row.delivered_at
    force(row)
    assert row.status == 'refunded' and balance() == 100*UNIT
    config_file(XP_STORE_ENABLED=False)
    assert store.catalog('2')['has_history']
    assert client.get(API+'/redemptions?status=refunded').json['rows'][0]['id'] == row.id


def test_administracao_filtros_csrf_revisao_e_estorno(shop, config_file, monkeypatch, client):
    plugin(monkeypatch)
    item = add(SCREEN)
    redeem(item)
    row = R.query.one()
    row.recovery_started = agora_utc()-timedelta(hours=2)
    db.session.commit()
    admin(client)
    path = ADMIN+'/redemptions'
    data = client.get(path+'?attention=1&type=extra_screen_temp&q=ana&status=processing').json
    assert data['metrics']['spent'] == data['metrics']['screens'] == 0
    assert data['metrics']['pending'] == 1 and data['rows'][0]['old']
    assert data['rows'][0]['snapshot']['id'] == item
    assert not client.get(path+'?type=extra_days').json['rows']
    path += '/1/actions'
    payload = dict(action='review',revision=row.revision,confirm=True,reason=REASON)
    assert client.post(path,json=payload,headers={'Sec-Fetch-Site':'cross-site'}).status_code == 403
    assert client.post(path,json={**payload,'reason':'https://private/'}).status_code == 400
    assert client.post(path,json=payload).status_code == 200
    assert row.status == 'manual_review'
    # Consultar não autoriza estornar quando a conta mudou.
    db.session.get(UserProfile,'2').screen_limit = 0
    db.session.commit()
    assert client.post(path,json=dict(action='verify',revision=row.revision)).status_code == 200
    assert row.status == 'manual_review' and balance() == 50*UNIT
    assert client.post(path,json={**payload,'action':'refund'}).status_code == 409
    assert client.post(path,json=dict(action='refund',revision=row.revision)).status_code == 400
    assert client.post(path,json={**payload,'action':'refund','revision':row.revision}).status_code == 200
    assert row.status == 'refunded' and row.resolved_by == '1' and balance()==100*UNIT
    detail = client.get(ADMIN+'/redemptions/1').json['row']
    assert len(detail['entries'])==2 and detail['refunded_at']
    assert any(e['action']=='loja.intervencao' and str(e['actor'])=='1' for e in detail['timeline'])


def test_estado_de_reativacao_segue_o_vencimento_da_loja(shop, config_file, monkeypatch):
    profile, server = expired(config_file, monkeypatch)
    redeem(add())
    assert store.reactivation_pending('2',profile.expiration_job_id)
    assert not store.reactivation_pending('2','renovacao')
    assert not store.reactivation_pending('3',profile.expiration_job_id)
    server.get_user_by_id.return_value = dict(id='2')
    server.unblock_user.side_effect = lambda uid: dict(success=shop.remove_blocked_user(uid))
    force(R.query.one())
    assert not store.reactivation_pending('2',profile.expiration_job_id)


def test_validade_no_historico_antes_da_varredura(shop, client):
    redeem(add(COUPON))
    row = R.query.one()
    row.expires_at = agora_utc() - timedelta(seconds=2)
    db.session.commit()
    assert client.get(API+'/redemptions?status=expired').json['rows'][0]['status']=='expired'
    assert not client.get(API+'/redemptions?status=completed').json['rows']
    assert row.status=='completed'
    jobs.process()
    assert row.status=='expired'
