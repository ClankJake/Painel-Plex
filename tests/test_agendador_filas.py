"""Exercita o executor e o job store reais sem aguardar o relógio de parede."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from apscheduler.events import EVENT_JOB_EXECUTED, EVENT_JOB_MISSED, EVENT_JOB_MAX_INSTANCES, JobSubmissionEvent
from apscheduler.executors import base
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler

from app import scheduler
from app.services.achievements import admin
from app.services.xp import maintenance


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 1, 2, 12, tzinfo=timezone.utc).astimezone(tz)


@pytest.mark.parametrize('name', ['achievement_review', 'xp_tasks'])
@pytest.mark.parametrize('delay', [0, 4.5, 29.9, 30, 30.1, 60])
def test_atraso_graca_e_horario_efetivo(app, monkeypatch, caplog, name, delay):
    run = Mock()
    monkeypatch.setattr(scheduler, '_app', app)
    monkeypatch.setattr(base, 'datetime', Clock)
    monkeypatch.setattr(scheduler, 'datetime', Clock)
    monkeypatch.setattr(scheduler, 'load_or_create_config', lambda: {})
    monkeypatch.setattr(admin if name == 'achievement_review' else maintenance, 'run_task', run)
    agenda = BackgroundScheduler()
    scheduler.schedule_queues(agenda)
    job = agenda.get_job(name)
    planned = Clock.now(timezone.utc)-timedelta(seconds=delay)
    assert job.coalesce and job.max_instances == 1 and job.misfire_grace_time == 30
    assert job.trigger.interval.total_seconds() == 10
    event, = base.run_job(job, 'default', [planned], 'test.filas')
    scheduler.queue_event(event)
    assert run.call_count == int(delay <= 30)
    if delay <= 30:
        assert event.code == EVENT_JOB_EXECUTED
        if delay > 2:
            assert f'delay_ms={int(delay*1000)}' in caplog.text and 'duration_ms=' in caplog.text
        else:
            assert 'delay_ms=' not in caplog.text
    else:
        assert event.code == EVENT_JOB_MISSED and 'result=missed' in caplog.text
    if delay:
        assert planned.isoformat() in caplog.text


def test_reinicio_deslocamento_e_exclusao_mutua(tmp_path, monkeypatch, caplog):
    path = tmp_path / 'agenda.db'
    for _ in range(2):
        agenda = BackgroundScheduler(jobstores={'default': SQLAlchemyJobStore(url=f'sqlite:///{path}')})
        scheduler.schedule_queues(agenda)
        agenda.start(paused=True)
        try:
            assert len(agenda.get_jobs()) == 2
            xp, review = agenda.get_job('xp_tasks'), agenda.get_job('achievement_review')
            assert review.next_run_time-xp.next_run_time == timedelta(seconds=5)
            executor = agenda._executors['default']
            submitted = Mock()
            monkeypatch.setattr(executor, '_do_submit_job', submitted)
            times = [xp.next_run_time]
            executor.submit_job(xp, times)
            with pytest.raises(base.MaxInstancesReachedError):
                executor.submit_job(xp, times)
            assert submitted.call_count == 1
            agenda._dispatch_event(JobSubmissionEvent(EVENT_JOB_MAX_INSTANCES, xp.id, 'default', times))
            assert 'result=busy' in caplog.text
            executor._run_job_success(xp.id, [])
            executor.submit_job(xp, [xp.next_run_time+timedelta(seconds=10)])
            assert submitted.call_count == 2
        finally:
            agenda.shutdown()
