"""Regressões da segunda revisão de conquistas."""
from pathlib import Path

import pytest

from app.extensions import db
from app.models import XPEvent, UnlockedAchievement as Medal
from app.services.achievements import hub, rarity
from app.services.achievements.evaluator import normalize
from tests.test_conquistas import DAY, NOW, TS, Source, evaluate, films, play, setup, sync
from tests.test_conquistas_p3 import BASE, BRONZE, login
from tests.test_conquistas_revisao import DAILY, ONE

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[1] / 'app'


@pytest.mark.parametrize('offset', [0, 1000, 10000, 1500000])
def test_posicao_contraditoria_sem_duracao(setup, offset):
    row = play(percent_complete=100, runtime=0, view_offset=offset)
    for _ in range(2):
        assert not sync([row], **ONE)
    assert not XPEvent.query.count()
    assert not evaluate(dict(row, watched_status=1))['movie_marathon']


def test_reinicio_exige_confirmacao_e_duracao(setup):
    row = play(percent_complete=100, view_offset=0, watched_status=1)
    assert not sync([row], **ONE)
    assert not evaluate(dict(row, runtime=7200))['movie_marathon']
    assert not evaluate(dict(row, runtime=900, watched_status=0))['movie_marathon']
    for _ in range(2):
        assert sync([dict(row, runtime=900)], **ONE) == {BRONZE}
    assert XPEvent.query.count() == 1


def test_coerencia_sem_duracao_e_fontes():
    assert evaluate(play(percent_complete=100, view_offset=900000))['movie_marathon']
    assert not evaluate(play(percent_complete=None, view_offset=900000))['movie_marathon']
    assert not evaluate(play(duration=899, percent_complete=100))['movie_marathon']
    for source in ('plex','jellyfin'):
        assert not normalize(play(percent_complete=100, estimated=True, watched_status=1), source)
    assert normalize(play(percent_complete=100, runtime=900, view_offset=0,
                          watched_status=1), 'reporting')['position'] == 900
    assert evaluate(play(duration=25, runtime=25, media_type='episode', view_offset=0,
                         percent_complete=100, watched_status='1'))['series_binger']


def test_reinicio_apos_retomada_com_trechos_unicos():
    a = play(date=TS-1000, duration=500, runtime=1000, percent_complete=50, view_offset=500000)
    b = play(2, rating_key='1', date=TS-500, duration=500, runtime=1000, percent_complete=100,
             watched_status=1, view_offset=0)
    assert evaluate(a, b)['movie_marathon'] == 1
    assert not evaluate(a, dict(b, duration=349))['movie_marathon']


def test_perfil_apenas_maior_medalha_valida(setup, client, monkeypatch):
    from app.blueprints.api import stats
    from app.services.stats_manager import StatsManager
    setup.set_user_profile('3', dict(username='bia'))
    monkeypatch.setattr(stats, 'stats_manager', StatsManager(setup, Source(films(20))))
    sync(films(20))
    login(client, '3')
    def visible():
        data = client.get('/api/statistics/user/2').get_json()['details']
        assert 'achievement_progress' not in data
        rows = data['achievements']
        assert len(rows) == 1 and set(rows[0]) == {'id','title','level','tier_name','description'}
        return rows[0]['level']
    assert visible() == 'gold'
    login(client, '1', 'admin')
    assert client.post(BASE+'admin', json=dict(uid='2', medal='movie_marathon_gold',
                       action='revoke_all', reason='Revisão', confirm=True)).status_code == 200
    login(client, '3')
    assert visible() == 'silver'


def test_sem_css_antigo_e_icones_compartilhados():
    for name in ('templates/statistics.html','static/js/statistics.js','static/css/input.css'):
        raw = (ROOT/name).read_text()
        assert 'achievement-badge' not in raw and 'unlocked-' not in raw
    assert '.xp-inner-card' in (ROOT/'static/css/input.css').read_text()
    assert 'achievementIcon' in (ROOT/'static/js/xp_ui.js').read_text()


@pytest.mark.parametrize('n', [0,1,4,5,10,20])
def test_amostras_e_cache(setup, n):
    for i in range(1,n):
        setup.set_user_profile(str(2+i), dict(username=f'perfil-{i}'))
    cfg = {} if n else dict(XP_SKIP_USERS='ana')
    def read(**options):
        return rarity.report(cfg | options)['medals'][BRONZE]
    result = read()
    assert result['eligible'] == n and result['rarity'] is None
    sync(films(5))
    assert read()['rarity'] == (None if n < 5 else rarity.classification(1,n))
    assert read(ACHIEVEMENT_RARITY_MIN_USERS=n+1)['rarity'] is None
    assert read(ACHIEVEMENT_RARITY_MIN_USERS=1)['rarity'] == (rarity.classification(1,n) if n else None)


@pytest.mark.parametrize('original,current,count,percent', [(20,30,22,73),(30,20,30,100),(20,20,25,100)])
def test_meta_informativa(setup, monkeypatch, original, current, count, percent):
    # Mantém as sessões fora da madrugada para isolar a categoria de cinema.
    rows = [play(n, date=TS-1000*n) for n in range(1, count+1)]
    sync(rows, ACHIEVEMENT_MOVIE_MARATHON_GOLD=original)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW)
    cfg = dict(ACHIEVEMENT_MOVIE_MARATHON_GOLD=current)
    sync(rows, **cfg)
    data = hub.summary('2', cfg)
    card = data['cards'][0]
    assert card['current_completed'] and card['historical_completed']
    assert card['percent'] == percent and card['target'] is None
    assert card['current']['original'] == original and data['count'] == 3
    assert XPEvent.query.count() == Medal.query.count() == 3
    sync([], NOW+31*DAY, **cfg)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW+31*DAY)
    card = hub.summary('2', cfg)['cards'][0]
    assert card['percent'] == 0 and card['current_completed']


def test_filtros_do_ciclo_e_revogacao(setup, monkeypatch):
    sync(films(20), **DAILY)
    def card():
        return hub.summary('2', DAILY)['cards'][0]
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW+DAY)
    sync([], NOW+DAY, **DAILY)
    c = card()
    assert c['available'] and c['historical_completed'] and not c['current_completed']
    assert c['status'] == 'locked' and c['best_rank'] == 3 and c['current_rank'] == 0
    sync([play(99,date=TS+86400-1000)], NOW+DAY, **DAILY)
    assert card()['current_rank'] == 1 and card()['in_progress']
    row = Medal.query.order_by(Medal.id.desc()).first()
    row.revoked_at = NOW+DAY
    db.session.commit()
    c = card()
    assert c['current_rank'] == 0 and c['best_rank'] == 3 and c['recent'] == NOW.isoformat()
    assert c['medals'][0]['revoked'] and c['target']['tier'] == 'silver'


def test_indisponivel_e_parcial(setup, monkeypatch):
    cfg = dict(ACHIEVEMENT_PERIODS={'series_binger':'season'})
    sync(films(2), **cfg)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW)
    partial, absent = hub.summary('2', cfg)['cards'][:2]
    assert partial['in_progress'] and partial['current_rank'] == 0 and partial['available']
    assert not absent['available'] and not absent['in_progress']
    assert absent['status'] == 'unavailable'


@pytest.mark.parametrize('minimum', [0, -1, True, 'dez', 1000001])
def test_minimo_de_raridade_invalido(minimum):
    from app.services.achievements.settings import validate
    with pytest.raises(ValueError):
        validate(dict(ACHIEVEMENT_RARITY_MIN_USERS=minimum), {})


def test_raridade_sem_arredondar_e_amostra_insuficiente(setup, client, monkeypatch):
    from app.blueprints.api import achievements
    assert rarity.classification(49999,100000) == 'uncommon'
    assert rarity.classification(4999,100000) == 'legendary'
    login(client)
    cfg = dict(XP_SKIP_USERS='ana')
    monkeypatch.setattr(achievements, 'load_or_create_config', lambda: cfg)
    def html():
        return client.get(BASE+'mine').get_json()['html']
    assert 'Dados insuficientes' in html() and 'Lendária' not in html()
    cfg.clear()
    assert 'Amostra insuficiente' in html()
    cfg.update(ACHIEVEMENT_RARITY_MIN_USERS=1)
    assert 'Ainda não conquistada' in html()
    sync(films(5))
    assert 'Comum' in html()
    cfg.update(ACHIEVEMENT_RARITY_ENABLED=False)
    assert 'Ainda não conquistada' not in html() and 'Comum' not in html()


def test_atualiza_ciclo_antes_do_agendador(setup, monkeypatch):
    sync(films(20), **DAILY)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW+DAY)
    card = hub.summary('2', DAILY)['cards'][0]
    assert card['available'] and card['previous_cycle'] and card['locked']
    assert card['current_progress'] == 0 and not card['current_completed']
    assert card['best_rank'] == 3 and card['current_rank'] == 0


def test_estimativa_ou_percentual_sem_runtime_do_reporting():
    from app.services.achievements.evaluator import metrics
    from tests.test_conquistas import BR
    row = normalize(play(duration=900, runtime=0, percent_complete=100), 'reporting')
    assert not metrics([row], NOW-DAY, NOW, {}, BR)['movie_marathon']


def test_tautulli_recupera_duracao_do_plex_apos_expirar_cache(setup, client):
    from datetime import timedelta
    from app.services.achievements import service
    from app.services.media_server.plex.stats_api import FonteDeEstatisticasDoPlex
    from tests.test_plex_estatisticas import _fonte

    class Library:
        duration = 0
        calls = 0

        def get(self, key):
            self.calls += 1
            return dict(addedAt=TS-900000, duration=self.duration)

    library = Library()
    native, server = _fonte(itens=library)
    row = play(percent_complete=100, watched_status=1, view_offset=0)
    source = FonteDeEstatisticasDoPlex(native._obter_backend, Source([row]))
    service.sync(source, '2', 'ana', ONE, NOW)
    library.duration = 900000
    service.sync(source, '2', 'ana', ONE, NOW+timedelta(minutes=10))
    assert library.calls == 1 and not XPEvent.query.count() and not Medal.query.count()
    for minutes in (20, 40):
        service.sync(source, '2', 'ana', ONE, NOW+timedelta(minutes=minutes))
    assert library.calls == len(server.pedidos) == 2
    assert Medal.query.one().achievement_id == BRONZE and XPEvent.query.count() == 1
    login(client)
    response = client.get('/api/xp/events?type=achievement')
    assert response.status_code == 200
    assert response.get_json()['rows'][0]['category'] == 'movie_marathon'
