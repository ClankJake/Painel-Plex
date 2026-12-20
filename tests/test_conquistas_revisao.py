"""Regressões da revisão independente do PR 65."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from filelock import Timeout

from app.config import load_or_create_config
from app.extensions import db
from app.models import (AchievementPlay, AchievementState, AuditLog, Notification, Task,
                        UnlockedAchievement as Medal, UserProfile, XPEvent, XPSeason)
from app.services.achievements import admin, hub, service
from app.services.achievements.evaluator import metrics, normalize
from app.services.achievements.rarity import report
from app.services.xp.intervals import epoch
from tests.test_conquistas import DAY, NOW, TS, Source, evaluate, films, play, setup, sync
from tests.test_conquistas_p3 import BASE, BRONZE, TOOLS, login

pytestmark = pytest.mark.integration
ONE = dict(ACHIEVEMENT_MOVIE_MARATHON_BRONZE=1)
DAILY = dict(ONE, ACHIEVEMENT_PERIODS={'movie_marathon':'day'}, ACHIEVEMENT_RECURRING=['movie_marathon'])


@pytest.mark.parametrize('seconds', [1, 5, 10, 30])
def test_pulo_para_creditos(setup, seconds):
    row = play(duration=seconds, percent_complete=100, added_at=TS-4000, directors=['Ana'], year=2020)
    assert evaluate(row)['movie_marathon'] == 0
    assert not any(evaluate(row).values())
    assert not evaluate(dict(row, media_type='episode'))['series_binger']
    assert not sync([row], **ONE)
    assert not XPEvent.query.count()


def test_duracao_comprovada_e_fallback():
    assert not evaluate(play(duration=30, runtime=7200, percent_complete=100, view_offset=7200000))['movie_marathon']
    assert evaluate(play(duration=30, runtime=30, percent_complete=100, media_type='episode'))['series_binger']
    assert evaluate(play(duration=850, runtime=1000))['movie_marathon']
    assert not evaluate(play(duration=8499, runtime=10000, percent_complete=100, date=TS-10000))['movie_marathon']
    assert not evaluate(play(duration=850, runtime=1000, percent_complete=84.99))['movie_marathon']
    assert not evaluate(play(duration=1200, percent_complete=None))['movie_marathon']
    assert not evaluate(play(), ACHIEVEMENT_UNKNOWN_SECONDS=901)['movie_marathon']
    assert not evaluate(play(view_offset=7000000))['movie_marathon']


def test_metadados_recuperados(setup):
    row = play(duration=120, percent_complete=100)
    assert not sync([row], **ONE)
    assert sync([dict(row, runtime=120)], **ONE) == {BRONZE}
    assert AchievementPlay.query.count() == XPEvent.query.count() == 1


@pytest.mark.parametrize('tz', ['UTC', 'America/Sao_Paulo'])
@pytest.mark.parametrize('day', ['2026-06-01','2026-06-06','2027-01-01'])
@pytest.mark.parametrize('before', [60, 3000, 3200])
def test_instante_da_conclusao(tz, day, before):
    zone = ZoneInfo(tz)
    at = datetime.fromisoformat(day).replace(tzinfo=zone).astimezone(ZoneInfo('UTC')).replace(tzinfo=None)
    rows = [normalize(play(date=epoch(at)-before, duration=3600, runtime=3600,
                           percent_complete=100, view_offset=3600000), 'tautulli')]
    previous = metrics(rows, at-DAY, at, {}, zone)
    current = metrics(rows, at, at+DAY, {}, zone)
    assert (previous['movie_marathon'], current['movie_marathon']) == (
        int(before >= 3060), int(before < 3060))
    if day == '2026-06-06':
        assert current['weekend_seconds'] == 3600-before


def test_retomada_em_outro_dia_sem_dupla_concessao(setup):
    sync([], NOW-DAY, **DAILY)
    rows = [play(date=TS-70000, duration=500, runtime=1000, percent_complete=50, view_offset=500000),
            play(2, rating_key='1', date=TS-500, duration=350, runtime=1000, view_offset=850000)]
    assert sync(rows, **DAILY) == {BRONZE}
    sync(rows, NOW+DAY, **DAILY)
    assert Medal.query.one().criteria['start'] == '2026-06-10T00:00:00Z'
    assert XPEvent.query.count() == 1


@pytest.mark.parametrize('correction', [dict(is_trailer=True), dict(removed=True), dict(is_extra=True),
                                        dict(percent_complete=50), dict(runtime=7200), dict(duration=5)])
def test_correcao_confirmada(setup, correction):
    sync(films(5))
    rows = films(10)
    rows[0].update(correction)
    for _ in range(2):
        assert sync(rows) == {BRONZE}
        assert AchievementState.query.one().progress['movie_marathon']['value'] == 9
        assert XPEvent.query.count() == 1 and UserProfile.query.one().lifetime_xp == 25


def test_fonte_incompleta_nao_invalida(setup):
    sync(films(5))
    api = Source()
    for data in [dict(data=[], unavailable=True), dict(data=[dict(play(), removed=True)], recordsFiltered=2)]:
        api.get_history = lambda **kw: data
        with pytest.raises(ValueError):
            service.sync(api, '2', 'ana', {}, NOW+DAY)
    sync([])
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 5


def task():
    db.session.expire_all()
    return json.loads(Task.query.filter_by(name='achievement_auto').order_by(Task.created_at.desc()).first().result)


def test_reduz_consultas_sem_xp(setup, monkeypatch):
    api = Source()
    config = dict(XP_ENABLED=False)
    service.run_batch(api, config)
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+timedelta(minutes=30))
    service.run_batch(api, config)
    assert len(api.calls) == 1 and task()['inactive'] == 1
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+timedelta(hours=6))
    service.run_batch(Source(films(5)), config)
    assert Medal.query.count() == 1 and not XPEvent.query.count()


def test_concorrencia_nao_e_sucesso(setup, monkeypatch):
    setup.set_user_profile('3', dict(username='bia'))
    original = service.sync

    def locked(api, uid, *args, **kwargs):
        if uid == '2':
            raise Timeout('local')
        return original(api, uid, *args, **kwargs)

    monkeypatch.setattr(service, 'sync', locked)
    service.run_batch(Source(films(5)), {})
    result = task()
    assert Task.query.one().progress_current == 1
    assert result['deferred'] == result['changed'] == 1 and result['pending']


def test_retencao_simulada_e_real(setup):
    from app.services.achievements import retention
    sync(films(5))
    now = NOW+100*DAY
    cfg = dict(ACHIEVEMENT_RETENTION_DAYS=45)
    assert retention.inspect(cfg, now)['eligible'] == 0
    sync([], now, **cfg)
    assert retention.inspect(cfg, now)['eligible'] == 5
    from app.models import XPClosingSync
    season = XPSeason(name='A', start_date=NOW-DAY, end_date=NOW+DAY, status='closed')
    db.session.add(season)
    db.session.flush()
    pending = XPClosingSync(season_id=season.id, media_user_id='2', next_attempt=now)
    db.session.add(pending)
    db.session.commit()
    assert retention.maintain(cfg, now) == 0
    db.session.delete(pending)
    db.session.commit()
    assert retention.inspect(cfg, now)['eligible'] == 5
    assert retention.maintain({}, now) == 0
    assert retention.maintain(cfg, now) == 5
    assert retention.maintain(cfg, now) == 0
    sync(films(5)+[play(6, date=epoch(now)-1000)], now+DAY, **cfg)
    assert AchievementPlay.query.filter_by(archived=True).count() == 5
    admin.recalculate(db.session, db.session.get(UserProfile, '2'), cfg, now+DAY,
                      dict(action='recalculate', pay=True), dict(issues=0, existing=0, units=0, eligible=0, added=0))
    db.session.commit()
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 1
    assert Medal.query.count() == XPEvent.query.count() == 1


def test_revogacao_individual_e_bloqueio(setup, client):
    login(client, '1', 'admin')
    for n in range(3):
        sync([play(n+1, date=TS+n*86400-1000)], NOW+n*DAY, **DAILY)
    rows = Medal.query.order_by(Medal.id).all()
    assert len(rows) == 3
    data = dict(uid='2', medal=BRONZE, reason='Conferência', occurrence=rows[1].id, scope=rows[1].scope)
    assert client.post(TOOLS, json=dict(data, action='revoke_one')).status_code == 200
    assert [bool(m.revoked_at) for m in Medal.query.order_by(Medal.id)] == [False, True, False]
    assert report({})['medals'][BRONZE]['holders'] == 1
    assert hub.summary('2', DAILY)['count'] == 1
    setup.set_user_profile('3', dict(username='bia'))
    assert client.post(TOOLS, json=dict(data, uid='3', action='restore_one')).status_code == 400
    sync([play(4, date=TS+3*86400-1000)], NOW+3*DAY, **DAILY)
    assert XPEvent.query.count() == 4
    assert client.post(TOOLS, json=dict(data, action='restore_one')).status_code == 200
    for action in ('revoke_all','restore_all','block','unblock'):
        args = dict(uid='2', medal=BRONZE, reason='Teste', action=action)
        if action.endswith('_all'):
            assert client.post(TOOLS, json=args).status_code == 400
        assert client.post(TOOLS, json=dict(args, confirm=True)).status_code == 200
        if action == 'block':
            sync([play(5, date=TS+4*86400-1000)], NOW+4*DAY, **DAILY)
            assert XPEvent.query.count() == 4
    sync([play(5, date=TS+4*86400-1000)], NOW+4*DAY, **DAILY)
    assert Medal.query.count() == XPEvent.query.count() == 5
    assert AuditLog.query.filter(AuditLog.acao.like('conquistas.%')).count() == 6


def test_criterios_e_teto(setup, client, monkeypatch):
    login(client)
    sync(films(22), XP_PROTECT=True, XP_DAILY=120)
    monkeypatch.setattr('app.blueprints.api.achievements.load_or_create_config',
                        lambda: dict(ACHIEVEMENT_MOVIE_MARATHON_GOLD=30))
    html = client.get(BASE+'mine').get_json()['html']
    for text in ['20 filmes','22 filmes','30 filmes','130 XP','150 XP','20 XP','Meta na época']:
        assert text in html


def test_recorrencia_renova(setup, monkeypatch):
    sync(films(20), **DAILY)
    sync([], NOW+DAY, **DAILY)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW+DAY)
    data = hub.summary('2', DAILY)
    card = data['cards'][0]
    assert card['status'] != 'complete' and card['target']['tier'] == 'bronze'
    assert card['best']['tier'] == 'gold' and data['count'] == 3


@pytest.mark.parametrize('period', ['day','week','month','season','periodic'])
@pytest.mark.parametrize('before', [60, 3200])
def test_recupera_periodos_sem_transferir_conclusao(setup, period, before):
    boundary = datetime(2026, 6, 1)
    if period == 'season':
        db.session.add_all([
            XPSeason(name='A', start_date=boundary-10*DAY, end_date=boundary, status='closed'),
            XPSeason(name='B', start_date=boundary, end_date=boundary+10*DAY, status='active', active=1)])
        db.session.commit()
    cfg = dict(DAILY, ACHIEVEMENT_PERIOD_DAYS=1, ACHIEVEMENT_PERIODS={'movie_marathon':period})
    sync([], boundary-timedelta(hours=2), **cfg)
    rows = [play(date=epoch(boundary)-before, duration=3600, runtime=3600, percent_complete=100)]
    for _ in range(2):
        sync(rows, boundary+timedelta(hours=2), **cfg)
    medal = Medal.query.one()
    assert medal.criteria['end' if before > 3060 else 'start'] == boundary.isoformat()+'Z'
    assert XPEvent.query.count() == 1


@pytest.mark.parametrize('error,field', [(TimeoutError, 'timeouts'), (RuntimeError, 'temporary'), (TypeError, 'permanent')])
def test_relatorio_tentativas(setup, monkeypatch, error, field):
    api = Source()
    original = service.sync
    calls = []

    def fail(*args, **kwargs):
        calls.append(1)
        raise error('privado')

    monkeypatch.setattr(service, 'sync', fail)
    service.run_batch(api, {})
    result = task()
    assert len(calls) == (1 if field == 'permanent' else 2)
    assert result[field] == result['failed'] == result['found'] == 1
    assert result['processed'] == 0 and Task.query.one().status == 'failed'
    assert 'privado' not in Task.query.one().result
    monkeypatch.setattr(service, 'sync', original)
    service.run_batch(Source(films(5)), {})
    result = task()
    assert result['new'] == result['received'] == 5
    assert result['medals'] == result['queries'] == result['changed'] == 1
    assert result['units'] == 25*60000000


def test_20_contas_e_recuperacao_na_mesma_execucao(setup, monkeypatch):
    cfg = dict(XP_ENABLED=False)
    for n in range(3, 22):
        setup.set_user_profile(str(n), dict(username=f'teste-{n}'))
    api = Source()
    service.run_batch(api, cfg)
    assert len(api.calls) == 20
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+timedelta(minutes=30))
    service.run_batch(api, cfg)
    assert task()['inactive'] == 20 and len(api.calls) == 20
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+DAY)
    api = Source(films(5))
    api.fail = 0
    get = api.get_history

    def recover(**kwargs):
        try:
            return get(**kwargs)
        finally:
            api.fail = None

    api.get_history = recover
    service.run_batch(api, cfg)
    assert len(api.calls) == 21 and task()['retries'] == 1
    assert task()['processed'] == task()['found'] == 20 and task()['failed'] == 0
    assert Medal.query.count() == 20


def test_retencao_preserva_temporada_e_recusa_usuario(setup, client):
    from app.services.achievements import retention
    sync(films(5))
    now = NOW+100*DAY
    sync([], now)
    db.session.add(XPSeason(name='A', start_date=NOW-DAY, end_date=now+DAY, status='active', active=1))
    db.session.commit()
    assert retention.maintain(dict(ACHIEVEMENT_RETENTION_DAYS=1), now) == 0
    login(client)
    url = BASE+'retention?days=1'
    assert client.get(url).status_code == 403
    login(client, '1', 'admin')
    assert 'Evidências armazenadas' in client.get(url).get_json()['html']


def test_historico_paginado_individual_e_legado(setup, client, monkeypatch):
    for n in range(11):
        sync([play(n+1, date=TS+n*86400-1000)], NOW+n*DAY, **DAILY)
    login(client)
    base = BASE+'mine/history?category=movie_marathon'
    first = client.get(base).get_json()
    assert first['more'] and first['html'].count('<article') == 10
    assert client.get(base+'&page=1').get_json()['html'].count('<article') == 1
    setup.set_user_profile('3', dict(username='bia'))
    login(client, '3')
    assert not client.get(base+'&uid=2').get_json()['html'].strip()
    setup.add_unlocked_achievements('3','bia',[dict(id=BRONZE)])
    html = client.get(base).get_json()['html']
    assert 'Critérios originais indisponíveis' in html and 'Meta na época' not in html
    assert 'Sem registro de recompensa' in html


def test_teto_bonus_e_limite_total_sem_recalcular(setup, client):
    sync(films(22), XP_PROTECT=True, XP_DAILY=600, XP_DAILY_BONUS=40)
    login(client)
    rows = client.get(BASE+'mine/history?category=movie_marathon').get_json()['html']
    for label in ['XP recebido · 0 XP','XP limitado · 150 XP','XP limitado · 60 XP',
                  'XP recebido · 15 XP','O limite diário de bônus foi atingido.']:
        assert label in rows
    assert 'O limite diário de XP foi atingido.' not in rows
    assert '210' in Notification.query.one().message
    event = XPEvent.query.filter_by(total_units=0).one()
    event.details = {k:v for k,v in event.details.items() if k != 'limits'}
    db.session.commit()
    assert 'O extrato não identifica' in client.get(BASE+'mine').get_json()['html']


def test_sem_credito_ou_sem_dados_sao_estados_diferentes(setup, client):
    sync(films(5), ACHIEVEMENT_REWARDS_ENABLED=False)
    login(client,'1','admin')
    assert client.post(TOOLS,json=dict(action='grant',uid='2',medal='night_owl_bronze',reason='Manual')).status_code == 200
    login(client)
    html = client.get(BASE+'mine').get_json()['html']
    assert 'Recompensa desativada' in html and 'Concessão manual sem recompensa' in html
    assert 'XP limitado' not in html


@pytest.mark.parametrize('minutes,expected', [(20,0), (0,1)])
def test_avanco_local_da_janela_sem_xp(setup, monkeypatch, minutes, expected):
    at = datetime(2026, 6, 10, 23, 50)
    cfg = dict(XP_ENABLED=False)
    sync([play(date=epoch(at-29*DAY-timedelta(minutes=minutes)))], at, **cfg)
    monkeypatch.setattr(service,'agora_utc',lambda: at+timedelta(minutes=30))
    api = Source()
    service.run_batch(api, cfg)
    assert not api.calls and task()['changed'] == 1
    assert AchievementState.query.one().progress['movie_marathon']['value'] == expected
    assert AchievementState.query.one().through == at


def test_corrige_evento_invalido_uma_vez_e_restaura(setup):
    service.run_batch(Source(films(5)), {})
    bad = dict(films(5)[0], is_extra=True)
    for expected in (1, 0):
        service.run_batch(Source([bad]), {})
        assert task()['invalidated'] == expected
        assert AchievementState.query.one().progress['movie_marathon']['value'] == 4
    service.run_batch(Source(films(5)), {})
    assert task()['corrected'] == 1 and XPEvent.query.count() == 1


def test_migracao_p3_preserva_bloqueios_e_extrato(tmp_path):
    import sqlite3
    from tests.test_arranque_migracoes import executar
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'd81fe447a630')
    with sqlite3.connect(tmp_path/'app_data.db') as conn:
        conn.executescript("""
            INSERT INTO user_profiles(media_user_id,username,status,screen_limit,hide_from_leaderboard,lifetime_xp,xp)
                VALUES ('2','ana','active',2,0,1234,203);
            INSERT INTO xp_seasons(id,name,start_date,end_date,status,active,created_at,participants,rewards_processed)
                VALUES (33,'A','2026-01-01','2026-07-01','active',1,'2026-01-01',1,0);
            INSERT INTO xp_events(media_user_id,source,event_id,event_type,watch_seconds,completed,estimated,base_units,bonus_units,total_units,season_units,season_id,occurred_at,created_at,rule_version)
                VALUES ('2','xp','medal','achievement',0,0,0,0,1500000000,1500000000,0,33,'2026-01-02','2026-01-02','2');
            INSERT INTO unlocked_achievements(media_user_id,username,achievement_id,unlocked_at,scope,origin,xp_event_id,revoked_at,revocation_reason)
                VALUES ('2','ana','movie_marathon_bronze','2026-01-02','once','tautulli','medal','2026-02-02','Teste');
            INSERT INTO audit_logs(acao,ator,alvo_tipo,alvo_id,timestamp) VALUES
                ('conquistas.revoke','Dona','conquista','2','2026-02-02');
            INSERT INTO achievement_plays(media_user_id,event_id,started,evidence) VALUES ('2','e1',1000,'{"start":1000}');
        """)
        conn.commit()

        def snapshot():
            return [conn.execute('SELECT * FROM '+name).fetchall() for name in (
                'user_profiles','xp_seasons','xp_events','unlocked_achievements','audit_logs','notifications')]

        before = snapshot()
        for _ in range(2):
            executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
            assert snapshot() == before
            assert conn.execute('SELECT * FROM achievement_blocks').fetchall() == [('2', BRONZE)]
            assert conn.execute('SELECT evidence,archived FROM achievement_plays').fetchall() == [('{"start":1000}',0)]
            assert conn.execute('SELECT version_num FROM alembic_version').fetchall() == [('ef54c3aa31bf',)]
            assert conn.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_atividade_compartilhada_e_adiamento_de_sessao(setup):
    class Tautulli(Source):
        snapshots = 0

        def xp_activity(self):
            self.snapshots += 1
            return dict(sessions=[dict(user_id='3', started=TS-300)])

    for n in range(3, 22):
        setup.set_user_profile(str(n), dict(username=f'teste-{n}'))
    api = Tautulli()
    service.run_batch(api, {})
    assert api.snapshots == 1 and task()['queries'] == 21
    assert db.session.get(AchievementState, '3').through == NOW-timedelta(minutes=5)
    assert db.session.get(AchievementState, '2').through == NOW


def test_cancelamento_de_bloqueio_nao_restaura_ocorrencia(setup, client):
    login(client, '1', 'admin')
    sync([play()], **DAILY)
    row = Medal.query.one()
    data = dict(uid='2', medal=BRONZE, occurrence=row.id, scope=row.scope, reason='Revisão')
    assert client.post(TOOLS, json=dict(data, action='revoke_one', scope='outro')).status_code == 400
    for action in ('revoke_one','block','unblock'):
        assert client.post(TOOLS, json=dict(data, action=action)).status_code == 200
    sync([play()], **DAILY)
    assert Medal.query.one().revoked_at
    sync([play(2,date=TS+86400-900)], NOW+DAY, **DAILY)
    assert len(setup.get_unlocked_achievements('2')) == 1
    assert XPEvent.query.count() == 2
    login(client)
    assert client.post(TOOLS, json=dict(data, action='restore_one')).status_code == 403
    assert 'Revisão' not in client.get(BASE+'mine/history?category=movie_marathon').get_json()['html']


def test_dados_parciais_nao_confirmam_invalidacao(setup):
    sync(films(5))
    sync([dict(row_id=1, runtime=1200)])
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 5


def test_perfil_antigo_nao_inventa_meta(setup):
    from app.services.achievements.progress import read
    setup.add_unlocked_achievements('2', 'ana', [dict(id=BRONZE)])
    result = read('2', ONE, setup)
    assert result['achievements'][0]['description'] == 'Critérios originais indisponíveis.'


def test_recuperacao_multimes_preserva_retomada(setup):
    sync([], NOW-100*DAY, **DAILY)
    rows = [play(n, date=TS-n*86400-1000) for n in (1, 40, 80)]
    for _ in range(2):
        sync(rows, **DAILY)
    assert Medal.query.count() == XPEvent.query.count() == 3
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 0


@pytest.mark.parametrize('corrected', [{'Type': 'Trailer'}, {'Type': 'Movie', 'ExtraType': 'BehindTheScenes'}])
def test_jellyfin_reclassifica_extra_sem_alterar_estatisticas(corrected):
    from app.services.achievements.metadata import projection
    from app.services.media_server.jellyfin.stats_api import JellyfinStatsApi
    api = object.__new__(JellyfinStatsApi)
    plays = [dict(item_id='1', user_id='2', quando=NOW, segundos=120, tipo='Movie')]
    data = projection(dict(corrected, RunTimeTicks=1200000000))
    row, = api._traduzir(plays, strict=True, metadata=lambda ids, load: {'1': data})
    assert not normalize(row, 'reporting')
    original, = api._traduzir([dict(plays[0], item=data)], strict=True)
    assert original['media_type'] == 'movie' and 'is_extra' not in original
