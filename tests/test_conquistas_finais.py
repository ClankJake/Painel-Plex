"""Regressões da revisão final do PR 65."""
from datetime import timedelta

import pytest

from app.models import AchievementPlay, UnlockedAchievement as Medal, XPEvent
from app.services.achievements import hub, service
from app.services.achievements.settings import validate
from tests.test_conquistas import DAY, NOW, TS, Source, evaluate, films, play, setup, sync, local
from tests.test_configuracoes_painel import admin
from tests.test_conquistas_p3 import BASE, BRONZE, login
from tests.test_conquistas_revisao import ONE

pytestmark = pytest.mark.integration
STRICT = dict(ONE, ACHIEVEMENT_STRICT_COMPLETION=True)


def test_normal_e_rigoroso(setup):
    row = play(view_offset=1054000)
    assert evaluate(row)['movie_marathon'] == 1
    for options in (ONE, STRICT):
        assert not evaluate(dict(row, runtime=1240), **options)['movie_marathon']
        assert not evaluate(dict(row, view_offset=1000), **options)['movie_marathon']
    assert not evaluate(row, **STRICT)['movie_marathon']
    assert not sync([row], **STRICT)
    assert not sync([row], **ONE)
    assert not XPEvent.query.count()
    assert sync([row, play(2)], **ONE) == {BRONZE}
    assert Medal.query.one().criteria['strict_completion'] is False
    assert sync([row, play(2)], **STRICT) == {BRONZE}
    assert XPEvent.query.count() == 1


def test_opcao_booleana():
    for value in (True, False):
        cfg = dict(ACHIEVEMENT_STRICT_COMPLETION=value)
        assert validate(cfg, {}) == cfg
    for value in ('true', 1, None):
        with pytest.raises(ValueError):
            validate(dict(ACHIEVEMENT_STRICT_COMPLETION=value), {})


def test_tempo_liquido_e_sessoes():
    a = play(date=TS-2000, duration=500, runtime=1000, percent_complete=50, view_offset=500000)
    b = play(2, rating_key='1', date=TS-1500, duration=350, runtime=1000, view_offset=850000)
    assert evaluate(a,b, **STRICT)['movie_marathon'] == 1
    assert not evaluate(a,dict(b,view_offset=849000), **STRICT)['movie_marathon']
    short = play(duration=28, runtime=28, percent_complete=100, view_offset=0,
                 watched_status=1, media_type='episode')
    assert evaluate(short, **STRICT)['series_binger'] == 1
    assert evaluate(play(date=local('2026-06-08T02:05')), **STRICT)['night_owl'] == 1


@pytest.mark.parametrize('dias_parado', [0, 70])
def test_recupera_fora_da_sobreposicao_sem_historico(setup, dias_parado):
    from app.services.media_server.plex.stats_api import FonteDeEstatisticasDoPlex
    from tests.test_plex_estatisticas import _fonte

    class Library:
        duration = 0

        def get(self, key):
            return dict(addedAt=TS-900000, duration=self.duration)

    library = Library()
    native, server = _fonte(itens=library)
    rows = [play(n, date=TS-6*86400-1800*n, percent_complete=100, view_offset=0,
                 watched_status=1) for n in range(1, 8)]
    history = Source(rows)
    api = FonteDeEstatisticasDoPlex(native._obter_backend, history)
    service.sync(api, '2', 'ana', STRICT, NOW)
    assert not Medal.query.count() and len(server.pedidos) == 1
    history.rows.clear()
    library.duration = 900000
    history.fail = 0
    with pytest.raises(TimeoutError):
        service.sync(api, '2', 'ana', STRICT, NOW+timedelta(minutes=20))
    assert not XPEvent.query.count()
    history.fail = None
    for minutes in (30, 60, 90):
        service.sync(api, '2', 'ana', STRICT, NOW+timedelta(days=dias_parado, minutes=minutes))
    assert len(server.pedidos) == 2
    assert Medal.query.one().criteria['strict_completion'] is True
    assert XPEvent.query.count() == 1
    assert all(p.evidence['runtime'] == 900 for p in AchievementPlay.query)


def test_colecao_offline_e_recuperacao(setup, monkeypatch):
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW)
    cfg = dict(ACHIEVEMENT_REWARDS_ENABLED=False, ACHIEVEMENT_SERIES_BINGER_BRONZE=1, ACHIEVEMENT_SERIES_BINGER_SILVER=2,
               ACHIEVEMENT_SERIES_BINGER_GOLD=3)
    rows = films(20) + [play(100+n, media_type='episode', date=TS-1800*(21+n)) for n in range(3)]
    sync(rows, **cfg)
    before = hub.summary('2', cfg)
    assert (before['count'], before['eligible'], before['percent']) == (6,24,25)
    api = Source(rows)
    api.fail = 0
    service.run_batch(api, cfg)
    data = hub.summary('2', cfg)
    assert data['failed'] and (data['eligible'],data['percent']) == (24,25)
    assert data['temporary'] == 15 and data['locked'] == 3
    assert next(c for c in data['cards'] if c['key']=='movie_marathon')['visible']
    api.fail = None
    service.run_batch(api, cfg)
    restored = hub.summary('2', cfg)
    assert not restored['temporary'] and restored['percent'] == 25


def test_colecao_sem_temporada_ou_catalogo(setup):
    data = hub.summary('2', dict(ACHIEVEMENT_PERIODS={'movie_marathon':'season'},
                                 ACHIEVEMENT_DISABLED=['director_fan']))
    assert (data['eligible'],data['total'],data['percent'],data['temporary']) == (18,21,0,0)
    assert data['disabled'] == 1
    assert not hub.summary('2', dict(ACHIEVEMENT_ENABLED=False))['percent']


def test_raridade_global(setup, client, monkeypatch):
    from app.blueprints.api import achievements
    cfg = dict(ACHIEVEMENT_RARITY_MIN_USERS=9)
    monkeypatch.setattr(achievements, 'load_or_create_config', lambda: cfg)
    login(client)
    html = client.get(BASE+'mine').get_json()['html']
    assert html.count('Amostra insuficiente') == 1
    assert '9 usuários elegíveis' in html and 'value="rare"' not in html
    assert 'Já conquistadas' in html and 'Bloqueadas no período atual' in html
    cfg.update(ACHIEVEMENT_RARITY_ENABLED=False)
    html = client.get(BASE+'mine').get_json()['html']
    assert 'Amostra insuficiente' not in html and '9 usuários elegíveis' not in html


def test_recupera_jellyfin_e_limita_tentativas(setup):
    from tests.test_jellyfin_estatisticas import GUID, COM_HIFENES, _fonte, _item
    api, backend = _fonte(itens=[_item(RunTimeTicks=0)], plugin=[
        ['2026-06-04 10:00:00', COM_HIFENES, 'item-1', 'Movie', 'Duna', 'Web', 'TV', 7650, 1]])
    cfg = dict(STRICT, MEDIA_SERVER_TYPE='jellyfin')
    service.sync(api, GUID, 'bia', cfg, NOW)
    assert not Medal.query.count()
    backend.conn.api.plugin = []
    service.sync(api, GUID, 'bia', cfg, NOW+timedelta(minutes=30))
    backend.conn.api.itens['item-1'] = _item()
    service.sync(api, GUID, 'bia', cfg, NOW+timedelta(hours=1))
    assert not Medal.query.count()
    for h in (7,8):
        service.sync(api, GUID, 'bia', cfg, NOW+timedelta(hours=h))
    assert Medal.query.one().media_user_id == GUID
    assert XPEvent.query.count() == 1


def test_configuracao_salva_sem_alterar_demais_campos(admin):
    from app.config import load_or_create_config
    from tests.test_configuracoes_painel import API
    before = load_or_create_config()
    assert before['ACHIEVEMENT_STRICT_COMPLETION'] is False
    for mode in (True,False):
        assert admin.post(API, json=dict(ACHIEVEMENT_STRICT_COMPLETION=mode)).status_code == 200
        current = load_or_create_config()
        assert current['ACHIEVEMENT_STRICT_COMPLETION'] is mode
        assert (service.policy(before) != service.policy(current)) is mode
        assert current['ACHIEVEMENT_COMPLETION_PERCENT'] == before['ACHIEVEMENT_COMPLETION_PERCENT']
        assert current['RENEWAL_PRICE'] == before['RENEWAL_PRICE']
