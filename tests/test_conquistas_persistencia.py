"""Sincronização repetida com SQLite real e respostas locais dos provedores."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from filelock import Timeout

from app.models import (AchievementPlay as Play, AchievementState as State, Notification,
                        UnlockedAchievement as Medal, XPEvent)
from app.services.achievements import metadata, service
from tests.test_conquistas import NOW, TS, DAY, play, setup, sync, Source
from tests.test_conquistas_revisao import ONE

pytestmark = pytest.mark.integration
VALID = play(runtime=900, view_offset=900000, percent_complete=100, year=1990,
             directors=['Ana'], added_at=TS-400000, reference_id='abc')
LONG = play(runtime=1240, view_offset=1054000)


def progress():
    return State.query.one().progress['movie_marathon']['value']


def evidence():
    return Play.query.one().evidence


def rewards(n):
    assert XPEvent.query.count() == Medal.query.count() == Notification.query.count() == n


@pytest.mark.parametrize('strict', [True, False])
@pytest.mark.parametrize('first,expected', [(LONG, 0),(VALID, 1)])
@pytest.mark.parametrize('partial', [{}, {'runtime':None}, {'runtime':0}])
def test_metadados_intermitentes(setup, strict, first, expected, partial):
    config = dict(ONE, ACHIEVEMENT_STRICT_COMPLETION=strict)
    row = play(percent_complete=first['percent_complete'], view_offset=first['view_offset'], **partial)
    for i, item in enumerate([first, row, row, first]):
        stats = Counter()
        service.sync(Source([item]), '2', 'ana', config, NOW+timedelta(minutes=i), stats=stats)
        assert progress() == expected
        rewards(expected)
        assert evidence()['runtime'] == first['runtime'] and 'requires_runtime' not in evidence()
        assert stats['corrected'] == 0


@pytest.mark.parametrize('change', [
    dict(runtime=1240), dict(percent_complete=0), dict(duration=300), dict(view_offset=901000),
    dict(view_offset=0, watched_status=False), dict(removed=True), dict(is_extra=True), dict(is_trailer=True)])
def test_correcao_prevalece_sem_debito(setup, change):
    sync([VALID], **ONE)
    row = dict(VALID, runtime=None)
    row.update(change)
    for i in range(2):
        sync([row], **ONE)
        assert progress() == 0
        rewards(1)
    if 'runtime' in change:
        assert evidence()['runtime'] == 1240


def test_identidade_e_campos_vazios(setup):
    sync([VALID], **ONE)
    sync([play(view_offset=0, percent_complete=100, watched_status=1)], **ONE)
    row = evidence()
    assert row['directors'] == ['Ana'] and row['year'] == 1990 and row['added'] == TS-400000
    assert row['reference'] == 'abc' and row['position'] == 900 and 'reset_confirmed' not in row
    sync([play(directors=[],year=2001,added_at=TS-600000,view_offset=0,percent_complete=0)], **ONE)
    row = evidence()
    assert (row['directors'],row['year'],row['added']) == ([],2001,TS-600000)
    assert row['position'] == row['percent'] == progress() == 0
    sync([play(directors=['Bia'], runtime=900, year=2020)], **ONE)
    assert evidence()['directors'] == ['Bia'] and evidence()['year'] == 2020
    rewards(1)


@pytest.mark.parametrize('mismatch', [dict(rating_key='8'), dict(date=TS-7200),dict(media_type='episode')])
def test_nao_transfere_metadados(setup,mismatch):
    sync([VALID], **ONE)
    sync([play(**mismatch)], ACHIEVEMENT_STRICT_COMPLETION=True, **ONE)
    row = evidence()
    assert not row['runtime'] and not row['year'] and not row['directors'] and not row['added']
    assert progress() == 0


def test_mudanca_de_servidor_e_falha(setup):
    sync([LONG], **ONE)
    service.sync(Source([VALID]),'2','ana',dict(ONE,PLEX_URL='https://outro.test'), NOW)
    failing = Source([VALID])
    failing.fail = 0
    with pytest.raises(TimeoutError):
        service.sync(failing,'2','ana',ONE,NOW+DAY)
    assert evidence()['runtime'] == 1240 and State.query.one().through == NOW
    for strict in (True,False,True):
        sync([play(view_offset=1054000)], ACHIEVEMENT_STRICT_COMPLETION=strict, **ONE)
        assert progress() == 0
        rewards(0)
    sync([VALID], **ONE)
    assert progress() == 1
    rewards(1)


def test_retomada_com_e_sem_sobreposicao(setup):
    a = play(duration=500,runtime=1000,view_offset=500000,percent_complete=50)
    b = play(2,date=TS-1500,rating_key='1',duration=350,runtime=1000,view_offset=849000)
    cfg = dict(ONE, ACHIEVEMENT_STRICT_COMPLETION=True)
    sync([a,b], **cfg)
    assert not progress()
    for offset in (849000,850000,850000):
        sync([dict(a,runtime=0),dict(b,runtime=None,view_offset=offset)], **cfg)
        assert progress() == int(offset==850000)
    rewards(1)


def test_cache_parcial_e_expiracao(setup):
    calls = []
    data = dict(duracao=1240, ano=1990, realizadores=['Ana'], adicionado=TS-400000)
    def load(keys, strict):
        calls.append(keys)
        return {'1':dict(data)}
    def fetch(now):
        return metadata.lookup({},now,['1','1'],load)['1']
    assert fetch(NOW)['duracao'] == 1240
    data.clear()
    data.update(duracao=0, ano=None)
    metadata.expire(NOW+DAY)
    row = fetch(NOW+DAY)
    assert row['duracao'] == 1240 and row['realizadores'] == ['Ana']
    assert fetch(NOW+DAY)['ano'] == 1990 and len(calls)==2
    data.update(duracao=900,realizadores=[])
    row = fetch(NOW+DAY+timedelta(minutes=20))
    assert row['duracao'] == 900 and row['realizadores'] == []
    data.clear()
    assert not fetch(NOW+10*DAY).get('duracao')
    assert calls == [['1']]*4


def test_concorrencia_com_resposta_parcial(setup,app):
    sync([LONG], **ONE)
    started, release = Event(),Event()
    class Slow(Source):
        def get_history(self, **kwargs):
            started.set()
            assert release.wait(10)
            return super().get_history(**kwargs)
    def run():
        with app.app_context():
            service.sync(Slow([play(view_offset=1054000)]),'2','ana',ONE,NOW)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task=pool.submit(run)
        try:
            assert started.wait(10)
            with pytest.raises(Timeout):
                sync([VALID], **ONE)
        finally:
            release.set()
        task.result()
    sync([LONG], **ONE)
    rewards(0)
