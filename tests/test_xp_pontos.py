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


@pytest.mark.parametrize('order', ['together', 'later', 'earlier'])
def test_uniao_de_intervalos_em_varios_dispositivos(setup, order):
    rows = [play(1,3600,TS-7200,player='A'), play(2,3600,TS-3660,player='B')]
    if order != 'together':
        sync(setup, [rows[int(order == 'earlier')]], BALANCED)
    assert sync(setup, rows, BALANCED) == sync(setup, rows, BALANCED) == 119+10
    first, second = E.query.order_by(E.id).all()
    assert second.watch_seconds == 3540 and second.details['overlap_seconds'] == 60
    assert second.details['original_seconds'] == second.details['eligible_seconds'] == 3600
    assert second.details['scored_seconds'] == 3540


def test_varios_buracos_e_cobertura_total(setup):
    c = dict(BALANCED, XP_FIRST=0)
    sync(setup, [play(1,60,TS-500), play(2,60,TS-300), play(3,60,TS-100)], c)
    assert sync(setup, [play(4,600,TS-600,percent_complete=100)], c) == 10
    fourth = E.query.filter_by(event_type='play', completed=False).order_by(E.id.desc()).first()
    assert fourth.watch_seconds == 420 and len(fourth.details['spans']) == 4
    assert sync(setup, [play(5,600,TS-600,percent_complete=100)], c) == 10
    assert E.query.filter_by(reason='overlap').one().total_units == 0


@pytest.mark.parametrize('mode', ['estimated','disabled','no_overlap'])
def test_so_deduz_quando_medido_e_protegido(setup, mode):
    c = dict(BALANCED, XP_FIRST=0, XP_PROTECT=mode!='disabled', XP_OVERLAP=mode!='no_overlap')
    assert sync(setup, [play(),play(2,estimated=mode=='estimated')], c) == 2


def test_intervalos_com_pausa_e_fracao(setup):
    c = dict(BALANCED, XP_FIRST=0)
    rows = [play(1,30,TS-30), play(2,60,TS-90,started=TS-90,stopped=TS,paused_counter=30)]
    assert sync(setup, rows, c) == 1
    assert sum(e.watch_seconds for e in E.query.all()) == 90
    assert maintenance.recalculate('2')['after'] == 1
    assert sync(setup, [play(3,30,TS-60)], c) == 1
    assert E.query.filter_by(reason='overlap').one().details['overlap_seconds'] == 30


def test_sobreposicao_em_paginas_e_lotes(setup):
    c = dict(BALANCED, XP_FIRST=0, XP_DAILY=0)
    rows = [play(i,60,TS-36000+60*i) for i in range(1,501)] + [play(501,90,TS-36000+60*500+30)]
    assert sync(setup, rows, c) == 501
    assert E.query.order_by(E.id.desc()).first().details['overlap_seconds'] == 30


def test_sobreposicao_entre_dias_e_temporadas(setup, monkeypatch):
    from datetime import datetime, timezone
    from tests.test_xp_closing import MONTHLY, clock
    from app.services.xp import seasons
    monkeypatch.setenv('TZ', 'UTC')
    end = datetime(2026,11,1)
    t = int(end.replace(tzinfo=timezone.utc).timestamp())
    c = dict(BALANCED, **MONTHLY, XP_FIRST=0)
    clock(monkeypatch, end-timedelta(seconds=1))
    seasons.reset(c)
    clock(monkeypatch, end+timedelta(hours=1))
    assert sync(setup, [play(1,120,t-60), play(2,120,t)], c) == 1
    assert profile().lifetime_xp == 3


@pytest.mark.parametrize('overlap,complete', [(60,True), (61,False)])
def test_conclusao_proporcional_no_limiar(setup,overlap,complete):
    c = dict(BALANCED, XP_FIRST=0)
    sync(setup,[play(1,overlap,TS-600)],c)
    sync(setup,[play(2,600,TS-600,percent_complete=100)],c)
    last = E.query.order_by(E.id.desc()).first()
    assert last.watch_seconds == 600-overlap
    assert last.completed is complete
    assert last.bonus_units == (30*UNIT if complete else 0)
    assert profile().xp == (40 if complete else 10)


def test_colecao_sem_bonus_de_episodio_nao_impede_futura_conclusao(setup,monkeypatch):
    monkeypatch.setattr(collections,'catalog',lambda *args: lambda key: dict(episodes=[('film','s')],ended=True))
    ep = dict(play(at=TS-3600,percent_complete=100), media_type='episode', grandparent_rating_key='9')
    assert sync(setup,[ep],dict(BALANCED,XP_EPISODE=0)) == 411
    assert sync(setup,[dict(ep,row_id=2,date=TS-60)],BALANCED) == 422
    assert E.query.order_by(E.id.desc()).first().details['components'] == dict(base_xp=UNIT,completion_bonus=10*UNIT)
