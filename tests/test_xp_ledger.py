"""Banco real isolado, relógio controlado e fontes simuladas."""
import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app import extensions
from app.models import UserProfile, XPAccount, XPEvent, XPSeason, XPResult, Task, Notification
from app.services.tautulli.stats_handler import StatsHandler, get_level_info, extended_levels
from app.services.xp import ledger, seasons, maintenance, notices, closing, UNIT
from app.services.xp.rules import score
from app.xp_settings import validate
from tests.test_users_api_authorization import _autenticar

NOW = datetime(2026, 10, 7, 12)
TS = int(NOW.replace(tzinfo=timezone.utc).timestamp())
pytestmark = pytest.mark.integration


def play(n=1, duration=60, at=TS-60, **kw):
    return dict(row_id=n, duration=duration, date=at, rating_key='film', title='Duna',
                media_type='movie', **kw)


class History:
    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls = []

    def get_history(self, **params):
        self.calls.append(params)
        start = params['start']
        return {'data': self.rows[start:start+params['length']], 'recordsFiltered': len(self.rows)}


@pytest.fixture()
def setup(config_file, data_manager, monkeypatch):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', ADMIN_USER='dono')
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW)
    monkeypatch.setattr(seasons, 'agora_utc', lambda: NOW)
    monkeypatch.setattr(maintenance, 'agora_utc', lambda: NOW)
    monkeypatch.setattr('app.blueprints.api.xp.agora_utc', lambda: NOW)
    extensions.cache.clear()
    yield data_manager
    extensions.cache.clear()


def sync(dm, rows, config=None, uid='2'):
    return ledger.sync(rows if hasattr(rows, 'get_history') else History(rows), dm, uid, 'ana'+uid, config or {})


def profile():
    return extensions.db.session.get(UserProfile, '2')


@pytest.mark.parametrize('rate', [1, 0.1, 0.125, 1.5, 0.000001])
def test_fracoes_entre_execucoes(setup, rate, monkeypatch):
    c = dict(XP_PER_MINUTE_WATCHED=rate)
    sync(setup, [play(1,30)], c)
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW+timedelta(minutes=1))
    a = sync(setup, [play(1,30), play(2,30)], c)
    b = sync(setup, [play()], c, uid='3')
    assert a == b == int(rate)
    first, second = XPAccount.query.order_by(XPAccount.media_user_id).all()
    assert first.remainder == second.remainder == first.lifetime_remainder == second.lifetime_remainder
    assert first.remainder + a*UNIT == round(rate*UNIT)
    assert XPEvent.query.count() == 3


def test_mais_de_dez_mil_e_lotes(setup):
    api = History(play(i) for i in range(1,10004))
    assert sync(setup, api) == 10003
    assert len(api.calls) == 21
    assert all(p['length'] == 500 and p['grouping'] == 0 for p in api.calls)
    assert api.calls[-1]['start'] == 10000
    assert XPEvent.query.count() == 10003


@pytest.mark.parametrize('problem', ['invalid', 'partial', 'exception', 'repeat', 'changed', 'malformed'])
def test_pagina_insegura_nao_avanca(setup, problem):
    setup.set_user_profile('2', dict(username='ana', xp_last_sync_at=TS-3600, xp=5, lifetime_xp=9))
    batch = [play(i) for i in range(1,501)]
    api = History()
    api.get_history = Mock(side_effect=[dict(data=batch, recordsFiltered=1000), {
        'invalid': None, 'partial': dict(data=[], recordsFiltered=1000),
        'exception': TimeoutError(), 'repeat': dict(data=batch, recordsFiltered=1000),
        'changed': dict(data=batch, recordsFiltered=999),
        'malformed': dict(data=[{}]*500, recordsFiltered=1000)}[problem]])
    assert StatsHandler(api, setup).sync_user_xp('2','ana') is None
    assert profile().xp_last_sync_at == TS-3600
    assert (profile().xp, profile().lifetime_xp) == (5,9)
    assert not XPEvent.query.filter_by(event_type='play').count()


def test_atraso_mesmo_segundo_e_mudanca_de_regra(setup, monkeypatch):
    assert sync(setup, [play()]) == 1
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW+timedelta(hours=1))
    api = History([play(), play(2), play(3, at=TS-3600)])
    assert sync(setup, api, dict(XP_PER_MINUTE_WATCHED=3)) == 7
    assert api.calls[0]['after'] == '2026-10-04'
    assert XPEvent.query.count() == 3
    assert maintenance.recalculate('2')['after'] == 7


def test_sobreposicao_repeticao_legitima_limite_e_pausa(setup):
    c = dict(XP_PROTECT=True, XP_MINUTES=1, XP_DAILY=25)
    assert sync(setup, [play(1,120,TS-600,percent_complete=99,paused_counter=30),
                        play(2,60,TS-580), play(3,600,TS-400,percent_complete=100)], c) == 25
    first, overlap, repeat = XPEvent.query.order_by(XPEvent.occurred_at).all()
    assert first.watch_seconds == 120 and first.bonus_units == 20*UNIT
    assert overlap.reason == 'overlap' and overlap.details['flag']
    assert repeat.details['repeat'] and repeat.details['limit']
    assert repeat.bonus_units == 0 and repeat.base_units == 3*UNIT


@pytest.mark.parametrize('media,seconds,bonus', [('movie',800,30),('episode',800,5),('episode',900,10)])
def test_bonus_por_tipo(media, seconds, bonus):
    event = dict(duration=seconds, media_type=media, runtime=seconds, percent_complete=90)
    assert score(event, dict(XP_BALANCED=True))[3] == bonus*UNIT
    assert score(dict(event,estimated=True), dict(XP_BALANCED=True))[3] == 0


def test_eventos_concorrentes_e_notificacao_depois_do_commit(setup, app, monkeypatch):
    sync(setup, [])
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW+timedelta(minutes=1))
    barrier = Barrier(2)

    class Parallel(History):
        def get_history(self, **kw):
            barrier.wait(timeout=10)
            return super().get_history(**kw)

    def worker():
        with app.app_context():
            return sync(setup, Parallel([play(duration=1500*60)]))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(lambda _: worker(), range(2))) == [1500,1500]
    extensions.db.session.expire_all()
    assert XPEvent.query.count() == 1 and profile().lifetime_xp == 1500
    assert Task.query.filter_by(name='xp_notice').count() == 1
    assert Notification.query.count() == 0
    notices.deliver()
    notices.deliver()
    assert Notification.query.count() == 1


def test_rollback_depois_de_inserir_lote(setup, monkeypatch):
    setup.set_user_profile('2', dict(username='ana'))
    def crash(*args, **kwargs):
        raise RuntimeError
    monkeypatch.setattr(ledger.Rules, 'evaluate', crash)
    with pytest.raises(RuntimeError):
        sync(setup, [play()])
    assert profile().xp_last_sync_at is None and XPEvent.query.count() == 0
    assert not XPAccount.query.count()


def test_cache_e_niveis(setup, monkeypatch):
    deleted = Mock()
    monkeypatch.setattr(extensions.cache, 'delete_memoized', deleted)
    assert sync(setup, [play(duration=30000)]) == 500
    assert deleted.call_count >= 2
    assert not XPSeason.query.count()
    assert get_level_info(500, extended_levels())['level_number'] == 2
    assert get_level_info(250000, extended_levels())['is_max_level']


def test_recupera_viradas_e_atraso_sem_apagar_vitalicio(setup, monkeypatch):
    c = dict(XP_RESET_ENABLED=True, XP_RESET_MONTHS=list(range(1,13)))
    before = datetime(2026,8,10)
    monkeypatch.setattr(ledger,'agora_utc',lambda: before)
    old = int(before.replace(tzinfo=timezone.utc).timestamp())
    sync(setup, [play(at=old)], c)
    monkeypatch.setattr(ledger,'agora_utc',lambda: NOW)
    assert sync(setup, [play(at=old), play(2,at=old+60),play(3,120)], c) == 2
    assert profile().lifetime_xp == 4
    assert XPSeason.query.filter_by(status='closing').count() == 2
    assert XPResult.query.count() == 0
    closing.process(c, lambda uid, name: sync(setup, [play(at=old), play(2,at=old+60)], c, uid))
    assert XPSeason.query.filter_by(status='closed').count() == 2
    assert XPResult.query.one().units == 2*UNIT
    assert not seasons.reset(c)['reset']
    assert maintenance.recalculate('2')['season'] == 2
    assert seasons.reset(c, True, seasons.current().id)['reset']
    assert profile().xp == 0 and profile().lifetime_xp == 4


def test_meia_noite_local(setup, monkeypatch):
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    c = dict(XP_RESET_ENABLED=True, XP_RESET_MONTHS=[10])
    utc = int(datetime(2026,10,1,3,tzinfo=timezone.utc).timestamp())
    assert sync(setup, [play(1,at=utc-1), play(2,at=utc)], c) == 1
    assert profile().lifetime_xp == 2
    assert seasons.current().start_date == datetime(2026,10,1,3)


def test_ajuste_repetido_e_recalculo(setup):
    setup.set_user_profile('2', dict(username='ana',xp=8,lifetime_xp=500))
    assert maintenance.adjust('2', -10, 'Correção', 'id', {})
    assert not maintenance.adjust('2', -10, 'Correção', 'id', {})
    assert (profile().xp, profile().lifetime_xp) == (0,490)
    assert maintenance.recalculate('2', False)['after'] == 490
    assert XPEvent.query.filter_by(event_type='opening').one().total_units == 500*UNIT


def test_permissoes_e_ranking(setup,client):
    for uid in ('2','3','4'):
        setup.set_user_profile(uid, dict(username='nome'+uid,lifetime_xp=int(uid)*10,hide_from_leaderboard=uid=='4'))
    _autenticar(client,2,'user')
    assert client.get('/api/xp/events?user=3').status_code == 403
    assert client.get('/api/xp/events.csv').status_code == 403
    assert client.post('/api/xp/maintenance',json={'action':'adjust','confirm':True}).status_code == 403
    assert client.get('/api/xp/events').json['rows'] == []
    assert client.get('/api/xp/progress').json['level']['xp'] == 20
    board = client.get('/api/xp/ranking').json['rows']
    assert [r['name'] for r in board] == ['nome3','nome2']
    assert board[1]['mine'] and board[1]['position'] == 2
    assert all('id' not in r and 'email' not in r for r in board)


def test_api_admin_e_csv(setup,client):
    _autenticar(client,1,'admin')
    sync(setup,[play()])
    body = dict(action='adjust',confirm=True,user='2',amount=10,token=str(uuid.uuid4()))
    assert client.post('/api/xp/maintenance',json=body).status_code == 400
    assert client.post('/api/xp/maintenance',json=dict(body,reason='=teste')).status_code == 200
    assert profile().lifetime_xp == 11
    assert b"'=teste" in client.get('/api/xp/events.csv?user=2').data
    assert client.post('/api/xp/maintenance',json=dict(action='preview',confirm=True,user='2')).status_code == 202
    maintenance.run_task()
    result = client.get('/api/xp/maintenance').json
    assert result['task']['result']['after'] == 11


def test_missoes_nao_geram_ciclos(setup, monkeypatch):
    c = dict(XP_MISSIONS=True)
    rows = [play(duration=1800,percent_complete=100)]
    assert sync(setup, rows, c) == 90
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW+timedelta(minutes=1))
    assert sync(setup, rows+[play(2)], c) == 91
    assert XPEvent.query.filter_by(event_type='mission').count() == 2


def test_sequencia_de_sete_dias(setup):
    rows = [play(i,300,TS-86400*i) for i in range(7)]
    assert sync(setup,rows,dict(XP_MISSIONS=True)) == 185
    assert XPEvent.query.filter_by(event_type='streak').count() == 1


def test_plex_e_troca_de_fonte(setup,monkeypatch):
    from tests.test_plex_estatisticas import _fonte, _filme
    api, _server = _fonte(entradas=[_filme()])
    assert sync(setup,api,uid='77') == 170
    assert XPEvent.query.one().estimated
    monkeypatch.setattr(ledger,'agora_utc',lambda:NOW+timedelta(minutes=2))
    assert sync(setup,[play(at=1700000000),play(2,at=TS+30)],uid='77') == 171


@pytest.mark.parametrize('plugin',[True,False])
def test_fontes_jellyfin(setup,plugin):
    from tests.test_jellyfin_estatisticas import _fonte, _item, GUID, QUANDO
    item = _item(UserData={'LastPlayedDate':'2026-09-12T20:23:28Z','Played':True})
    rows = [[QUANDO,GUID,'item-1','Movie','Duna','web','PC',600]] if plugin else None
    api, _backend = _fonte([item], rows, {GUID:[item]})
    assert sync(setup,api,uid=GUID) == (10 if plugin else 170)
    assert XPEvent.query.one().estimated != plugin


@pytest.mark.parametrize('data', [
    dict(XP_LEVEL_TABLE=[dict(threshold=1,name='a')]),
    dict(XP_LEVEL_TABLE=[dict(threshold=0,name='a'),dict(threshold=0,name='b')]),
    dict(XP_SEASON_LEVEL_TABLE=[dict(threshold=0,name=' ')]),
    dict(XP_SEASON_LEVEL_TABLE=[dict(threshold=0,name='<img>')]),
    dict(XP_DAILY=-1),dict(XP_SYNC_HOURS=0),dict(XP_PER_MINUTE_WATCHED=float('inf')),
    dict(XP_TEMPLATE_LEVEL='{username.__class__}'),dict(XP_SOURCE='invalida')])
def test_configuracao_invalida(data):
    with pytest.raises(ValueError):
        validate(data,{})


def test_migracao_real_legado_e_instalacao_existente(tmp_path):
    code = """
from app import create_app
from app.extensions import db
from app.config import load_or_create_config, save_app_config
from app.models import XPAccount, XPEvent, UserProfile, Notification
from app.services.xp import seasons, maintenance, UNIT
from flask_migrate import upgrade
from sqlalchemy import text
with create_app().app_context():
    upgrade(revision='71a4c92bc058')
    c = load_or_create_config()
    custom = [dict(name='Personalizado', icon='A', threshold=0)]
    c.update(XP_RESET_ENABLED=True, XP_RESET_MONTHS=[1,7], XP_LEVEL_TABLE=custom,
             XP_PER_MINUTE_WATCHED=0.25, XP_LAST_RESET_PERIOD='2025-07')
    save_app_config(c)
    db.session.add_all([UserProfile(media_user_id='1', username='sem'),
                        UserProfile(media_user_id='2', username='com', xp=65, lifetime_xp=1234,
                                    xp_last_sync_at=1700000000.5),
                        UserProfile(media_user_id='3', username='sem marcador', xp=5, lifetime_xp=80)])
    db.session.commit()
    upgrade()
    p = db.session.get(UserProfile, '2')
    assert (p.xp, p.lifetime_xp, p.xp_last_sync_at) == (65,1234,1700000000.5)
    assert XPEvent.query.count() == 2 and not Notification.query.count()
    assert XPEvent.query.filter_by(media_user_id='2').one().total_units == 1234*UNIT
    assert db.session.get(XPAccount, '3').cutoff > 0
    assert not db.session.get(XPAccount,'1')
    c = load_or_create_config()
    assert c['XP_LEVEL_TABLE'] == custom and c['XP_PER_MINUTE_WATCHED'] == 0.25
    assert c['XP_LAST_RESET_PERIOD'] == '2025-07'
    seasons.reset(c)
    assert maintenance.recalculate('2',False)['season'] == 65
    assert db.session.get(UserProfile,'2').lifetime_xp == 1234
    assert not db.session.execute(text('PRAGMA foreign_key_check')).all()
"""
    subprocess.run([sys.executable, '-c', code], check=True, timeout=100, env={
        'PATH':os.environ['PATH'], 'TZ':'UTC', 'HOME':str(tmp_path),
        'PAINEL_PLEX_CONFIG_DIR':str(tmp_path)})


def test_configuracoes_persistem(setup, client):
    _autenticar(client,1,'admin')
    custom = [dict(threshold=0,name='Nível A',icon='⭐')]
    data = dict(XP_SEASON_LEVEL_TABLE=custom, XP_BALANCED=True, XP_MISSIONS=True,
                XP_MINUTES=8, XP_SEASON_CLOSING_GRACE_HOURS=36, XP_SOURCE='plex', XP_NOTIFY_MISSION_PUSH=True,
                XP_GOAL_W_MOVIE=4, XP_PER_MINUTE_WATCHED=0.125)
    assert client.post('/api/system/settings',json=data).status_code == 200
    saved = client.get('/api/system/settings').json
    assert all(saved[k] == v for k,v in data.items())
    assert client.post('/api/system/settings',json=dict(XP_MINUTES=10,XP_DAILY=-5)).status_code == 400
    assert client.get('/api/system/settings').json['XP_MINUTES'] == 8


def test_rollback_apos_primeiro_bloco(setup):
    setup.set_user_profile('2',dict(username='ana'))
    rows = [play(i,at=TS-600) for i in range(1,401)] + [play(401,at=TS+1)]
    with pytest.raises(ValueError):
        sync(setup,rows)
    assert XPEvent.query.count() == 0 and profile().lifetime_xp == 0
    assert profile().xp_last_sync_at is None


def test_ajuste_e_limite_diario_com_missoes(setup):
    c = dict(XP_MISSIONS=True,XP_PROTECT=True,XP_DAILY=40,XP_DAILY_BONUS=10)
    assert sync(setup,[play(duration=1800)],c) == 40
    assert sync(setup,[play(2,300,TS-6000)],c) == 40


def test_serie_exige_catalogo_completo(setup,monkeypatch):
    from app.services.xp import collections
    c = dict(XP_BALANCED=True,XP_FIRST=0,XP_SEASON_BONUS=100,XP_SERIES=300)
    monkeypatch.setattr(collections,'catalog',lambda *a: lambda key:
        dict(episodes=[('1','s'),('2','s')],ended=True))
    def episode(i):
        return dict(play(i,percent_complete=100),rating_key=str(i),media_type='episode',
                    grandparent_rating_key='99')
    assert sync(setup,[episode(1)],c) == 11
    assert sync(setup,[episode(2)],c) == 422
    assert sync(setup,[dict(episode(2),row_id=3)],c) == 433


def test_historia_encerrada_e_desempate(setup, client):
    c = dict(XP_RESET_ENABLED=True, XP_RESET_MONTHS=[1,7], XP_SEASON_CLOSING_GRACE_HOURS=0)
    for uid in ['3','2']:
        sync(setup,[play()],c,uid=uid)
    season_id = seasons.current().id
    assert seasons.reset(c,True,season_id)['reset']
    with pytest.raises(ValueError):
        seasons.reset(c,True,season_id)
    _autenticar(client,2,'user')
    assert client.get('/api/xp/seasons').json['rows'] == []
    closing.process(c, lambda uid, name: sync(setup,[play()],c,uid))
    assert client.get('/api/xp/seasons').json['rows'][0]['participants'] == 2
    assert client.get('/api/xp/ranking?season='+str(season_id)).json['rows'][0]['mine']


def test_exclusoes_e_conteudo_curto(setup):
    c = dict(XP_PROTECT=True, XP_MINUTES=5, XP_SKIP_LIBRARIES='Trailers')
    assert sync(setup,[play(1,120,runtime=120,library_name='Filmes'),play(2,120,library_name='Filmes'),
                       play(3,600,library_name='Trailers')],c) == 2
    assert {e.reason for e in XPEvent.query.filter_by(event_type='ignored')} == {'library','minimum'}


def test_paginacao_sem_total_e_eventos_iguais(setup, client):
    class NoTotal(History):
        def get_history(self,**kw):
            return {'data':super().get_history(**kw)['data']}
    api = NoTotal([play(i) for i in range(1,502)])
    assert sync(setup,api) == 501
    assert sync(setup,api) == 501
    _autenticar(client,2,'user')
    events = client.get('/api/xp/events?page=21&type=play&start=2026-10-07&end=2026-10-07').json
    assert len(events['rows']) == 1 and not events['more']
    assert events['summary'] == {'day':501,'week':501,'month':501}
    assert client.get('/api/xp/ranking?period=week').json['rows'][0]['xp'] == 501


def test_visitas_enfileiram_uma_consulta_em_segundo_plano(setup,app,monkeypatch):
    api = History([play()])
    handler = StatsHandler(api, setup)
    monkeypatch.setattr(extensions.stats_manager, 'stats', handler)
    with app.test_request_context('/statistics'):
        maintenance.request_sync('2','ana')
        maintenance.request_sync('2','ana')
    assert not api.calls and Task.query.filter_by(name='xp_view').count() == 1
    maintenance.run_task()
    assert profile().lifetime_xp == 1 and len(api.calls) == 1


def test_falha_ao_detectar_plugin_nao_troca_a_fonte(setup, monkeypatch):
    from tests.test_jellyfin_estatisticas import _fonte, GUID
    api, backend = _fonte()
    monkeypatch.setattr(backend.conn.api,'get',Mock(side_effect=RuntimeError))
    with pytest.raises(ValueError):
        sync(setup,api,uid=GUID)
    assert not XPEvent.query.count()


def test_ajuste_previo_nao_impede_primeira_importacao(setup):
    setup.set_user_profile('2', dict(username='ana'))
    maintenance.adjust('2', 5, 'Saldo de boas-vindas', uuid.uuid4().hex, {})
    api = History([play(at=TS-864000)])
    assert sync(setup, api) == 6
    assert 'after' not in api.calls[0]
    assert maintenance.recalculate('2')['after'] == 6


def test_jellyfin_dois_registros_nativos_no_mesmo_instante(setup):
    from tests.test_jellyfin_estatisticas import _fonte, _item, GUID, QUANDO
    rows = [[QUANDO,GUID,'item-1','Movie','Duna','web','PC',60,i] for i in [7,8]]
    api, _backend = _fonte([_item()], rows, {})
    assert sync(setup,api,uid=GUID) == 2
    assert sync(setup,api,uid=GUID) == 2


def test_avisos_externos_uma_vez_apos_commit(setup, monkeypatch):
    setup.set_user_profile('2', dict(username='ana', telegram_user='test-chat', phone_number='12025550123'))
    config = dict(TELEGRAM_ENABLED=True, WHATSAPP_ENABLED=True, PUSH_ENABLED=True,
                  XP_NOTIFY_ADJUST_TELEGRAM=True, XP_NOTIFY_ADJUST_WHATSAPP=True, XP_NOTIFY_ADJUST_PUSH=True,
                  XP_TEMPLATE_ADJUST='{username} {xp_reward} {lifetime_xp}')
    monkeypatch.setattr(notices, 'load_or_create_config', lambda: config)
    notifier, push = Mock(), Mock()
    monkeypatch.setattr(extensions, 'notifier_manager', notifier)
    monkeypatch.setattr(extensions, 'push_manager', push)
    token = uuid.uuid4().hex
    for _ in range(2):
        maintenance.adjust('2', 5, 'Teste', token, config)
    assert not notifier.mock_calls and not push.mock_calls
    notices.deliver()
    notices.deliver()
    assert notifier._send_telegram_notification.call_count == notifier._send_whatsapp_notification.call_count == 1
    assert push.enviar.call_count == 1 and push.enviar.call_args.args == ('2', 'XP', 'ana 5 5')
    assert Notification.query.count() == 0


@pytest.mark.parametrize('state', ['playing', 'paused', 'buffering'])
def test_tautulli_mistura_concluida_e_ativa(setup, state):
    api = History([play(duration=3600), dict(row_id=2, started=TS-10, state=state)])
    assert sync(setup, api) == 60
    assert api.calls[0]['include_activity'] == 0
    assert XPEvent.query.one().event_type == 'play'
    api.rows[1] = play(2)
    assert sync(setup, api) == sync(setup, api) == 61
    assert XPEvent.query.count() == 2


def test_tautulli_pagina_so_ativas_e_paginacao_bruta(setup):
    rows = [play(i, state='playing') for i in range(1, 501)]
    assert sync(setup, rows) == 0
    assert XPEvent.query.count() == 0
    api = History(rows + [play(501)])
    assert sync(setup, api) == 1
    assert [p['start'] for p in api.calls] == [0, 500]
    assert XPEvent.query.count() == 1
    with pytest.raises(ValueError):
        sync(setup, [play(502), dict(state='playing')])
    assert XPEvent.query.count() == 1


def test_tautulli_sessao_oculta_mais_longa_que_janela(setup, monkeypatch):
    class Source(History):
        def xp_activity(self):
            return {'sessions': self.active}

    api = Source()
    api.active = [dict(user_id=2, started=str(TS-60)), dict(user_id=3, started=1)]
    assert sync(setup, api) == 0
    assert profile().xp_last_sync_at == TS-60
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW + timedelta(days=7))
    api.active = []
    api.rows = [play(duration=3600)]
    assert sync(setup, api) == 60
    assert api.calls[-1]['after'] == '2026-10-04'
    assert sync(setup, api) == 60
    assert XPEvent.query.count() == 1


def test_plex_item_removido_nao_bloqueia_substituto(setup, client):
    from tests.test_plex_estatisticas import _fonte, _filme
    api, servidor = _fonte([_filme(historyKey='21', viewedAt=TS-60),
                            _filme(historyKey='20', ratingKey='99', viewedAt=TS-90)])
    assert sync(setup, api, uid='77') == 170
    removido = XPEvent.query.filter_by(reason='removed').one()
    assert not removido.completed and removido.total_units == removido.watch_seconds == 0
    assert sync(setup, api, uid='77') == 170
    _autenticar(client, 1, 'admin')
    assert 'removido' in client.get('/api/xp/events?user=77&type=ignored').json['rows'][0]['reason']
    servidor.entradas.append(_filme(historyKey='19', ratingKey='899'))
    servidor.pedidos.clear()
    assert sync(setup, api, uid='77') == 170
    assert all('899' not in url for url in servidor.pedidos)
    assert XPEvent.query.count() == 2


def test_plex_pagina_removida_nao_esconde_seguinte(setup):
    from tests.test_plex_estatisticas import _fonte, _filme
    api, servidor = _fonte([_filme(ratingKey='999', historyKey=str(i)) for i in range(1,501)]
                           + [_filme(historyKey='501')])
    assert sync(setup, api, uid='77') == 170
    assert XPEvent.query.filter_by(reason='removed').count() == 500
    assert XPEvent.query.filter_by(event_type='play').count() == 1


@pytest.mark.parametrize('falha', ['timeout', 'http', 'truncada', 'duracao'])
def test_plex_metadados_temporarios_preservam_marcador(setup, falha, monkeypatch):
    from tests.test_plex_estatisticas import _fonte, _filme
    from xml.etree import ElementTree
    api, servidor = _fonte([_filme(viewedAt=TS-10)])
    setup.set_user_profile('77', dict(username='ana', xp_last_sync_at=TS-60))
    original = servidor.query

    def interromper(url, **kwargs):
        if url.startswith('/library/metadata/'):
            if falha == 'truncada':
                return ElementTree.fromstring('<MediaContainer size="1"/>')
            if falha == 'duracao':
                return ElementTree.fromstring('<MediaContainer><Video ratingKey="10"/></MediaContainer>')
            raise TimeoutError() if falha == 'timeout' else RuntimeError('503')
        return original(url, **kwargs)

    monkeypatch.setattr(servidor, 'query', interromper)
    with pytest.raises((RuntimeError, TimeoutError, ValueError)):
        sync(setup, api, uid='77')
    assert UserProfile.query.one().xp_last_sync_at == TS-60 and not XPEvent.query.count()
    monkeypatch.setattr(servidor, 'query', original)
    assert sync(setup, api, uid='77') == sync(setup, api, uid='77') == 170


def test_plex_404_em_bloco_isola_apenas_o_item_removido(setup, monkeypatch):
    from plexapi.exceptions import NotFound
    from tests.test_plex_estatisticas import _fonte, _filme
    api, servidor = _fonte([_filme(), _filme(ratingKey='99')])
    original = servidor.query

    def consulta(url, **kwargs):
        if url.startswith('/library/metadata/') and '99' in url:
            raise NotFound('removido')
        return original(url, **kwargs)

    monkeypatch.setattr(servidor, 'query', consulta)
    assert sync(setup, api, uid='77') == 170
    assert XPEvent.query.filter_by(reason='removed').one().rating_key == '99'
