"""A virada libera a nova disputa antes da conferência dos resultados."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock

import pytest

from app.extensions import db
from app.models import AuditLog, Task, XPClosingSync, XPEvent, XPResult, XPSeason
from app.services.xp import UNIT, closing, ledger, maintenance, seasons
from app.xp_settings import validate
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import History, NOW, TS, play, profile, setup, sync

pytestmark = pytest.mark.integration
MONTHLY = dict(XP_RESET_ENABLED=True, XP_RESET_MONTHS=list(range(1, 13)))
MANUAL = dict(XP_RESET_ENABLED=True, XP_SEASON_MODE='manual', XP_START='2026-10-01T00:00',
              XP_SEASON_CLOSING_GRACE_HOURS=0)


def clock(monkeypatch, now):
    for mod in (ledger, seasons, maintenance):
        monkeypatch.setattr(mod, 'agora_utc', lambda: now)


def test_virada_local_conferencia_por_data_e_podio_congelado(setup, monkeypatch):
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    end = datetime(2026, 11, 1, 3)
    ts = int(end.replace(tzinfo=timezone.utc).timestamp())
    sync(setup, [play(1, 30)], MONTHLY)
    maintenance.adjust('2', 3, 'Correção', 'abc', MONTHLY)
    sid = seasons.current().id
    clock(monkeypatch, end)
    seasons.reset(MONTHLY)
    old = db.session.get(XPSeason, sid)
    assert old.status == 'closing' and old.final_sync_at == end + timedelta(hours=24)
    assert seasons.current().start_date == end
    assert profile().xp == 0 and profile().lifetime_xp == 3
    callback = Mock()
    closing.process(MONTHLY, callback)
    callback.assert_not_called()
    assert not closing.finalize(sid, MONTHLY)
    # Chegou durante a tolerância, junto com a primeira sessão do novo ciclo.
    clock(monkeypatch, end + timedelta(hours=5))
    late = [play(2, 60, ts-60), play(3, 120, ts)]
    assert sync(setup, late, MONTHLY) == 2
    assert not XPResult.query.count() and XPClosingSync.query.count() == 1
    assert not Task.query.filter_by(name='xp_notice').count()

    clock(monkeypatch, end + timedelta(days=1))
    final = History(late + [play(4, 120, ts-90)])
    closing.process(MONTHLY, lambda uid, name: sync(setup, final, MONTHLY, uid))
    assert final.calls[0]['after'] == '2026-09-30'
    assert old.status == 'closed' and old.closed_at == end + timedelta(days=1)
    assert XPResult.query.one().units == 6*UNIT + UNIT//2
    assert not XPClosingSync.query.count()
    assert sync(setup, [play(5, 60, ts-120)], MONTHLY) == 2
    assert XPResult.query.one().units == 6*UNIT + UNIT//2
    assert profile().lifetime_xp == 9
    assert maintenance.recalculate('2', False)['season'] == 2


def test_falha_api_e_retomada_com_fila_duravel(setup, monkeypatch, client):
    sync(setup, [], MANUAL)
    sid = seasons.current().id
    seasons.reset(MANUAL, True, sid)
    assert XPClosingSync.query.one().attempts == 0

    def unavailable(uid, name):
        # Se o processo de conferência retivesse BEGIN IMMEDIATE, isto bloquearia.
        with ledger.transaction() as s:
            assert s.get(XPSeason, sid).status == 'closing'
        raise TimeoutError('não persistir esta mensagem')

    closing.process(MANUAL, unavailable)
    db.session.remove()
    item = XPClosingSync.query.one()
    assert item.attempts == 1 and item.failure == 'sync'
    assert not XPResult.query.count()
    _autenticar(client, 1, 'admin')
    assert client.get('/api/xp/maintenance').json['closing'][0]['failed'] == 1
    assert client.get(f'/api/xp/closing/{sid}').json['rows'][0]['attempts'] == 1
    retry = Mock()
    closing.process(MANUAL, retry)
    retry.assert_not_called()
    clock(monkeypatch, NOW + timedelta(minutes=16))
    closing.process(MANUAL, lambda uid, name: sync(setup, [play()], MANUAL, uid))
    assert XPResult.query.one().units == UNIT
    assert profile().xp == 0 and profile().lifetime_xp == 1


def test_sessao_ativa_anterior_impede_apenas_consolidacao(setup, monkeypatch):
    sync(setup, [], MANUAL)
    sid = seasons.current().id
    seasons.reset(MANUAL, True, sid)
    rows = [play(), play(2, state='paused')]
    closing.process(MANUAL, lambda uid, name: sync(setup, rows, MANUAL, uid))
    assert XPClosingSync.query.one().failure == 'active'
    assert profile().lifetime_xp == 1 and not XPResult.query.count()
    clock(monkeypatch, NOW + timedelta(minutes=16))
    rows[1] = play(2, 180)
    closing.process(MANUAL, lambda uid, name: sync(setup, rows, MANUAL, uid))
    assert XPResult.query.one().units == 4*UNIT


def test_conferencia_inclui_missoes_e_bonus_apos_janela(setup, monkeypatch):
    c = dict(MANUAL, XP_MISSIONS=True, XP_BALANCED=True, XP_LOOKBACK_HOURS=1)
    sync(setup, [], c)
    sid = seasons.current().id
    seasons.reset(c, True, sid)
    clock(monkeypatch, NOW + timedelta(days=4))
    rows = [play(1, 1800, TS-3600, percent_complete=100), play(2, 60, TS+10)]
    closing.process(c, lambda uid, name: sync(setup, rows, c, uid))
    # 30 min + filme + primeira do dia + duas missões.
    assert XPResult.query.one().units == (30+30+10+15+25)*UNIT
    assert XPEvent.query.filter_by(season_id=sid, event_type='mission').count() == 2
    assert profile().xp == 1 and profile().lifetime_xp == 111


def test_fechamento_concorrente_com_fracoes_e_avisos_unicos(setup, app):
    c = dict(MANUAL, XP_NOTIFY_END_INTERNAL=True, XP_NOTIFY_RANK_INTERNAL=True,
             XP_TEMPLATE_RANK='{ranking_position} {season_xp}')
    for uid, seconds in [('2', 70), ('3', 110)]:
        sync(setup, [play(duration=seconds)], c, uid)
    sid = seasons.current().id
    seasons.reset(c, True, sid)
    assert Task.query.count() == 0
    for uid in ('2', '3'):
        sync(setup, [play(2, 120, TS)], c, uid)
    barrier = Barrier(2)

    def worker(i):
        with app.app_context():
            barrier.wait(timeout=10)
            return closing.finalize(sid, c)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(worker, range(2))) == [False, True]
    db.session.remove()
    assert [r.media_user_id for r in XPResult.query.order_by(XPResult.position)] == ['3', '2']
    notices = [json.loads(t.payload) for t in Task.query.filter_by(name='xp_notice')]
    assert len(notices) == 4
    assert sorted(n['text'] for n in notices if n['kind'] == 'RANK') == ['1 1', '2 1']
    assert db.session.get(XPSeason, sid).participants == 2
    assert profile().xp == 2 and profile().lifetime_xp == 3


def test_forcar_exige_admin_confirmacao_e_numero_de_pendencias(setup, client):
    sync(setup, [play()], MANUAL)
    sid = seasons.current().id
    seasons.reset(MANUAL, True, sid)
    request = dict(action='finalize', season=sid, confirm=True, pending=1, force=True)
    url = '/api/xp/maintenance'
    _autenticar(client, 2, 'user')
    assert client.post(url, json=request).status_code == 403
    assert client.get(f'/api/xp/closing/{sid}').status_code == 403


def test_forcar_valida_pendencias_e_registra_auditoria(setup, client):
    sync(setup, [play()], MANUAL)
    sid = seasons.current().id
    seasons.reset(MANUAL, True, sid)
    request = dict(action='finalize', season=sid, confirm=True, pending=1, force=True)
    url = '/api/xp/maintenance'
    _autenticar(client, 1, 'admin')
    assert client.post(url, json=dict(request, force=False)).status_code == 400
    assert client.post(url, json=dict(request, confirm=False)).status_code == 400
    assert client.post(url, json=dict(request, pending=0)).status_code == 409
    assert client.post(url, json=request).status_code == 202
    assert AuditLog.query.filter_by(acao='xp.finalize').one().alvo_id == str(sid)
    maintenance.run_task()
    assert client.get('/api/xp/seasons').json['rows'][0]['forced_pending'] == 1
    assert client.post(url, json=request).status_code == 409
    assert XPResult.query.one().units == UNIT
    closing.process(MANUAL, lambda *args: pytest.fail("Não repetir temporada forçada"))


@pytest.mark.parametrize('invalid', [-1, 721, True, 'NaN', 1.5])
def test_tolerancia_invalida(invalid):
    with pytest.raises(ValueError):
        validate({'XP_SEASON_CLOSING_GRACE_HOURS': invalid}, {})


def test_migracao_incremental_preserva_classificacao_anterior(tmp_path):
    import sqlite3
    from tests.test_arranque_migracoes import executar

    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', '924cf02a1d71')
    path = tmp_path / 'app_data.db'
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO xp_seasons
            (id, name, start_date, end_date, status, created_at, closed_at, participants, rewards_processed)
            VALUES (5, 'Agosto', '2026-08-01', '2026-09-01', 'closed', '2026-08-01', '2026-09-01', 1, 1)""")
        conn.execute("""INSERT INTO xp_results (season_id, media_user_id, position, units, level)
                        VALUES (5, '2', 1, ?, '{}')""", (UNIT+1,))
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT status, final_sync_at, forced_pending, closing_levels FROM xp_seasons'
                            ).fetchone() == ('closed', None, None, None)
        assert conn.execute('SELECT season_id, position, units FROM xp_results').fetchall() == [(5, 1, UNIT+1)]
        assert conn.execute('SELECT COUNT(*) FROM xp_closing_sync').fetchone() == (0,)
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_falha_ao_enfileirar_aviso_reverte_classificacao(setup, monkeypatch):
    sync(setup, [play()], MANUAL)
    sid = seasons.current().id
    seasons.reset(MANUAL, True, sid)
    sync(setup, [play()], MANUAL)
    # A última conferência terminou depois da confirmação do administrador.
    with pytest.raises(ValueError):
        closing.finalize(sid, MANUAL, force=True, expected=1)
    with monkeypatch.context() as patch:
        patch.setattr(closing.notices, 'queue', Mock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            closing.finalize(sid, MANUAL)
    db.session.remove()
    assert not XPResult.query.count() and not Task.query.count()
    assert db.session.get(XPSeason, sid).status == 'closing'
    assert closing.finalize(sid, MANUAL)
    assert XPResult.query.one().units == UNIT


def test_sessao_sem_inicio_aguarda_e_nao_duplica_xp(setup, monkeypatch):
    sync(setup, [], MANUAL)
    sid = seasons.current().id
    seasons.reset(MANUAL, True, sid)

    class Source(History):
        def xp_activity(self):
            return dict(sessions=[dict(user_id=2, started='0')])

    closing.process(MANUAL, lambda uid, name: sync(setup, Source([play()]), MANUAL, uid))
    assert XPClosingSync.query.one().failure == 'active' and not XPResult.query.count()
    assert profile().lifetime_xp == 1
    clock(monkeypatch, NOW + timedelta(minutes=16))
    closing.process(MANUAL, lambda uid, name: sync(setup, [play(), play(2, 180)], MANUAL, uid))
    assert XPResult.query.one().units == 4*UNIT
    assert profile().lifetime_xp == 4 and XPEvent.query.count() == 2


class ActivityHistory(History):
    def __init__(self, sessions, rows=()):
        super().__init__(rows)
        self.sessions = sessions

    def xp_activity(self):
        return {'sessions': self.sessions}


@pytest.mark.parametrize('owner', [2, None, 'temp'])
@pytest.mark.parametrize('offset,blocked', [(-1, True), (0, False), (900, False), (None, True)])
def test_fechamento_usa_inicio_e_preserva_marcador_sem_identificacao(setup, monkeypatch, owner, offset, blocked):
    config = dict(MANUAL, XP_NOTIFY_END_INTERNAL=True, XP_NOTIFY_RANK_INTERNAL=True)
    sync(setup, [play()], config)
    sid = seasons.current().id
    seasons.reset(config, True, sid)
    clock(monkeypatch, NOW + timedelta(minutes=20))
    session = dict(started='0', date=TS+offset if offset is not None else None)
    if owner is not None:
        session['user_id'] = owner
    api = ActivityHistory([session], [play()])

    def run():
        closing.process(config, lambda uid, name: sync(setup, api, config, uid))

    run()
    assert XPClosingSync.query.count() == int(blocked)
    assert XPResult.query.count() == int(not blocked)
    if owner != 2 or offset is None:
        assert profile().xp_last_sync_at == min(TS, TS+(offset or 0))
    if blocked:
        assert XPClosingSync.query.one().failure == 'active'
        assert not closing.finalize(sid, config)
    api.sessions = [dict(user_id=3, started=TS-1)]
    clock(monkeypatch, NOW + timedelta(minutes=36))
    run()
    run()
    assert not closing.finalize(sid, config)
    assert XPResult.query.one().units == UNIT and profile().lifetime_xp == 1
    assert Task.query.filter_by(name='xp_notice').count() == 2
    assert not XPClosingSync.query.count()


def test_fechamento_separa_temporadas_e_considera_todas_as_sessoes(setup, monkeypatch):
    sync(setup, [play()], MANUAL)
    current = seasons.current()
    sid = current.id
    old = XPSeason(name='Anterior', status='closing', start_date=current.start_date-timedelta(days=30),
                   end_date=current.start_date, final_sync_at=current.start_date)
    db.session.add(old)
    db.session.flush()
    previous = old.id
    db.session.add(XPClosingSync(season_id=previous, media_user_id='2', next_attempt=old.end_date))
    db.session.commit()
    seasons.reset(MANUAL, True, sid)
    clock(monkeypatch, NOW + timedelta(minutes=20))
    api = ActivityHistory([dict(user_id=2, started=TS+60), dict(started=TS-60), dict(started=True)])
    sync(setup, api, MANUAL)
    assert XPClosingSync.query.count() == 2
    api.sessions.pop()
    sync(setup, api, MANUAL)
    assert XPClosingSync.query.one().season_id == sid
    assert closing.finalize(previous, MANUAL) and not closing.finalize(sid, MANUAL)
    api.sessions = [dict(user_id=2, started=TS+60)]
    api.rows = [play(), play(2, 120, TS-120)]
    sync(setup, api, MANUAL)
    assert closing.finalize(sid, MANUAL) and not closing.finalize(previous, MANUAL)
    assert XPResult.query.one().units == 3*UNIT and profile().lifetime_xp == 3
    assert XPSeason.query.filter_by(status='closed').count() == 2
