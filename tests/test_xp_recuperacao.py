"""Períodos de missões independentes da janela de reconsulta da fonte."""
import json
from datetime import timedelta
from collections import Counter
from unittest.mock import Mock

import pytest
from app.config import load_or_create_config
from app.extensions import db
from app.models import Task, XPAccount, XPEvent as E, XPResult
from app.services.xp import UNIT, closing, maintenance, mission_rules, missions, seasons
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import setup, sync, NOW, TS, play, profile
from tests.test_xp_closing import MANUAL, clock

pytestmark = pytest.mark.integration
DAY = 86400
BASE = dict(XP_MISSIONS=True, XP_LOOKBACK_HOURS=1, XP_MISSIONS_SINCE=TS-90*DAY)


def codes():
    return Counter(e.details['code'] for e in E.query.filter(E.event_type.in_(['mission','streak'])))


@pytest.mark.parametrize('days', [3,7,30])
def test_retomada_por_periodo_sem_spam(setup,monkeypatch,days):
    c = dict(BASE, XP_NOTIFY_MISSION_INTERNAL=True, XP_NOTIFY_STREAK_INTERNAL=True)
    clock(monkeypatch, NOW-timedelta(days=days+1))
    sync(setup, [], c)
    clock(monkeypatch,NOW)
    rows = [play(i,1800,TS-i*DAY,percent_complete=100) for i in range(1,days+1)]
    value = sync(setup,rows,c)
    assert value == sync(setup,rows,c)
    assert codes()['D_TIME'] == codes()['D_MOVIE'] == days
    # A janela de três dias começa no domingo e termina na terça-feira.
    assert codes()['W_TIME'] == codes()['W_MOVIE'] == {3:0, 7:1, 30:4}[days]
    assert codes()['STREAK_SHORT'] == int(days>=7)
    assert codes()['STREAK_LONG'] == codes()['M_MOVIE'] == codes()['M_DAYS'] == int(days>=30)
    notices = [json.loads(t.payload)['kind'] for t in Task.query.filter_by(name='xp_notice')]
    assert notices == (['LEVEL'] if days >= 7 else [])
    assert XPAccount.query.one().missions_through == NOW
    assert maintenance.recalculate('2')['after'] == value


def change(c, at, **values):
    new = c | values
    mission_rules.record(c,new,at)
    return new


def test_ativacao_intervalo_desligado_e_novas_regras(setup):
    c = change({},TS-6*DAY,XP_MISSIONS=True,XP_REWARD_D_TIME=8)
    c = change(c,TS-4*DAY,XP_MISSIONS=False)
    c = change(c,TS-2*DAY,XP_MISSIONS=True,XP_REWARD_D_TIME=21)
    rows = [play(i,1800,TS-i*DAY) for i in range(1,8)]
    sync(setup, rows, c)
    awards = [e for e in E.query.order_by(E.occurred_at) if (e.details or {}).get('code') == 'D_TIME']
    assert [e.total_units//UNIT for e in awards] == [8,8,21,21]
    assert len({e.rule_version for e in awards}) == 2
    assert not codes()['STREAK_SHORT']
    assert all(e.details['components']['mission_bonus']==e.total_units for e in awards)


def test_mudanca_no_meio_da_semana_nao_altera_meta_ou_paga_duas_vezes(setup):
    c = change(BASE, TS-DAY, XP_GOAL_W_TIME=30, XP_REWARD_W_TIME=800)
    sync(setup,[play(1,1800,TS-2*DAY),play(2,1800,TS-DAY)],c)
    assert not codes()['W_TIME']
    sync(setup,[play(3,1800)],c)
    c = change(c,TS-10,XP_REWARD_W_TIME=900)
    sync(setup,[play(4,1800,TS-1)],c)
    rewards = [e for e in E.query.all() if (e.details or {}).get('code')=='W_TIME']
    assert len(rewards)==1 and rewards[0].total_units==100*UNIT


def test_falha_e_reprocessamento_do_extrato_pendente(setup,monkeypatch):
    clock(monkeypatch,NOW-timedelta(days=5))
    sync(setup, [], BASE)
    clock(monkeypatch,NOW)
    rows = [play(1,1800,TS-3*DAY)]
    with monkeypatch.context() as patch:
        patch.setattr(missions, 'season_at', Mock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            sync(setup,rows,BASE)
    assert XPAccount.query.one().missions_through == NOW-timedelta(days=5)
    assert not E.query.count()
    assert sync(setup,rows,BASE)==45
    assert sync(setup,rows,BASE)==45


def test_evento_legado_marcado_como_elegivel_sem_premio(setup):
    sync(setup,[play(1,1800,TS-8*DAY)],{})
    E.query.one().details = {'missions': True}
    db.session.commit()
    assert sync(setup,[],BASE)==45
    assert sync(setup,[],BASE)==45


def test_sequencia_com_dia_ausente_recuperado_e_interrupcao(setup):
    rows = [play(i,300,TS-i*DAY) for i in range(1,16) if i!=5]
    sync(setup,rows,BASE)
    assert codes()['STREAK_SHORT']==1
    sync(setup,[play(5,300,TS-5*DAY)],BASE)
    assert codes()['STREAK_SHORT']==1
    sync(setup,[play(i,300,TS-i*DAY) for i in range(18,25)],BASE)
    assert codes()['STREAK_SHORT']==2


def test_recuperacao_nao_altera_temporada_fechada(setup,monkeypatch):
    c = BASE | MANUAL
    sync(setup,[play(1,60,TS-7200)],c)
    sid = seasons.current().id
    seasons.reset(c,True,sid)
    closing.process(c,lambda uid,name:sync(setup,[],c))
    clock(monkeypatch,NOW+timedelta(days=9))
    sync(setup,[play(2,1800,TS-3600)],c)
    assert XPResult.query.one().units == UNIT
    assert profile().lifetime_xp==46 and profile().xp==0
    mission = E.query.filter_by(event_type='mission').one()
    assert mission.season_id==sid and not mission.season_units


def test_teto_anterior_e_recuperacao_em_varios_lotes(setup):
    c = dict(BASE,XP_PROTECT=True,XP_MINUTES=0,XP_DAILY=35,XP_OVERLAP=False)
    c = change(c,TS-DAY,XP_DAILY=100)
    rows = [play(i,3,TS-3*DAY+i*3) for i in range(1,601)]
    assert sync(setup, rows, c) == 35
    assert E.query.filter_by(event_type='mission').one().bonus_units==5*UNIT


def test_api_mantem_regras_somente_no_servidor(setup,client):
    _autenticar(client,1,'admin')
    uri='/api/system/settings'
    for changes in [dict(XP_MISSIONS=True),dict(XP_GOAL_D_TIME=15),dict(XP_MISSIONS=False)]:
        assert client.post(uri,json=changes).status_code==200
    assert 'XP_MISSION_HISTORY' not in client.get(uri).json
    history = load_or_create_config()['XP_MISSION_HISTORY']
    assert [x['rules']['XP_MISSIONS'] for x in history]==[True,True,False]
    assert [x['rules']['XP_GOAL_D_TIME'] for x in history]==[30,15,15]


def test_migracao_de_p1_exige_coluna_antes_do_agendador(tmp_path):
    from tests.test_arranque_migracoes import executar
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'd38e9c610fb2')
    executar(tmp_path, '-c', '''
from app import create_app, extensions, scheduler
from sqlalchemy import inspect
app = create_app()
with app.app_context():
    assert 'missions_through' not in {c['name'] for c in inspect(extensions.db.engine).get_columns('xp_accounts')}
    try:
        scheduler.setup_scheduler(app)
    except RuntimeError as exc:
        assert 'flask db upgrade' in str(exc)
    else:
        raise AssertionError('Agendador iniciado sem a coluna de missões')
    assert not extensions.scheduler.running
''')
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    import sqlite3
    with sqlite3.connect(tmp_path / 'app_data.db') as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == ('af51bcde6720',)
        assert 'missions_through' in {r[1] for r in conn.execute("PRAGMA table_info(xp_accounts)")}


def test_retomada_independe_de_uma_nova_reproducao(setup):
    sync(setup,[play(1,1800,TS-5*DAY)],{})
    E.query.one().details = {'missions': True}
    XPAccount.query.one().missions_through = NOW - timedelta(days=6)
    db.session.commit()
    assert sync(setup,[],BASE) == 45
    assert XPAccount.query.one().missions_through == NOW
    assert codes()['D_TIME']==1


def test_meia_noite_de_sao_paulo_separa_missoes(setup,monkeypatch):
    monkeypatch.setenv('TZ','America/Sao_Paulo')
    t = TS - 9*3600
    sync(setup,[play(1,1800,t-1),play(2,1800,t)],BASE)
    assert codes()['D_TIME'] == 2
    assert E.query.filter_by(event_type='mission').count()==2
