"""Pontuação persistida, incluindo atrasos e várias páginas da mesma fonte."""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import XPEvent as E
from app.services.xp import UNIT, collections, ledger, maintenance
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import NOW, TS, play, profile, setup, sync

pytestmark = pytest.mark.integration
BALANCED = dict(XP_BALANCED=True, XP_PROTECT=True, XP_MINUTES=0, XP_REPEAT_BONUS=False)


@pytest.mark.parametrize('split', [True, False])
def test_primeira_parcial_nao_bloqueia_conclusao(setup, client, split):
    rows = [play(1, 60, TS-300), play(2, 60, TS-200, percent_complete=100),
            play(3, 60, TS-100, percent_complete=100)]
    if split:
        assert sync(setup, rows[:1], BALANCED) == 11
    assert sync(setup, rows, BALANCED) == sync(setup, rows, BALANCED) == 43
    first, second, last = E.query.order_by(E.id).all()
    assert first.details['components']['first_play_bonus'] == 10*UNIT
    assert second.details['components']['completion_bonus'] == 30*UNIT
    assert last.bonus_units == 0
    _autenticar(client, 2, 'user')
    lines = client.get('/api/xp/events').json['rows']
    assert '30 XP' in lines[1]['composition'] and '10 XP' in lines[2]['composition']


@pytest.mark.parametrize('days,amount', [(29, 0), (30, 30)])
def test_intervalo_de_conclusao(setup, days, amount):
    c = dict(BALANCED, XP_REPEAT_BONUS=True)
    sync(setup, [play(1, 60, TS-60-days*86400, percent_complete=99),
                 play(2, percent_complete=99)], c)
    assert E.query.order_by(E.id.desc()).first().bonus_units == (10+amount)*UNIT


def test_composicao_com_limite_e_colecoes(setup, monkeypatch):
    monkeypatch.setattr(collections, 'catalog', lambda *args: lambda key: dict(episodes=[('film','s')], ended=True))
    episode = dict(play(percent_complete=100), media_type='episode', grandparent_rating_key='9')
    c = dict(BALANCED, XP_DAILY=155, XP_DAILY_BONUS=150)
    assert sync(setup, [episode], c) == 151
    e = E.query.one()
    parts = e.details['components']
    assert parts == dict(base_xp=UNIT, completion_bonus=10*UNIT, first_play_bonus=10*UNIT,
                         season_completion_bonus=100*UNIT, series_completion_bonus=30*UNIT)
    assert e.total_units == sum(parts.values()) and e.bonus_units == 150*UNIT
    maintenance.adjust('2', -1, 'Correção', 'id', c)
    assert E.query.filter_by(event_type='adjustment').one().details['components']['administrative_adjustment'] == -UNIT


def test_bonus_legado_sem_composicao(setup, client):
    sync(setup, [play(at=TS-3600)], BALANCED)
    e = E.query.one()
    e.details = {'first': True}
    db.session.commit()
    assert sync(setup, [play(2, percent_complete=100)], BALANCED) == 42
    assert e.details == {'first': True}
    _autenticar(client, 2, 'user')
    assert 'sem detalhamento' in client.get('/api/xp/events').json['rows'][-1]['composition']
