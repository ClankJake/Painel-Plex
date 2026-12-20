from datetime import timedelta
from unittest.mock import Mock

import pytest
from app import extensions
from app.models import XPDelivery as D, Task
from app.services.xp import maintenance, notices
from tests.test_xp_ledger import setup, NOW
from tests.test_users_api_authorization import _autenticar

pytestmark = pytest.mark.integration


@pytest.fixture
def queue(setup,monkeypatch):
    setup.set_user_profile('2',dict(username='Ana',telegram_user='12345',phone_number='123'))
    c = dict(TELEGRAM_ENABLED=True, WHATSAPP_ENABLED=True, XP_NOTIFY_ADJUST_TELEGRAM=True,
             XP_NOTIFY_ADJUST_WHATSAPP=True, XP_NOTICE_MAX_ATTEMPTS=2)
    clock = [NOW]
    manager = Mock()
    manager._send_whatsapp_notification.return_value = False
    monkeypatch.setattr(extensions,'notifier_manager',manager)
    monkeypatch.setattr(notices,'load_or_create_config',lambda:c)
    monkeypatch.setattr(notices,'agora_utc',lambda:clock[0])
    maintenance.adjust('2',5,'teste','token',c)
    return c,clock,manager


def test_falha_parcial_e_reenvio(queue,client):
    c,clock,m = queue
    notices.deliver()
    notices.deliver()
    d = D.query.filter_by(channel='WHATSAPP').one()
    assert d.status == 'retry' and d.next_attempt == NOW+timedelta(minutes=1)
    clock[0] = d.next_attempt
    notices.deliver()
    assert d.status == 'failed' and d.attempts == 2
    _autenticar(client,1,'admin')
    url = '/api/xp/deliveries'
    assert len(client.get(url).json['rows']) == 1
    data = dict(id=d.id,action='retry',confirm=True)
    assert client.post(url,json=data).status_code == 200
    assert client.post(url,json=data).status_code == 409
    m._send_whatsapp_notification.return_value = None
    notices.deliver()
    assert d.status == 'sent' and not d.message
    assert m._send_telegram_notification.call_count == 1 and m._send_whatsapp_notification.call_count == 3
    assert Task.query.one().status == 'completed'


def test_interrupcao_e_timeout(queue,client):
    c,clock,m = queue
    d = D.query.filter_by(channel='TELEGRAM').one()
    d.status, d.last_attempt = 'running', NOW-timedelta(hours=1)
    extensions.db.session.commit()
    m._send_whatsapp_notification.side_effect = TimeoutError('segredo')
    notices.deliver()
    notices.deliver()
    assert D.query.filter_by(status='uncertain').count() == 2
    assert not m._send_telegram_notification.called
    _autenticar(client,1,'admin')
    assert client.post('/api/xp/deliveries',json=dict(confirm=True,id=d.id,action='retry')).status_code == 409
    assert 'segredo' not in client.get('/api/xp/deliveries').text


def test_desativado(queue):
    c,clock,m = queue
    c['XP_ENABLED'] = False
    notices.deliver()
    assert not m.mock_calls and D.query.filter_by(status='cancelled').count() == 2


def test_atrasos_limite_e_cancelamento(queue,client):
    c,clock,m = queue
    c['XP_NOTICE_MAX_ATTEMPTS'] = 5
    m._send_whatsapp_notification.return_value = {'success':False}
    for n,delay in enumerate([1,5,15,60],1):
        notices.deliver()
        d = D.query.filter_by(channel='WHATSAPP').one()
        assert d.attempts == n and d.next_attempt == clock[0]+timedelta(minutes=delay)
        clock[0] = d.next_attempt
    _autenticar(client,1,'admin')
    assert client.post('/api/xp/deliveries',json=dict(confirm=True,id=d.id,action='cancel')).status_code == 200
    notices.deliver()
    assert d.status == 'cancelled' and not d.message and m._send_whatsapp_notification.call_count == 4


def test_legado_interrompido_nao_reenvia(setup,monkeypatch):
    import json
    setup.set_user_profile('2',dict(username='Ana'))
    payload = json.dumps(dict(uid='2',kind='LEVEL',text='Aviso',channels=['INTERNAL']))
    for state in ('pending','running'):
        extensions.db.session.add(Task(name='xp_notice',status=state,payload=payload))
    extensions.db.session.commit()
    notices.deliver()
    notices.deliver()
    assert sorted(x.status for x in D.query.all()) == ['sent','uncertain']
