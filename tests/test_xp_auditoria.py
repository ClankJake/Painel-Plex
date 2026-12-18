"""Invariantes independentes dos campos de saldo e das respostas das fontes."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, func

from app.extensions import db
from app.models import XPAccount, XPEvent as E, XPSeason, XPResult, Task
from app.services.xp import UNIT, closing, maintenance, seasons
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_closing import MONTHLY, clock
from tests.test_xp_ledger import History, NOW, TS, play, profile, setup, sync

pytestmark = pytest.mark.integration


def conferir():
    db.session.expire_all()
    p = profile()
    a = db.session.get(XPAccount, '2')
    atual = db.session.scalar(select(XPSeason.id).where(XPSeason.active == 1))
    conta = E.media_user_id == '2'
    total = db.session.scalar(select(func.sum(E.total_units)).where(conta)) or 0
    parcial = db.session.scalar(select(func.sum(E.season_units)).where(conta, E.season_id == atual)) or 0
    assert p.lifetime_xp * UNIT + a.lifetime_remainder == total
    assert p.xp * UNIT + a.remainder == parcial
    assert 0 <= a.lifetime_remainder < UNIT and 0 <= a.remainder < UNIT
    return total, parcial


def test_leitura_em_voo_na_virada(setup, monkeypatch):
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    virada = datetime(2026, 11, 1, 3)
    ts = int(virada.replace(tzinfo=timezone.utc).timestamp())
    clock(monkeypatch, virada-timedelta(seconds=1))
    sync(setup, [play(1, 30, ts-120)], MONTHLY)
    antiga = seasons.current().id

    class Consulta(History):
        def get_history(self, **params):
            # Outra tarefa já abriu novembro enquanto a API de outubro respondia.
            clock(monkeypatch, virada)
            seasons.reset(MONTHLY)
            return super().get_history(**params)

    sync(setup, Consulta([play(2, 30, ts-60)]), MONTHLY)
    assert seasons.current().end_date == datetime(2026, 12, 1, 3)
    assert conferir() == (UNIT, 0)
    clock(monkeypatch, virada+timedelta(days=2))
    sync(setup, [play(3, 15, ts)], MONTHLY)
    assert conferir() == (UNIT*5//4, UNIT//4)
    assert closing.finalize(antiga, MONTHLY)
    assert XPResult.query.one().units == UNIT


@pytest.mark.parametrize('fonte', ['plex', 'jellyfin'])
def test_total_nativo_muda_entre_paginas(setup, fonte):
    if fonte == 'plex':
        from tests.test_plex_estatisticas import _fonte, _filme
        uid = '77'
        api, servidor = _fonte([_filme(historyKey=str(i)) for i in range(1, 502)])
        original = servidor._historico

        def resposta(chave, cabecalhos):
            tree = original(chave, cabecalhos)
            if int(cabecalhos['X-Plex-Container-Start']):
                tree.set('totalSize', '500')
                tree.set('size', '0')
                tree[:] = []
            return tree
        servidor._historico = resposta
    else:
        from tests.test_jellyfin_estatisticas import _fonte, _item, GUID
        uid = GUID
        api, servidor = _fonte()
        original = servidor.conn.api.get

        def resposta(path, params=None, **kw):
            if path != '/Items':
                return original(path, params, **kw)
            if params['StartIndex']:
                return dict(Items=[], TotalRecordCount=500)
            return dict(Items=[_item(str(i), UserData={'LastPlayedDate':'2026-09-12T20:23:28Z'})
                               for i in range(500)], TotalRecordCount=501)
        servidor.conn.api.get = resposta
    setup.set_user_profile(uid, dict(username='Ana', xp_last_sync_at=1))
    with pytest.raises(ValueError):
        sync(setup, api, uid=uid)
    assert E.query.count() == 0
    assert setup.get_user_profile(uid)['xp_last_sync_at'] == 1


def test_reinicio_ajustes_e_recalculos(setup, monkeypatch):
    setup.set_user_profile('2', dict(username='Ana', xp=1, lifetime_xp=20, xp_last_sync_at=TS-1000))
    c = dict(MONTHLY, XP_PER_MINUTE_WATCHED='0.125')
    sync(setup, [play(1, 20), play(2, 10)], c)
    assert conferir() == (20*UNIT+UNIT//16, UNIT+UNIT//16)
    for _ in range(2):
        maintenance.adjust('2', -2, 'Revisão', 'teste', c)
    assert conferir() == (18*UNIT+UNIT//16, 0)
    db.session.remove()
    sync(setup, [play(2, 10), play(3, 30, TS-240)], c)
    before = conferir()
    assert before == (18*UNIT+UNIT//8, UNIT//16)
    for preview in (True, False, False):
        maintenance.recalculate('2', preview)
        assert conferir() == before
    seasons.reset(c, True, seasons.current().id)
    assert conferir() == (before[0], 0)
    clock(monkeypatch, NOW+timedelta(days=2))
    sync(setup, [play(4, 60, TS+20), play(5, 60, TS-10)], c)
    maintenance.recalculate('2', False)
    assert conferir() == (before[0]+UNIT//4, UNIT//8)


def test_rota_antiga_de_fechamento_exige_mesma_origem(setup, client):
    _autenticar(client, 1, 'admin')
    for url in ('/api/xp/maintenance', '/api/system/xp/season/reset'):
        response = client.post(url, json=dict(action='close', expected=0, confirm=True),
                               headers={'Sec-Fetch-Site':'cross-site'})
        assert response.status_code == 403
    assert not Task.query.filter_by(name='xp').count()


def test_ajuste_fora_da_temporada_personalizada(setup):
    c = dict(XP_RESET_ENABLED=True, XP_SEASON_MODE='custom', XP_START='2026-11-01T00:00', XP_END='2026-12-01T00:00')
    sync(setup, [play()], c)
    assert conferir() == (UNIT, 0)
    maintenance.adjust('2', 1, 'Revisão', 'teste', c)
    assert conferir() == (2*UNIT, 0)


def test_fechamento_forcado_preserva_auditoria_sem_pendencia_ativa(setup, client):
    sync(setup, [play()], MONTHLY)
    sid = seasons.current().id
    seasons.reset(MONTHLY, True, sid)
    _autenticar(client, 1, 'admin')
    assert client.get('/api/xp/monitor').json['stats']['pending'] == 1
    assert closing.finalize(sid, MONTHLY, force=True, expected=1)
    assert client.get('/api/xp/monitor').json['stats']['pending'] == 0
    assert db.session.get(XPSeason, sid).forced_pending == 1


def test_erro_plugin_sem_resposta_no_log(setup, caplog):
    from tests.test_jellyfin_estatisticas import _fonte, GUID
    api, servidor = _fonte(plugin=[])
    servidor.conn.api.post = lambda *a, **kw: dict(message='SQL error token=segredo-simulado', results=[])
    setup.set_user_profile(GUID, dict(username='Ana', xp_last_sync_at=1))
    with pytest.raises(ValueError):
        sync(setup, api, uid=GUID)
    assert 'segredo-simulado' not in caplog.text
    assert setup.get_user_profile(GUID)['xp_last_sync_at'] == 1


def test_interrupcao_durante_gravacao_e_retomada(tmp_path):
    from tests.test_arranque_migracoes import executar
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', '6ba97fde20ac')
    # Simula a última migration interrompida entre as duas criações.
    executar(tmp_path, '-c', '''
from app import create_app
from app.extensions import db
from app.models import XPSyncStatus, UserProfile
with create_app().app_context():
    XPSyncStatus.__table__.create(db.engine)
    db.session.add(UserProfile(media_user_id='2', username='Ana'))
    db.session.commit()
''')
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    programa = '''
import os, sys, time
from sqlalchemy import event, inspect
from app import create_app
from app.extensions import db
from app.models import XPEvent, UserProfile, XPAccount
from app.services.xp.ledger import sync

class Fonte:
    def get_history(self, **params):
        return dict(recordsFiltered=2, data=[dict(row_id=i, duration=45, media_type='movie',
                    rating_key=str(i), date=int(time.time())-120) for i in (1, 2)])

with create_app().app_context():
    assert inspect(db.engine).has_table('xp_deliveries')
    assert not XPEvent.query.count()
    assert not db.session.get(UserProfile, '2').xp_last_sync_at
    if sys.argv[1] == 'interromper':
        @event.listens_for(db.engine, 'after_cursor_execute')
        def parar(conn, cursor, sql, *args):
            if sql.startswith('INSERT INTO xp_events'):
                os._exit(0)
        sync(Fonte(), None, '2', 'Ana', {})
        raise AssertionError('O processo deveria terminar no INSERT')
    for _ in range(2):
        assert sync(Fonte(), None, '2', 'Ana', {}) == 1
        assert XPEvent.query.count() == 2
        a = db.session.get(XPAccount, '2')
        assert a.lifetime_remainder == a.remainder == 30000000
        assert db.session.get(UserProfile, '2').lifetime_xp == 1
'''
    executar(tmp_path, '-c', programa, 'interromper')
    executar(tmp_path, '-c', programa, 'retomar')


def test_plex_sem_history_key_distingue_dispositivos_e_ignora_renomeacao(setup):
    from tests.test_plex_estatisticas import _fonte, _filme
    from app.extensions import cache

    def ler(nome, ids):
        cache.clear()
        api, _ = _fonte([_filme(viewedAt=TS-60, deviceID=i) for i in ids],
                        aparelhos=[dict(id=i, name=nome, platform='TV') for i in ids])
        return sync(setup, api, uid='77')
    assert ler('Sala', ['5']) == 170
    assert ler('Quarto', ['5']) == 170
    assert ler('Quarto', ['5', '6']) == 340
    assert ler('Quarto', ['6', '5']) == 340


def test_plex_preserva_chave_antiga_sem_identificador_nativo(setup):
    from tests.test_plex_estatisticas import _fonte, _filme
    from app.services.xp.history import digest
    api, _ = _fonte([_filme(viewedAt=TS-60)])
    assert sync(setup, api, uid='77') == 170
    antiga = digest(['plex', ['10', 'movie', TS-60, None, 'Sala', 'TV', None]])
    E.query.one().event_id = antiga
    db.session.commit()
    assert sync(setup, api, uid='77') == 170
    assert E.query.one().event_id == antiga


@pytest.mark.parametrize('valor', ['abc', '-1', '0', str(2**63)])
def test_temporada_invalida_nao_retorna_outros_periodos(setup, client, valor):
    _autenticar(client, 1, 'admin')
    for rota in ('ranking', 'events', 'events.csv'):
        assert client.get(f'/api/xp/{rota}?season={valor}').status_code == 400
    if valor.isdigit():
        assert client.get('/api/xp/closing/' + valor).status_code == 400
