"""Compactação com atividade contínua e falhas isoladas. Relógio e fontes locais."""
import logging
from datetime import timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import event

from app.extensions import db
from app.models import (AchievementPlay as Play, AchievementState as State, Task, UnlockedAchievement,
                        UserProfile, XPClosingSync, XPEvent, XPResult, XPSeason)
from app.services.achievements import diagnostics, retention, service
from app.services.achievements.definitions import server_key
from app.services.xp import closing, ledger, seasons
from tests.test_conquistas import DAY, NOW, TS, play, setup
from tests.test_conquistas_producao import Tautulli
from tests.test_conquistas_revisao import ONE, task

pytestmark = pytest.mark.integration
CONFIG = dict(ONE, ACHIEVEMENT_RETENTION_DAYS=45)


def old(uid, index=0):
    return Play(media_user_id=str(uid), event_id=f'old-{index}', started=TS-120*86400,
                evidence={'source':'tautulli', 'start':TS-120*86400, 'runtime':900})


def accounts(setup, count):
    for uid in range(2, 2+count):
        if uid != 2:
            setup.set_user_profile(str(uid), dict(username=f'conta-{uid}'))
        # Marcadores recentes e coincidentes. Uma falha de hoje precisa
        # proteger o perfil mesmo quando a última leitura ainda o habilitaria.
        last = NOW-timedelta(hours=1)
        db.session.add(State(media_user_id=str(uid), server_key=server_key(CONFIG), source='tautulli',
                             checked_at=last, through=last, reviewed_at=last, progress={}))
        db.session.add(old(uid))
    db.session.commit()


def archived():
    db.session.expire_all()
    return {row.media_user_id for row in Play.query.filter_by(archived=True)}


@pytest.mark.parametrize('playing', [0, 1, 20])
def test_atividade_normal_sem_alerta_nem_bloqueio_global(setup, playing, caplog, monkeypatch):
    accounts(setup, 21)
    api = Tautulli()
    api.sessions = [dict(user_id=i, started=TS-120) for i in range(2, 2+playing)]
    statements = []
    original = retention.maintain

    def record(conn, cursor, statement, *args):
        if statement.startswith(('SELECT', 'UPDATE')):
            statements.append(statement)

    def measured(*args, **kw):
        event.listen(db.engine, 'before_cursor_execute', record)
        try:
            return original(*args, **kw)
        finally:
            event.remove(db.engine, 'before_cursor_execute', record)

    monkeypatch.setattr(retention, 'maintain', measured)
    with caplog.at_level(logging.WARNING, logger='achievements.sync'):
        counts = service.run_batch(api, CONFIG)
    assert not [r for r in caplog.records if r.name == 'achievements.sync' and r.levelno >= logging.WARNING]
    assert counts['active_sessions'] == playing
    assert not counts['incomplete_sessions'] and not counts['temporary'] and not counts['retries']
    assert task()['outcome'] == 'completed' and not task()['pending'] and not task()['reasons']
    assert counts['archived'] == 21-playing
    assert archived() == {str(i) for i in range(2+playing, 23)}
    assert len(statements) == 3 and sum(s.startswith('UPDATE') for s in statements) == 1
    assert api.snapshots == 1 and len(api.calls) == 21


@pytest.mark.parametrize('case', ['disabled', 'anonymous', 'snapshot', 'disconnected', 'review', 'outage'])
def test_protecoes_globais_e_opt_in(setup, monkeypatch, case):
    accounts(setup, 3)
    api = Tautulli()
    config = dict(CONFIG)
    monkeypatch.setattr(diagnostics.time, 'sleep', Mock())
    if case == 'disabled':
        config.pop('ACHIEVEMENT_RETENTION_DAYS')
    if case == 'anonymous':
        api.sessions = [dict(started=TS-1)]
    if case == 'snapshot':
        api.xp_activity = Mock(return_value=None)
    if case == 'disconnected':
        api.is_configured = False
    if case == 'review':
        db.session.add(Task(name='achievement_review', status='pending'))
        db.session.commit()
    if case == 'outage':
        api.fail = 0
    counts = service.run_batch(api, config)
    if case == 'anonymous':
        assert counts['unidentified_sessions'] == 1 and counts['unknown_starts'] == 0
    if case in ('snapshot', 'disconnected', 'outage'):
        assert task()['offline']
    assert not counts['archived'] and not archived()
    assert not Task.query.filter_by(name=retention.JOB).count()


def test_conta_em_frequencia_reduzida_e_evento_ainda_sem_fim(setup):
    accounts(setup, 3)
    idle = db.session.get(State, '2')
    idle.policy_hash = service.policy(CONFIG)
    db.session.commit()

    class Future(Tautulli):
        def get_history(self, **kw):
            self.rows = [play(date=TS-20)] if kw['user_id'] == '3' else []
            return super().get_history(**kw)

    api = Future()
    api.sessions = [dict(user_id=2, started=TS-60)]
    counts = service.run_batch(api, CONFIG)
    assert counts['inactive'] == counts['active_sessions'] == counts['recovery_events'] == 1
    assert task()['outcome'] == 'pending' and archived() == {'4'}
    assert db.session.get(State, '2').through == NOW-timedelta(hours=1)
    assert len(api.calls) == 2 and api.snapshots == 1


def test_vinte_contas_quinze_sessoes_e_recuperacao_em_ciclos(setup, monkeypatch):
    accounts(setup, 20)
    db.session.add_all(old(20, i) for i in range(1, 421))
    season = XPSeason(name='Em conferência', start_date=NOW-7*DAY, end_date=NOW-DAY,
                      status='closing', final_sync_at=NOW)
    db.session.add(season)
    db.session.flush()
    db.session.add(XPClosingSync(media_user_id='19', season_id=season.id, next_attempt=NOW))
    db.session.commit()
    now = NOW
    for module in (service, ledger, seasons):
        monkeypatch.setattr(module, 'agora_utc', lambda: now)
    monkeypatch.setattr(diagnostics.time, 'sleep', Mock())

    class Mixed(Tautulli):
        def get_history(self, **kw):
            uid = kw['user_id']
            if uid == '17' and now == NOW+timedelta(minutes=30):
                raise TimeoutError
            self.rows = [play(started='N/A', runtime=900)] if uid == '2' else []
            return super().get_history(**kw)

    api = Mixed()
    api.sessions = [dict(user_id=i, started=TS-600) for i in range(2,15)]
    api.sessions.extend([dict(user_id=15, started='0'), dict(started=TS-300)])
    first = service.run_batch(api, CONFIG)
    assert first['found'] == first['processed'] == 20 and first['queries'] == 21
    assert first['active_sessions'] == 13 and first['incomplete_sessions'] == 2
    assert first['unknown_starts'] == first['unidentified_sessions'] == first['medals'] == 1
    assert not archived() and all(s.through == NOW-timedelta(hours=1) for s in State.query.all())

    now += timedelta(minutes=30)
    api.sessions[-1]['user_id'] = 16
    second = service.run_batch(api, CONFIG)
    assert second['timeouts'] == second['retries'] == 1 and second['queries'] == 22
    assert second['archived'] == 200 and task()['outcome'] == 'partial'
    assert archived() <= {'18','20','21'}
    for uid in ('15','17'):
        assert db.session.get(State, uid).through == NOW-timedelta(hours=1)

    now += timedelta(minutes=30)
    api.sessions[-2]['started'] = TS-30
    third = service.run_batch(api, CONFIG)
    assert third['active_sessions'] == 15 and third['archived'] == 200
    assert not third['failed'] and not third['retries'] and not task()['pending']
    assert archived() <= {'17','18','20','21'}
    assert XPClosingSync.query.one().media_user_id == '19'
    closing.process(CONFIG, lambda uid, name: ledger.sync(api, setup, uid, name, CONFIG))
    assert not XPClosingSync.query.count() and not XPResult.query.count()

    now += timedelta(minutes=30)
    fourth = service.run_batch(api, CONFIG)
    assert fourth['archived'] == 25 and archived() == {'17','18','19','20','21'}
    assert fourth['active_sessions'] == 15 and fourth['queries'] == 16
    assert XPSeason.query.one().status == 'closed' and api.snapshots == 5
    assert Play.query.filter_by(archived=True).count() == 425
    assert XPEvent.query.count() == UnlockedAchievement.query.count() == 1
    assert db.session.get(UserProfile, '2').lifetime_xp == 25
    assert db.session.get(State, '2').through == NOW-timedelta(minutes=10)


@pytest.mark.parametrize('snapshot,expected', [
    ([], {'2','3'}), ([dict(user_id=2, started=TS-60)], {'3'}),
    ([dict(started=TS-60)], set()), (None, set())])
def test_todos_inativos_conferem_atividade_uma_vez_antes_da_retencao(setup, snapshot, expected):
    accounts(setup, 2)
    for state in State.query:
        state.policy_hash = service.policy(CONFIG)
    db.session.commit()
    api = Tautulli()
    api.xp_activity = Mock(return_value=dict(sessions=snapshot))
    result = service.run_batch(api, CONFIG)
    assert result['inactive'] == 2 and not api.calls
    assert api.xp_activity.call_count == (2 if snapshot is None else 1)
    assert task()['offline'] == (snapshot is None)
    assert archived() == expected
