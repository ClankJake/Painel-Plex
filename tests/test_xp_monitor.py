"""Diagnóstico de falhas sem credenciais e sem mover o marcador."""
import pytest
from unittest.mock import Mock
from app.models import XPSyncStatus, XPAccount
from tests.test_xp_ledger import setup, sync, play, History, profile, NOW
from tests.test_users_api_authorization import _autenticar

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('error,code', [
    (TimeoutError('url?token=segredo'),'timeout'),
    (ValueError('Página repetida'),'repeated'),
    (ValueError('Página incompleta'),'incomplete'),
    (ConnectionError('segredo'),'tautulli'),
    (ValueError('API não configurada'),'config')])
def test_diagnostico_e_retomada(setup,error,code):
    sync(setup,[play()])
    marker = profile().xp_last_sync_at
    api = History()
    api.get_history = Mock(side_effect=error)
    for n in (1,2):
        with pytest.raises(type(error)):
            sync(setup,api)
        row = XPSyncStatus.query.one()
        assert row.code == code and row.failures == n
        assert 'segredo' not in str(row.__dict__)
        assert XPAccount.query.one().synced_at == NOW and profile().xp_last_sync_at == marker
    sync(setup,[play(),play(2),dict(row_id=3,state='paused',started=marker-5)])
    row = XPSyncStatus.query.one()
    assert row.state == 'warnings' and row.failures == 0
    assert row.counters['pending'] == row.counters['new'] == row.counters['duplicates'] == 1
    assert row.counters['scanned'] == 3


def test_autorizacao(setup,client):
    sync(setup,[play()])
    _autenticar(client,2,'user')
    for path in ('monitor','deliveries'):
        assert client.get('/api/xp/'+path).status_code == 403
    assert client.post('/api/xp/deliveries',json={}).status_code == 403


def test_monitor_paginado_e_cache(setup,client):
    _autenticar(client,1,'admin')
    for uid in range(2,30):
        sync(setup,[play()],uid=str(uid))
    path = '/api/xp/monitor?state=synced'
    body = client.get(path).json
    assert body['more'] and len(body['rows']) == 25
    assert body['stats']['day'] == 28
    assert len(client.get(path+'&page=2').json['rows']) == 3
    sync(setup,[play(),play(2)])
    body = client.get(path+'&q=ana2&sort=xp').json
    assert body['stats']['day'] == 29
    assert body['rows'][0]['xp'] == 2 and body['stats']['duplicates'] == 1


def test_consultas_independem_do_numero_de_perfis(setup,client):
    from app.extensions import db
    from sqlalchemy import event
    _autenticar(client,1,'admin')
    for n in range(25):
        sync(setup,[play()],uid=str(20+n))
    queries = []
    def track(conn,cursor,sql,*args):
        if sql.lstrip().upper().startswith('SELECT'):
            queries.append(sql)
    event.listen(db.engine,'before_cursor_execute',track)
    try:
        counts = []
        for term in ('ana21','ana','ana'):
            queries.clear()
            result = client.get('/api/xp/monitor?q='+term+('&refresh=1' if len(counts)<2 else ''))
            assert result.status_code == 200
            counts.append(len(queries))
        print('Consultas com 1, 25 e 25 (cache) perfis', counts)
        assert counts[0] == counts[1] and counts[2] < counts[1]
        assert not any('xp_events' in sql for sql in queries)
    finally:
        event.remove(db.engine,'before_cursor_execute',track)
