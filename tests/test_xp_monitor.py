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
