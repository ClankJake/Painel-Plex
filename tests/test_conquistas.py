"""P1. Ao atingir Ouro direto, as três medalhas ficam e só o Ouro avisa."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app import extensions, scheduler
from app.models import (AchievementState, AchievementPlay, Notification, Task, UnlockedAchievement,
                        UserProfile, XPSeason)
from app.services.achievements import service
from app.services.achievements.definitions import windows
from app.services.achievements.evaluator import metrics, normalize
from app.services.stats_manager import StatsManager
from app.services.xp.intervals import epoch
from tests.test_estatisticas_sem_perfil import _autenticar

NOW = datetime(2026, 6, 10, 18)
DAY = timedelta(days=1)
TS = epoch(NOW)
BR = ZoneInfo('America/Sao_Paulo')
pytestmark = pytest.mark.integration


def play(n=1, **changes):
    row = dict(rating_key=str(n), row_id=n, media_type='movie', duration=900,
               percent_complete=85, title='Mesmo título', date=TS-3600*n)
    return dict(row, **changes)


def evaluate(*items, **config):
    rows = [row for item in items if (row := normalize(item, 'tautulli'))]
    return metrics(sorted(rows, key=lambda r: r['start']), NOW-30*DAY, NOW, config, BR)


def local(at):
    return int(datetime.fromisoformat(at).replace(tzinfo=BR).timestamp())


@pytest.mark.parametrize('duration', [0, -1, None, 'x', 'NaN', 1.4, float('inf'), False])
def test_duracao_invalida(duration):
    assert not any(evaluate(play(duration=duration)).values())


@pytest.mark.parametrize('change', [
    dict(percent_complete=84.99), dict(percent_complete=101), dict(percent_complete='nan'),
    dict(percent_complete=None), dict(rating_key=None), dict(estimated=True), dict(removed=True),
    dict(media_type='trailer'), dict(extra_type='clip'), dict(media_type='track'),
    dict(runtime=7200), dict(date=None), dict(stopped=TS-3599), dict(state='playing')])
def test_nao_inventa_conclusao(change):
    assert evaluate(play(**change))['movie_marathon'] == 0


def test_percentual_minimo_e_identidade_sem_titulo():
    a = play()
    b = play(2, rating_key='1')
    c = play(3, media_type='episode')
    d = play(4, media_type='episode', rating_key='3')
    result = evaluate(a, a, b, c, d, play(5))
    assert result['movie_marathon'] == 2 and result['series_binger'] == 1
    assert evaluate(a, ACHIEVEMENT_COMPLETION_PERCENT=86)['movie_marathon'] == 0
    assert not result['director_fan'] and not result['time_traveler'] and not result['pioneer']


def test_retomada_desconta_sobreposicao_no_relogio_e_na_midia():
    a = play(date=TS-2000, duration=500, runtime=1000, percent_complete=50, view_offset=500000)
    b = play(2, date=TS-1500, rating_key='1', duration=350, runtime=1000, view_offset=850000)
    assert evaluate(a, b)['movie_marathon'] == 1
    assert not evaluate(a, dict(b, date=TS-1501))['movie_marathon']
    assert not evaluate(a, dict(b, view_offset=849000))['movie_marathon']
    a.pop('view_offset')
    b.pop('view_offset')
    assert not evaluate(a, b)['movie_marathon']
    assert evaluate(dict(a, reference_id=1), dict(b, reference_id=1))['movie_marathon'] == 1


@pytest.mark.parametrize('hour,expected', [('01:59:59', 0), ('02:00', 1), ('04:59:59', 1), ('05:00', 0)])
def test_coruja_brasilia(hour, expected):
    row = play(date=local('2026-06-08T'+hour))
    assert evaluate(row)['night_owl'] == expected
    assert not evaluate(dict(row, duration=899))['night_owl']
    assert evaluate(row, ACHIEVEMENT_OWL_START=1, ACHIEVEMENT_OWL_END=6)['night_owl'] == 1
    assert not evaluate(row, ACHIEVEMENT_SESSION_MINUTES=16)['night_owl']


@pytest.mark.parametrize('date,ratio', [('05', 0.75), ('07', 0.25)])
def test_sexta_para_sabado_e_domingo_para_segunda(date, ratio):
    row = play(date=local(f'2026-06-{date}T23:45'), duration=3600)
    result = evaluate(row, row)
    assert result['weekend_warrior'] == ratio and result['active_days'] == 2


def test_virada_dia_semana_mes(monkeypatch):
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    at = datetime(2026, 6, 1, 3)
    before = windows({}, at-timedelta(seconds=1), [])
    after = windows({}, at, [])
    for name in ['day', 'week', 'month']:
        assert before[name][1] == after[name][0] == at
    assert after['periodic'] == (at - 29*DAY, at + DAY)


class Source:
    is_configured = True

    def __init__(self, rows=()):
        self.rows = list(rows)
        self.calls = []
        self.fail = None

    def get_history(self, **kwargs):
        self.calls.append(kwargs)
        start = kwargs.get('start', 0)
        if self.fail == start:
            raise TimeoutError
        return dict(data=self.rows[start:start+kwargs.get('length', 10000)], recordsFiltered=len(self.rows))

    def image_payload(self, *args):
        return None

    def get_recently_added(self, **kwargs):
        return {}


@pytest.fixture
def setup(data_manager, config_file, monkeypatch):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='', ADMIN_USER='')
    data_manager.set_user_profile('2', dict(username='ana'))
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW)
    extensions.cache.clear()
    yield data_manager
    extensions.cache.clear()


def sync(rows, now=NOW, **config):
    service.sync(Source(rows), '2', 'ana', config, now)
    return {m.achievement_id for m in UnlockedAchievement.query.all()}


def films(n):
    return [play(i+1, date=TS-1800*(i+1)) for i in range(n)]


def test_abaixo_da_meta_e_sem_atividade(setup):
    assert sync([]) == sync(films(4)) == set()
    assert Notification.query.count() == 0


def test_progressao_cumulativa_e_sem_downgrade(setup):
    expected = set()
    for count, tier in [(5, 'bronze'), (10, 'silver'), (20, 'gold')]:
        expected.add('movie_marathon_'+tier)
        assert sync(films(count)) == expected
        assert Notification.query.count() == len(expected)
    assert sync([], NOW+40*DAY) == expected
    assert Notification.query.count() == 3


def test_ouro_direto_unico_aviso_e_criterio_original(setup):
    expected = {'movie_marathon_'+t for t in ('bronze', 'silver', 'gold')}
    assert sync(films(25)) == sync(films(25)) == expected
    notice = Notification.query.one()
    assert notice.media_user_id == '2' and 'Ouro' in notice.message
    assert sync([], NOW+31*DAY, ACHIEVEMENT_MOVIE_MARATHON_GOLD=100) == expected
    medal = UnlockedAchievement.query.filter_by(achievement_id='movie_marathon_gold').one()
    assert medal.criteria['goal'] == 20 and medal.criteria['days'] == 30
    assert medal.criteria['start'] == '2026-05-12T00:00:00Z'
    assert Notification.query.count() == 1


def test_varias_categorias(setup, monkeypatch):
    monkeypatch.setenv("TZ", "America/Sao_Paulo")
    movies = [play(i, date=local(f'2026-06-0{i}T03:00'), year=1980+10*i,
                   directors=['Ana'], added_at=local(f'2026-06-0{i}T02:00')) for i in (1, 2, 3)]
    episodes = [dict(row, media_type='episode', row_id=100+i) for i, row in enumerate(films(20))]
    assert {'director_fan_bronze', 'time_traveler_bronze', 'night_owl_bronze', 'pioneer_bronze',
            'series_binger_bronze'} <= sync(movies+episodes)


def test_guerreiro_de_fim_de_semana(setup):
    # O P2 mantém o percentual e exige também três horas no fim de semana.
    saturday = local('2026-06-06T12:00')
    assert not sync([play(date=saturday, duration=10799)])
    assert sync([play(date=saturday, duration=10800)], NOW+DAY) == {'weekend_warrior_bronze'}


def test_janela_sazonal_exclui_fim_e_inclui_inicio(setup, db_session):
    db_session.add(XPSeason(name='Junho', start_date=NOW-DAY, end_date=NOW+DAY, status='active', active=1))
    db_session.commit()
    options = dict(ACHIEVEMENT_PERIODS={'movie_marathon':'season'}, ACHIEVEMENT_MOVIE_MARATHON_BRONZE=1)
    assert not sync([play(date=TS-90000)], **options)
    assert sync([play(2, date=TS-86400)], **options) == {'movie_marathon_bronze'}
    assert UnlockedAchievement.query.one().criteria['period'] == 'season'
    sync([], NOW+DAY, **options)
    assert 'movie_marathon' not in AchievementState.query.one().progress


@pytest.mark.parametrize('visitor', ['2', '3'])
def test_get_de_perfil_e_filtros_somente_leitura(setup, client, visitor, monkeypatch):
    from app.blueprints.api import stats
    setup.set_user_profile('3', dict(username='bia'))
    _autenticar(client, visitor, 'user')
    source = Source(films(25))
    manager = StatsManager(setup, source)
    monkeypatch.setattr(stats, 'stats_manager', manager)
    for days in (7, 30, 90, 365):
        data = client.get(f'/api/statistics/user/2?days={days}').get_json()['details']
        assert data['movie_count'] == 25 and data['achievements'] == []
    assert len({call['after'] for call in source.calls}) == 4
    assert not any(model.query.count() for model in (AchievementState, UnlockedAchievement, Task, Notification))


def test_sem_historico_e_indisponibilidade_conservam_medalhas(setup):
    setup.set_user_profile('2', dict(lifetime_xp=1500))
    sync(films(5))
    source = Source()
    handler = StatsManager(setup, source).stats
    for status in ['empty', 'unavailable']:
        details = handler.get_user_watch_details('2', 'ana')['details']
        assert details['history_status'] == status and details['plays'] == 0
        assert details['level_info']['level_number'] == 3
        assert details['achievement_progress']['movie_marathon']['value'] == 5
        assert {r['id'] for r in details['achievements']} == {'permanent_bronze', 'movie_marathon_bronze'}
        assert all(r['unlocked_at'] == '2026-06-10T18:00:00Z' for r in details['achievements'])
        source.fail = 0
    assert Notification.query.count() == 1


def test_job_automatico_independe_do_painel_e_do_xp(setup, app, monkeypatch):
    source = Source(films(5))
    monkeypatch.setattr(scheduler, '_app', app)
    monkeypatch.setattr(extensions.media_server, 'get_all_users', lambda: [])
    monkeypatch.setattr(scheduler, 'load_or_create_config', lambda: dict(XP_ENABLED=False))
    monkeypatch.setattr(extensions, 'stats_manager', StatsManager(setup, source))
    scheduler.sync_achievements_job()
    assert UnlockedAchievement.query.one().achievement_id == 'movie_marathon_bronze'
    scheduler.sync_achievements_job()
    assert Notification.query.count() == 1 and len(source.calls) == 2
    assert source.calls[1]['after'] > source.calls[0]['after']


def test_paginacao_falha_e_retomada_apos_reinicio(setup):
    sync(films(4))
    source = Source([play(i, duration=0) for i in range(500)] + [play(5)])
    source.fail = 500
    with pytest.raises(TimeoutError):
        service.sync(source, '2', 'ana', {}, NOW+DAY)
    extensions.db.session.remove()
    assert AchievementState.query.one().through == NOW and AchievementPlay.query.count() == 4
    source.fail = None
    service.sync(source, '2', 'ana', {}, NOW+DAY)
    assert [c['start'] for c in source.calls] == [0, 500, 0, 500]
    assert AchievementState.query.one().through == NOW+DAY
    assert UnlockedAchievement.query.one().achievement_id == 'movie_marathon_bronze'


def test_recupera_janela_ja_encerrada_e_atividade_pendente(setup):
    sync([])
    sync(films(5), NOW + 45*DAY)
    assert UnlockedAchievement.query.one().criteria['end'] == '2026-06-11T00:00:00Z'
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 0
    sync([play(9, state='playing', date=TS+45*86400)], NOW+46*DAY)
    assert AchievementState.query.one().through == NOW+45*DAY


def test_falha_individual_tem_uma_repeticao_e_nao_bloqueia_outro_perfil(setup):
    setup.set_user_profile('3', dict(username='bia'))

    class Failure(Source):
        def get_history(self, **kwargs):
            self.fail = 0 if kwargs['user_id'] == '2' else None
            return super().get_history(**kwargs)

    api = Failure(films(5))
    service.run_batch(api, {})
    assert [c['user_id'] for c in api.calls].count('2') == 2
    assert AchievementState.query.one().media_user_id == Notification.query.one().media_user_id == '3'


def test_tautulli_com_metadados_plex_e_estimativa_nativa(setup):
    from app.services.media_server.plex.stats_api import FonteDeEstatisticasDoPlex
    from tests.test_plex_estatisticas import _fonte, _filme
    native, _ = _fonte(entradas=[_filme(viewedAt=str(TS-10000))])
    source = Source([play(10, duration=7650, date=TS-10000)])
    api = FonteDeEstatisticasDoPlex(native._obter_backend, source)
    config = dict(ACHIEVEMENT_MOVIE_MARATHON_BRONZE=1)
    service.sync(native, '77', 'ana', config)
    assert not AchievementPlay.query.count()
    service.sync(api, '2', 'ana', config)
    assert UnlockedAchievement.query.one().achievement_id == 'movie_marathon_bronze'
    assert AchievementPlay.query.one().evidence['runtime'] == 9000


def test_jellyfin_plugin_com_duracao_medida_e_guid(setup):
    from tests.test_jellyfin_estatisticas import GUID, COM_HIFENES, _fonte, _item
    source, _ = _fonte(itens=[_item()], plugin=[
        ['2026-06-10 10:00:00', COM_HIFENES, 'item-1', 'Movie', 'Duna', 'Web', 'TV', 7650, 1]])
    service.sync(source, GUID, 'bia', dict(MEDIA_SERVER_TYPE='jellyfin', ACHIEVEMENT_MOVIE_MARATHON_BRONZE=1))
    assert UnlockedAchievement.query.one().media_user_id == GUID
    assert AchievementState.query.one().source == 'reporting'


def test_janela_configurada_independe_dos_filtros_e_do_cache(setup, monkeypatch):
    api = Source([play(1, date=TS-86400*8), play(2)])
    manager = StatsManager(setup, api)
    monkeypatch.setattr(extensions, 'stats_manager', manager)
    assert not manager.get_user_watch_details('2', 90)['details']['achievements']
    config = dict(ACHIEVEMENT_PERIOD_DAYS=7, ACHIEVEMENT_MOVIE_MARATHON_BRONZE=2)
    service.sync(api, '2', 'ana', config)
    assert not UnlockedAchievement.query.count()
    api.rows.append(play(3))
    service.sync(api, '2', 'ana', config)
    for days in (90, 7, 30):
        data = manager.get_user_watch_details('2', days)['details']
        assert data['achievements'][0]['criteria']['days'] == 7
        assert data['achievement_progress']['movie_marathon']['value'] == 2
    assert Notification.query.count() == 1


def test_retomada_de_sessao_curta_sem_contar_duas_vezes():
    at = local('2026-06-08T02:00')
    a = play(1, duration=600, reference_id='abc', date=at)
    b = play(2, rating_key='1', duration=600, reference_id='abc', date=at+300)
    assert evaluate(a, b)['night_owl'] == 1
    assert not evaluate(a, dict(b, date=at+299))['night_owl']


def test_concorrencia_e_reversao_antes_do_commit(setup, monkeypatch):
    from filelock import Timeout
    from app.locks import trava_por_chave
    with trava_por_chave('achievements', '2'), pytest.raises(Timeout):
        sync(films(5))
    original = service.award

    def fail(*args):
        original(*args)
        raise ValueError('Falha antes de confirmar')

    with monkeypatch.context() as patch:
        patch.setattr(service, 'award', fail)
        with pytest.raises(ValueError, match='Falha antes de confirmar'):
            sync(films(5))
    assert not any(m.query.count() for m in (AchievementState, AchievementPlay, Notification, UnlockedAchievement))
    assert sync(films(5)) == {'movie_marathon_bronze'}


def test_reconciliacao_do_servico_sem_notificacao_retroativa(setup, db_session):
    original = NOW-100*DAY
    db_session.add(UnlockedAchievement(media_user_id='2', username='ana', unlocked_at=original,
                                       achievement_id='series_binger_gold'))
    db_session.commit()
    assert len(sync([])) == 3
    assert {r.unlocked_at for r in UnlockedAchievement.query.all()} == {original}
    assert not Notification.query.count() and UserProfile.query.one().lifetime_xp == 0


def test_lote_prioriza_atividade_do_xp_e_considera_evento_atrasado(setup, db_session):
    from app.models import XPEvent
    setup.set_user_profile('3', dict(username='bia'))
    service.run_batch(Source(), {})
    for i, days in enumerate([1, 10]):
        db_session.add(XPEvent(media_user_id='3', event_id=str(i), source='tautulli', event_type='play',
                               occurred_at=NOW-days*DAY, created_at=NOW, rule_version='1', total_units=0, season_units=0))
    db_session.commit()
    api = Source()
    service.run_batch(api, {})
    assert [c['user_id'] for c in api.calls] == ['3', '2']
    assert api.calls[0]['after'] < api.calls[1]['after']


def test_pagina_sobreposta_nao_avanca_marcador(setup):
    sync([])
    page = [play(i, date=TS-i*60) for i in range(1, 501)]
    with pytest.raises(ValueError, match='sobrepostas'):
        sync(page + [page[-1]], NOW+DAY)
    assert AchievementState.query.one().through == NOW
    assert not AchievementPlay.query.count()


def test_dia_anterior_a_meia_noite_inclui_o_ultimo_segundo(setup):
    sync([])
    before = datetime(2026, 6, 10, 23, 59, 59)
    sync([play(date=epoch(before), duration=1, runtime=1, percent_complete=100)],
         NOW+DAY, ACHIEVEMENT_PERIODS={'movie_marathon': 'day'}, ACHIEVEMENT_MOVIE_MARATHON_BRONZE=1)
    assert UnlockedAchievement.query.one().criteria['end'] == '2026-06-11T00:00:00Z'
    assert AchievementState.query.one().progress['movie_marathon']['value'] == 0
