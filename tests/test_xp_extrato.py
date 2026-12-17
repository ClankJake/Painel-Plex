"""Detalhes do extrato e sinais de sobreposição."""
import pytest

from app.models import XPEvent
from app.services.xp import UNIT
from app.xp_settings import validate
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import setup, sync, play, TS

pytestmark = pytest.mark.integration


@pytest.mark.parametrize('overlap,limit,flag', [(1,0,True),(9,10,False),(10,10,False),(11,10,True)])
def test_tolerancia_so_altera_alerta(setup, overlap, limit, flag):
    c = dict(XP_PROTECT=True, XP_MINUTES=0, XP_OVERLAP_TOLERANCE_SECONDS=limit)
    rows = [play(i,60,TS-600+i*(60-overlap),player=str(i)) for i in range(5)]
    sync(setup,rows,c)
    events = XPEvent.query.order_by(XPEvent.id).all()
    assert sum(e.watch_seconds for e in events) == 300 - 4*overlap
    for e in events[1:]:
        assert e.details['deducted_seconds'] == e.details['overlap_seconds'] == overlap
        assert bool(e.details.get('tolerated')) != flag
        assert bool(e.details.get('flag')) == flag
    assert sync(setup,rows,dict(c,XP_OVERLAP_TOLERANCE_SECONDS=300)) == (300-4*overlap)//60


@pytest.mark.parametrize('config', [dict(XP_PROTECT=False),dict(XP_PROTECT=True,XP_OVERLAP=False)])
def test_sem_desconto(setup,config):
    sync(setup,[play(1,60,TS-110), play(2)],dict(config,XP_MINUTES=0,XP_OVERLAP_TOLERANCE_SECONDS=10))
    assert XPEvent.query.order_by(XPEvent.id.desc()).first().details['deducted_seconds'] == 0
    assert sum(e.total_units for e in XPEvent.query.all()) == 2*UNIT


@pytest.mark.parametrize('v', [-1,301,False,2.1,'NaN','inf'])
def test_tolerancia_invalida(v):
    with pytest.raises(ValueError):
        validate(dict(XP_OVERLAP_TOLERANCE_SECONDS=v),{})


def test_extrato_fracoes_e_filtros(setup,client):
    sync(setup,[play(1,45)])
    _autenticar(client,2,'user')
    balance = client.get('/api/xp/progress').json['balance']
    assert balance['integer'] == 0 and balance['units'] == str(UNIT*3//4)
    assert balance['missing'].endswith('25')
    row, = client.get('/api/xp/events?source=tautulli').json['rows']
    assert row['exact'] == balance['exact'] and row['total'] == 0
    assert '00:00:45' in dict(row['breakdown']).values()
    for query in ('source=plex','limited=1','bonus=1'):
        assert not client.get('/api/xp/events?'+query).json['rows']

def test_csv_fracoes(setup,client):
    sync(setup,[play(1,45)])
    _autenticar(client,1,'admin')
    assert b'45000000' in client.get('/api/xp/events.csv?user=2').data
