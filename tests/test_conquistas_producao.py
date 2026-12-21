"""Fontes simuladas, sem acesso a servidores ou dados de produção."""
import json
import logging
from datetime import timedelta
from unittest.mock import Mock

import pytest
import requests

from app.extensions import db
from app.models import (AchievementPlay as Play, AchievementState as State, Task, UserProfile,
                        UnlockedAchievement as Medal, XPEvent)
from app.services.achievements import diagnostics, service
from app.services.tautulli.api_client import TautulliApiClient
from app.services.xp import history, ledger, UNIT
from tests.test_conquistas import DAY, NOW, TS, Source, films, play, setup, sync
from tests.test_conquistas_revisao import ONE, task

pytestmark = pytest.mark.integration


class Tautulli(Source):
    sessions = ()
    snapshots = 0

    def xp_activity(self):
        self.snapshots += 1
        return dict(sessions=list(self.sessions))


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(diagnostics.time, 'sleep', Mock())


@pytest.mark.parametrize('fields', [
    {}, {'started':0}, {'started':'0'}, {'started':None}, {'started':''}, {'started':True},
    {'started':'NaN'}, {'started':-1}, {'started':{}}, {'date':'inválida'}, {'date':[]},
    {'started':253402300800}, {'started':'inf'}, {'started':'0', 'date':0}])
@pytest.mark.parametrize('strict', [False, True])
def test_sessao_sem_inicio_preserva_marcador_e_historico(setup, fields, strict, monkeypatch):
    cfg = dict(ONE, ACHIEVEMENT_STRICT_COMPLETION=strict)
    sync([], NOW-DAY, **cfg)
    api = Tautulli([play(runtime=900)])
    item = dict(fields, user_id=2, session_key='temp', state='playing')
    api.sessions = [item, item]
    for i in range(2):
        result = service.run_batch(api, cfg)
        assert result['pending_events'] == result['incomplete_sessions'] == 1
        assert result['processed'] == 1 and not result['failed'] and not result['retries']
        assert result['medals'] == result['new'] == 1-i
        assert result['units'] == (1-i)*25*UNIT
        assert State.query.one().through == NOW-DAY
    assert task()['reasons'] == dict(invalid_session_start=1)
    api.sessions = []
    api.rows.append(play(2, runtime=900))
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+DAY)
    assert service.run_batch(api, cfg)['new'] == 1
    assert State.query.one().through == NOW+DAY
    assert Play.query.count() == 2 and Medal.query.count() == XPEvent.query.count() == 1


@pytest.mark.parametrize('state', ['starting', 'buffering', 'paused', 'playing', 'transcoding', 'stopping'])
def test_ativa_nao_pontua_mesmo_com_percentual_completo(setup, state):
    api = Tautulli([play(state=state, percent_complete=100, runtime=900, date=None, started=0)])
    first = service.run_batch(api, ONE)
    assert first['pending_events'] == 1 and not first['events']
    assert State.query.one().through < NOW
    assert Play.query.count() == XPEvent.query.count() == Medal.query.count() == 0


@pytest.mark.parametrize('item', [None, {}, {'user_id':None}, {'user_id':-1}, {'user_id':'temporary'}])
def test_snapshot_parcial_e_sessoes_simultaneas(setup, item):
    setup.set_user_profile('3', dict(username='outro'))
    api = Tautulli([play()])
    api.sessions = [item, dict(user_id=2, started=TS-10), dict(user_id=3, started='0', date=TS-120)]
    counts = service.run_batch(api, ONE)
    assert counts['pending_events'] == 3 and counts['incomplete_sessions'] == 1
    assert api.snapshots == 1 and counts['queries'] == 3
    assert all(row.through < NOW for row in State.query.all())
    assert counts['processed'] == counts['medals'] == 2
    assert task()['outcome'] == 'pending'


def test_fim_entre_atividade_e_historico_e_inicio_durante_leitura(setup, monkeypatch):
    api = Tautulli([play(), play(2, date=TS-10)])
    api.sessions = [dict(user_id=2, started=TS-3600)]
    counts = service.run_batch(api, ONE)
    assert counts['new'] == counts['medals'] == 1
    assert State.query.one().through == NOW-timedelta(hours=1)
    api.sessions = []
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+DAY)
    assert service.run_batch(api, ONE)['new'] == 1
    assert State.query.one().through == NOW+DAY
    assert XPEvent.query.count() == Medal.query.count() == 1


def test_xp_compartilhado_mantem_marcador_e_ledger(setup, monkeypatch):
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW)
    profile = db.session.get(UserProfile, '2')
    profile.xp_last_sync_at = TS-7200
    db.session.commit()
    api = Tautulli([play(duration=60)])
    api.sessions = [dict(user_id=2, started='0')]
    for _ in range(2):
        assert ledger.sync(api, setup, '2', 'ana', {}) == 1
        assert profile.xp_last_sync_at == TS-7200
    api.sessions = []
    assert ledger.sync(api, setup, '2', 'ana', {}) == 1
    assert profile.xp_last_sync_at == TS and XPEvent.query.count() == 1


@pytest.mark.parametrize('issue,reason', [
    ('filtered','history_changed'), ('total','history_changed'), ('missing','incomplete_page'),
    ('same','repeated_page'), ('overlap','overlapping_pages'), ('malformed','invalid_history_payload')])
def test_lote_inconsistente_descartado_e_reiniciado(setup, monkeypatch, issue, reason):
    monkeypatch.setattr(history, 'SIZE', 2)
    sync([], NOW-DAY)
    rows = films(4)
    first = dict(data=rows[:2], recordsFiltered=4, recordsTotal=10)
    last = dict(first, data=rows[2:])
    bad = dict(last)
    if issue == 'filtered':
        bad['recordsFiltered'] = 5
    if issue == 'total':
        bad['recordsTotal'] = 11
    if issue == 'missing':
        bad['data'] = []
    if issue == 'same':
        bad['data'] = rows[:2]
    if issue == 'overlap':
        bad['data'] = rows[1:3]
    if issue == 'malformed':
        bad['data'] = [None]
    api = Tautulli()
    api.get_history = Mock(side_effect=[first, bad, first, bad])
    counts = service.run_batch(api, ONE)
    assert counts['failed'] == 1 and counts['queries'] == 5 and not counts['events']
    assert task()['reasons'] == {reason:2}
    assert not Medal.query.count() and not Play.query.count() and State.query.one().through == NOW-DAY
    api.get_history = Mock(side_effect=[first, bad, first, last])
    counts = service.run_batch(api, ONE)
    assert [c.kwargs['start'] for c in api.get_history.call_args_list] == [0,2,0,2]
    assert counts['retries'] == counts['recovered'] == 1
    assert counts['events'] == counts['new'] == 4 and counts['medals'] == 1
    assert api.snapshots == 2 and State.query.one().through == NOW


@pytest.mark.parametrize('failed', [1,5,15])
def test_vinte_contas_falhas_isoladas_e_inatividade(setup, failed, monkeypatch):
    for uid in range(3,22):
        setup.set_user_profile(str(uid), dict(username=f'pessoa-{uid}'))

    class WithFaults(Tautulli):
        def get_history(self, **kwargs):
            response = super().get_history(**kwargs)
            if int(kwargs['user_id']) < failed+2:
                return {'data':None}
            return response

    api = WithFaults()
    result = service.run_batch(api, {})
    assert result['found'] == 20 and result['processed'] == 20-failed
    assert result['temporary'] == result['failed'] == result['retries'] == failed
    assert api.snapshots == 1 and result['queries'] == 21+failed
    assert task()['outcome'] == 'partial' and task()['reasons'] == {'invalid_history_payload':failed*2}
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+timedelta(minutes=30))
    result = service.run_batch(Tautulli([play()]), {})
    assert result['inactive'] == 20-failed and result['processed'] == failed
    assert result['queries'] == failed+1 and State.query.count() == 20


@pytest.mark.parametrize('recovers', [True, False])
def test_renova_atividade_global_uma_vez(setup, recovers):
    for uid in range(3,22):
        setup.set_user_profile(str(uid), dict(username=f'pessoa-{uid}'))
    api = Tautulli()
    api.xp_activity = Mock(side_effect=[None, {'sessions':[]} if recovers else {}])
    result = service.run_batch(api, {})
    assert api.xp_activity.call_count == 2
    assert result['queries'] == (22 if recovers else 2)
    assert result['processed'] == (20 if recovers else 0)
    assert result['retries'] == 1 and result['recovered'] == int(recovers)
    assert result['deferred'] == (0 if recovers else 19)


def response(status=200, data=None, *, html=False, delay=None):
    result = requests.Response()
    result.status_code = status
    result.url = 'https://segredo.test/api?apikey=nao-vazar'
    result._content = (b'<html>nao-vazar</html>' if html else
                       json.dumps(dict(response=dict(result='success', data=data))).encode())
    if delay:
        result.headers['Retry-After'] = delay
    return result


@pytest.mark.parametrize('status', [429,500,502,503,504,'timeout','html','connection'])
def test_http_controle_e_sanitizacao(setup, monkeypatch, status, caplog):
    monkeypatch.setattr('app.services.tautulli.api_client.load_or_create_config',
                        lambda:dict(TAUTULLI_URL='https://segredo.test', TAUTULLI_API_KEY='nao-vazar'))
    api = TautulliApiClient()
    bad = {'timeout':requests.Timeout('email@segredo.test'),
           'connection':requests.ConnectionError('token=nao-vazar'),
           'html':response(html=True)}.get(status, response(status, delay='1' if status == 429 else None))
    get = Mock(side_effect=[response(data={'sessions':[]}), bad,
                            response(data=dict(data=[play()], recordsFiltered=1))])
    monkeypatch.setattr(requests.Session, 'get', get)
    with caplog.at_level(logging.DEBUG, logger='achievements.sync'):
        result = service.run_batch(api, ONE)
    assert get.call_count == result['queries'] == 3
    assert result['retries'] == result['recovered'] == result['medals'] == 1
    if status == 429:
        diagnostics.time.sleep.assert_called_once_with(1)
    reason = {429:'rate_limited', 'timeout':'provider_timeout', 'html':'invalid_json',
              'connection':'provider_connection_error'}.get(status, 'provider_http_error')
    assert task()['reasons'] == {reason:1}
    logs = '\n'.join(record.message for record in caplog.records if record.name == 'achievements.sync')
    assert 'stage=history' in logs and 'page=1' in logs and 'user_ref=' in logs
    assert 'attempt=1/2' in logs and 'attempt=2/2' in logs and 'result=recovered' in logs
    assert logs.count('Processamento de conquistas finalizado') == 1
    assert 'frames=' in logs and 'nao-vazar' not in logs and 'segredo' not in logs and 'ana@' not in logs
    assert 'segredo' not in Task.query.one().result


@pytest.mark.parametrize('status', [401,403,429])
def test_sem_tempestade_e_retry_after_persistente(setup, monkeypatch, status):
    for uid in range(3,22):
        setup.set_user_profile(str(uid), dict(username=f'pessoa-{uid}'))
    api = Tautulli()
    error = requests.HTTPError(response=response(status, delay='3600' if status == 429 else None))
    api.get_history = Mock(side_effect=error)
    result = service.run_batch(api, {})
    assert api.get_history.call_count == 1 and result['deferred'] == 19 and result['failed'] == 1
    assert not result['retries'] and not State.query.count()
    if status == 429:
        assert task()['outcome'] == 'waiting'
        assert service.run_batch(api, {})['queries'] == 0
        diagnostics.time.sleep.assert_not_called()
    else:
        assert task()['reasons'] == dict(authentication_error=1)


@pytest.mark.parametrize('rows,reason,retries', [
    ([play(user_id=3)], 'user_mismatch', 0),
    ([play(), play(duration=123)], 'conflicting_event', 1),
    ([play(duration=None)], 'invalid_history_payload', 1),
    ([play(date=None)], 'invalid_history_payload', 1),
])
def test_evidencia_contraditoria_nao_avanca_nem_remove(setup, rows, reason, retries):
    sync([play(date=TS-90000)], NOW-DAY, **ONE)
    before = State.query.one().progress
    result = service.run_batch(Tautulli(rows), ONE)
    assert result['failed'] == 1 and result['retries'] == retries
    assert task()['reasons'][reason] == retries+1
    assert State.query.one().through == NOW-DAY and State.query.one().progress == before
    assert XPEvent.query.count() == Medal.query.count() == 1


def test_falha_metadados_plex_preserva_cache_e_recupera(setup, monkeypatch):
    from app.services.media_server.plex.stats_api import FonteDeEstatisticasDoPlex
    from tests.test_plex_estatisticas import _fonte
    native, server = _fonte(itens={'1':dict(duration=900000, addedAt=TS-540000)})
    api = FonteDeEstatisticasDoPlex(native._obter_backend, Tautulli([play()]))
    config = dict(ONE, ACHIEVEMENT_STRICT_COMPLETION=True)
    assert service.run_batch(api, config)['medals'] == 1
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+DAY)
    server.falhas.add('/library/metadata/1')
    result = service.run_batch(api, config)
    assert result['queries'] == 5 and result['retries'] == result['failed'] == 1
    assert task()['reasons'] == {'metadata_unavailable':2}
    assert Play.query.one().evidence['runtime'] == 900 and State.query.one().through == NOW
    assert State.query.one().progress['movie_marathon']['value'] == 1
    server.falhas.clear()
    assert service.run_batch(api, config)['processed'] == 1
    assert XPEvent.query.count() == Medal.query.count() == 1


def test_identificador_temporario_sem_fim_nao_e_conclusao(setup):
    api = Tautulli([play(session_key='inicial', row_id='0', percent_complete=100)])
    assert service.run_batch(api, ONE)['pending_events'] == 1
    assert XPEvent.query.count() == Medal.query.count() == 0
    api.rows = [play(started='0', stopped=TS-2700)]
    assert service.run_batch(api, ONE)['medals'] == 1


def test_banco_ocupado_adia_sem_repetir(setup, monkeypatch):
    import sqlite3
    exc = sqlite3.OperationalError('privado')
    exc.sqlite_errorcode = sqlite3.SQLITE_BUSY
    monkeypatch.setattr(service, 'sync', Mock(side_effect=exc))
    result = service.run_batch(Tautulli(), {})
    assert result['deferred'] == 1 and result['retries'] == 0 and result['failed'] == 0
    assert task()['reasons'] == dict(database_busy=1)


def test_tres_erros_globais_limitam_consultas(setup):
    for uid in range(3,22):
        setup.set_user_profile(str(uid), dict(username=f'pessoa-{uid}'))
    api = Tautulli()
    api.get_history = Mock(side_effect=requests.ConnectionError())
    result = service.run_batch(api, {})
    assert result['queries'] == 4 and api.get_history.call_count == 3
    assert result['deferred'] + result['failed'] == result['found'] == 20
    assert task()['outcome'] == 'offline'
