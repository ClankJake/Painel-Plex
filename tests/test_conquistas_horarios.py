"""A mesma reprodução do Tautulli alimenta o extrato e as conquistas."""
from datetime import timedelta

import pytest

from app.extensions import db
from app.models import (AchievementPlay, AchievementState, Notification, UnlockedAchievement,
                        UserProfile, XPEvent, XPSyncStatus)
from app.services.achievements import service
from app.services.achievements.evaluator import normalize
from app.services.xp import history, ledger
from app.services.xp.intervals import epoch
from tests.test_conquistas import DAY, NOW, TS, play, setup, sync
from tests.test_conquistas_producao import Tautulli
from tests.test_conquistas_revisao import ONE, task

pytestmark = pytest.mark.integration
INVALID = ['0', 'N/A', '-1', -1, '', ' ', None, {}, [], True, False, 0.1,
           float('nan'), float('inf'), float('-inf'), 'NaN', 'Infinity', 253402214400, TS*1000]


@pytest.mark.parametrize('bad', INVALID)
def test_inicio_invalido_usa_data_confiavel(bad):
    row = play(started=bad)
    assert history.session_start(row) == normalize(row, 'tautulli')['start'] == row['date']
    row['date'] = bad
    assert history.session_start(row) is None and normalize(row, 'tautulli') is None


@pytest.mark.parametrize('fields', [
    dict(stopped=TS-3599), dict(stopped=TS-4000), dict(duration=-1),
    dict(percent_complete=101), dict(percent_complete=float('nan')), dict(view_offset=-1)])
def test_recuperacao_nao_relaxa_integridade(fields):
    assert normalize(play(started='N/A', **fields), 'tautulli') is None


@pytest.mark.parametrize('source', ['plex', 'reporting', 'jellyfin'])
def test_outras_fontes_preservam_iso_e_rejeitam_inicio_malformado(source):
    assert normalize(play(started='2026-06-10T14:00:00-03:00'), source)['start'] == TS-3600
    assert normalize(play(started='N/A'), source) is None


@pytest.mark.parametrize('fields,start', [
    ({}, TS-3600), (dict(started=str(TS-4000)), TS-4000),
    (dict(started=TS-4000, date=None), TS-4000), (dict(started='N/A'), TS-3600),
    (dict(started=float('nan')), TS-3600), (dict(started=float('inf')), TS-3600),
    (dict(started=True), TS-3600), (dict(started='  '), TS-3600),
    (dict(started='0', row_id=None), TS-3600)])
def test_extrato_e_evidencia_usam_mesmo_inicio_sem_duplicacao(setup, monkeypatch, fields, start):
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW)
    config = dict(ONE, XP_PROTECT=True, ACHIEVEMENT_STRICT_COMPLETION=True)
    row = play(runtime=900, stopped=start+900, **fields)
    api = Tautulli([row])
    original = history.event_key('tautulli', row)
    for attempt in range(2):
        ledger.sync(api, setup, '2', 'ana', config)
        result = service.run_batch(api, config)
        assert result['medals'] == result['new'] == 1-attempt
        assert not result['invalidated'] and not result['failed']
        event = XPEvent.query.filter_by(event_type='play').one()
        evidence = AchievementPlay.query.one()
        assert epoch(event.occurred_at) == evidence.started == event.details['watch_start'] == start
        assert event.event_id == evidence.event_id == original
    assert XPEvent.query.count() == 2
    assert Notification.query.count() == UnlockedAchievement.query.count() == 1


@pytest.mark.parametrize('fields,reason,retries,state', [
    (dict(started=None, date=None), 'invalid_history_payload', 1, 'temporary'),
    (dict(started='N/A', date='0'), 'invalid_history_time', 0, 'permanent'),
    (dict(started=float('inf'), date=True), 'invalid_history_time', 0, 'permanent')])
def test_erro_atomico_e_recuperacao_posterior(setup, monkeypatch, fields, reason, retries, state):
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW)
    profile = db.session.get(UserProfile, '2')
    profile.xp_last_sync_at = TS-86400
    db.session.commit()
    sync([], NOW-DAY, **ONE)
    api = Tautulli([play(), play(2, **fields)])
    result = service.run_batch(api, ONE)
    assert result[state] == 1 and result['retries'] == retries
    assert task()['reasons'] == {reason:1+retries}
    with pytest.raises(history.HistoryError, match=reason):
        ledger.sync(api, setup, '2', 'ana', {})
    assert XPSyncStatus.query.one().state == state
    assert profile.xp_last_sync_at == TS-86400 and AchievementState.query.one().through == NOW-DAY
    assert AchievementPlay.query.count() == XPEvent.query.count() == 0
    api.rows[1] = play(2, started='N/A')
    for _ in range(2):
        ledger.sync(api, setup, '2', 'ana', {})
        assert service.run_batch(api, ONE)['processed'] == 1
    assert profile.xp_last_sync_at == TS and AchievementState.query.one().through == NOW
    assert AchievementPlay.query.count() == XPEvent.query.filter_by(event_type='play').count() == 2
    assert profile.lifetime_xp == 55 and UnlockedAchievement.query.count() == Notification.query.count() == 1


def test_releitura_recuperavel_nao_invalida_evidencia(setup, monkeypatch):
    sync([play(runtime=900)], **ONE)
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW + timedelta(minutes=30))
    result = service.run_batch(Tautulli([play(started='N/A')]), ONE)
    assert not result['invalidated'] and not result['medals']
    assert AchievementPlay.query.one().evidence['runtime'] == 900
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 1


@pytest.mark.parametrize('stop', [TS-3601, TS-3600, TS-3599, True, 'N/A', float('inf')])
def test_data_incompativel_com_fim_nao_avanca_marcadores(setup, monkeypatch, stop):
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW)
    sync([], NOW-DAY, **ONE)
    api = Tautulli([play(started='N/A', stopped=stop)])
    assert service.run_batch(api, ONE)['permanent'] == 1
    with pytest.raises(history.HistoryError, match='invalid_history_time'):
        ledger.sync(api, setup, '2', 'ana', {})
    assert AchievementState.query.one().through == NOW-DAY
    assert not db.session.get(UserProfile, '2').xp_last_sync_at
    assert not XPEvent.query.count() and not UnlockedAchievement.query.count()
