"""Persistência, limites compartilhados com o XP e leitura agregada do P2."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest
from filelock import Timeout
from sqlalchemy import event

from app import extensions
from app.extensions import db
from app.models import (AchievementMetadata, AchievementPlay, AchievementState, Notification,
                        UnlockedAchievement as Medal, UserProfile, XPDelivery, XPEvent)
from app.services.achievements import notifications, rarity, service
from app.services.media_server.plex.stats_api import FonteDeEstatisticasDoPlex
from app.services.xp import UNIT, ledger, maintenance, notices, seasons
from tests.test_conquistas import DAY, NOW, TS, Source, evaluate, films, local, play, setup, sync
from tests.test_estatisticas_sem_perfil import _autenticar
from tests.test_plex_estatisticas import _fonte

pytestmark = pytest.mark.integration
BRONZE = 'movie_marathon_bronze'


def balance():
    profile = db.session.get(UserProfile, '2')
    return profile.lifetime_xp, profile.xp


def test_ouro_direto_extrato_recuperavel_e_aviso_consolidado(setup):
    sync(films(20))
    assert balance() == (250, 0)
    events = XPEvent.query.filter_by(event_type='achievement').all()
    assert sorted(e.total_units for e in events) == [25*UNIT, 75*UNIT, 150*UNIT]
    assert {e.event_id for e in events} == {m.xp_event_id for m in Medal.query.all()}
    assert all(m.criteria['value'] == 20 and m.origin == 'tautulli' for m in Medal.query.all())
    assert maintenance.recalculate('2', False)['after'] == 250
    sync(films(20), ACHIEVEMENT_MOVIE_MARATHON_GOLD=18, ACHIEVEMENT_XP_GOLD=500)
    assert balance() == (250, 0) and XPEvent.query.count() == 3
    note = Notification.query.one()
    assert note.media_user_id == '2' and 'Ouro' in note.message and '+250 XP' in note.message
    assert note.link == '/statistics#achievement-movie_marathon_gold'
    assert not XPDelivery.query.count()


def test_apenas_medalhas_pendentes(setup):
    sync(films(10))
    assert balance() == (100, 0)
    sync(films(20))
    sync(films(20))
    assert balance() == (250, 0)
    assert XPEvent.query.count() == 3 and Notification.query.count() == 2
    assert '+150 XP' in Notification.query.order_by(Notification.id.desc()).first().message


@pytest.mark.parametrize('options', [dict(ACHIEVEMENT_REWARDS_ENABLED=False), dict(XP_ENABLED=False),
                                    dict(XP_SKIP_USERS='2')])
def test_sem_credito_retroativo(setup, options):
    sync(films(20), **options)
    sync(films(20))
    assert not XPEvent.query.count() and balance() == (0, 0)
    assert 'XP' not in Notification.query.one().message


def test_importacao_duplicada_e_reconciliacao_silenciosa(setup):
    for _ in range(2):
        setup.add_unlocked_achievements('2', 'ana', [{'id': 'movie_marathon_gold'}]*2)
    sync(films(20))
    assert Medal.query.count() == 3
    assert Medal.query.filter_by(origin='reconciliation').count() == 2
    assert not XPEvent.query.count() and not Notification.query.count()


@pytest.mark.parametrize('seasonal', [False, True])
def test_encerramento_preserva_saldo_e_medalhas(setup, monkeypatch, seasonal):
    config = dict(XP_RESET_ENABLED=True, XP_RESET_MONTHS=[1, 7], ACHIEVEMENT_XP_SEASONAL=seasonal)
    monkeypatch.setattr(seasons, 'agora_utc', lambda: NOW)
    seasons.reset(config)
    sync(films(5), **config)
    assert balance() == (25, 25 if seasonal else 0)
    assert bool(XPEvent.query.one().season_id) == seasonal
    monkeypatch.setattr(seasons, 'agora_utc', lambda: NOW+DAY)
    assert seasons.reset(config, force=True)['reset']
    sync(films(5), NOW+DAY, **config)
    assert balance() == (25, 0)
    assert Medal.query.one().achievement_id == BRONZE


def test_nivel_nao_recompensa_a_si_mesmo(setup, monkeypatch):
    config = dict(XP_LEVEL_TABLE=[dict(threshold=0, name='A'), dict(threshold=10, name='B')],
                  XP_NOTIFY_LEVEL_INTERNAL=True)
    monkeypatch.setattr(notices, 'load_or_create_config', lambda: config)
    for _ in range(2):
        assert sync(films(5), **config) == {BRONZE, 'permanent_bronze'}
        notices.deliver()
    assert XPEvent.query.count() == 1 and balance() == (25, 0)
    assert XPDelivery.query.one().status == 'sent'
    assert Medal.query.filter_by(origin='level').one().xp_event_id is None
    assert Notification.query.count() == 2


def test_limites_de_total_e_bonus_compartilhados(setup):
    config = dict(XP_PROTECT=True, XP_DAILY=90, XP_DAILY_BONUS=75)
    sync(films(5), **config)
    sync(films(20), **config)
    assert balance() == (75, 0)
    assert '+50 XP' in Notification.query.order_by(Notification.id.desc()).first().message
    assert sum(e.details['limited_units'] for e in XPEvent.query.all()) == 175*UNIT
    from app.services.xp.rules import Rules
    policy = Rules(db.session, db.session.get(UserProfile, '2'), config)
    policy.start_day(NOW)
    assert policy.used == policy.bonus == 75*UNIT and policy.count == 0


def test_recorrencia_so_em_nova_janela_explicita(setup):
    config = dict(ACHIEVEMENT_PERIODS=dict(movie_marathon='day'))
    sync(films(5), **config)
    config.update(ACHIEVEMENT_RECURRING=['movie_marathon'])
    sync(films(5), **config)
    assert balance() == (25, 0)
    rows = [dict(item, date=item['date']+86400, row_id=item['row_id']+100) for item in films(5)]
    sync(rows, NOW+DAY, **config)
    sync(rows, NOW+DAY, **config)
    assert balance() == (50, 0) and Medal.query.count() == 2
    assert rarity.report({})['medals'][BRONZE]['holders'] == 1


def test_falha_depois_do_credito_reverte_tudo_e_retomada_paga_uma_vez(setup, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(notifications, 'notify', Mock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            sync(films(20))
    for model in (Medal, AchievementState, AchievementPlay, XPEvent, Notification, XPDelivery):
        assert not model.query.count()
    sync(films(20))
    sync(films(20))
    assert balance() == (250, 0) and Notification.query.count() == 1


def test_duas_tarefas_simultaneas(setup, app):
    started, resume = Event(), Event()

    class Slow(Source):
        def get_history(self, **params):
            started.set()
            assert resume.wait(10)
            return super().get_history(**params)

    def worker():
        with app.app_context():
            service.sync(Slow(films(5)), '2', 'ana', {}, NOW)

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(worker)
        try:
            assert started.wait(10)
            with pytest.raises(Timeout):
                sync(films(5))
        finally:
            resume.set()
        task.result()
    sync(films(5))
    assert Medal.query.count() == XPEvent.query.count() == Notification.query.count() == 1
    assert balance() == (25, 0)


@pytest.mark.parametrize('seconds,tier', [(10799, 0), (10800, 1), (21599, 1), (21600, 2),
                                          (35999, 2), (36000, 3)])
def test_minimos_do_fim_de_semana(setup, seconds, tier):
    ids = sync([play(date=local('2026-06-06T08:00'), duration=seconds)])
    assert len([key for key in ids if key.startswith('weekend_warrior')]) == tier


@pytest.mark.parametrize('ratio,tier', [(54, 0), (55, 1), (64, 1), (65, 2), (74, 2), (75, 3)])
def test_percentuais_do_fim_de_semana(setup, ratio, tier):
    rows = [play(date=local('2026-06-06T01:00'), duration=ratio*720),
            play(2, date=local('2026-06-08T06:00'), duration=(100-ratio)*720)]
    ids = sync(rows)
    assert len([key for key in ids if key.startswith('weekend_warrior')]) == tier


@pytest.mark.parametrize('n,expected', [(0, 'legendary'), (4, 'legendary'), (5, 'epic'),
                                        (9, 'epic'), (10, 'rare'), (24, 'rare'),
                                        (25, 'uncommon'), (49, 'uncommon'), (50, 'common')])
def test_limites_de_raridade(n, expected):
    assert rarity.classification(n, 100) == expected


def test_agregacao_cache_invalida_ao_desbloquear_ou_excluir(setup):
    def count(**config):
        return rarity.report(config)['medals'][BRONZE]
    assert count()['holders'] == 0
    sync(films(5))
    assert count() == dict(eligible=1, holders=1, percent=100, rarity=None)
    assert count(ACHIEVEMENT_RARITY_MIN_USERS=1) == dict(eligible=1, holders=1, percent=100, rarity='common')
    setup.set_user_profile('3', dict(username='bia'))
    assert count()['percent'] == 50
    assert count(XP_SKIP_USERS='ana,bia') == dict(eligible=0, holders=0, percent=0, rarity=None)
    setup.set_user_profile('3', dict(status='inactive'))
    assert count()['eligible'] == 1
    assert rarity.report(dict(ACHIEVEMENT_RARITY_ENABLED=False)) == dict(enabled=False, medals={})


def test_pioneiro_janela_duplicatas_e_metadados_invalidos():
    item = play(added_at=TS-3600-48*3600)
    assert evaluate(item, dict(item, row_id=2))['pioneer'] == 1
    assert not evaluate(item, ACHIEVEMENT_PIONEER_WINDOW_HOURS=47)['pioneer']
    for value in (0, None, 'x', TS, item['added_at']-1):
        assert not evaluate(dict(item, added_at=value))['pioneer']
    assert evaluate(*[play(i, directors=[' João  Dias ', 'JOÃO DIAS', 'Unknown'],
                           year=2099) for i in range(1, 4)])['director_fan'] == 3
    assert not evaluate(play(year=2099), play(2, year=1800))['time_traveler']


def test_pioneiro_paginado_indice_compartilhado_e_custo_sql(setup):
    items = {str(i): dict(addedAt=TS-1000, duration=1000) for i in range(1, 602)}
    native, server = _fonte(itens=items)
    api = Source([play(i, duration=1, date=TS-i) for i in range(1, 602)])
    source = FonteDeEstatisticasDoPlex(native._obter_backend, api)
    queries = []

    def count(conn, cursor, sql, *args):
        if sql.lstrip().upper().startswith('SELECT'):
            queries.append(sql)
    event.listen(db.engine, 'before_cursor_execute', count)
    try:
        service.sync(source, '2', 'ana', {}, NOW)
        assert len(queries) < 30
        assert [p['start'] for p in api.calls] == [0, 500]
        assert AchievementState.query.one().progress['pioneer']['value'] == 601
        assert len(server.pedidos) == 7
        service.sync(source, '3', 'bia', {}, NOW)
        assert len(server.pedidos) == 7
        assert AchievementMetadata.query.count() == 601
        queries.clear()
        rarity.report({})
        rarity.report({})
        assert len(queries) == 2
        service.sync(source, '4', 'leo', {'PLEX_URL': 'https://outro.test'}, NOW)
        assert len(server.pedidos) == 14
        service.sync(source, '2', 'ana', {}, NOW+DAY)
        assert len(server.pedidos) == 21
    finally:
        event.remove(db.engine, 'before_cursor_execute', count)


def test_preferencias_do_dono_e_raridade_agregada(setup, client, monkeypatch):
    import app.blueprints.api.stats as route
    monkeypatch.setattr(route, 'data_manager', setup)
    _autenticar(client, '2', 'user')
    base = '/api/statistics/achievements/'
    assert client.post(base+'preferences', json=dict(media_user_id='3')).status_code == 400
    result = client.post(base+'preferences', json=dict(internal=False))
    assert result.get_json()['preferences']['internal'] is False
    sync(films(5))
    assert Notification.query.count() == 0
    data = client.get(base+'rarity')
    assert 'no-store' in data.headers['Cache-Control'] and 'ana' not in data.text
    assert data.get_json()['medals'][BRONZE]['holders'] == 1


def test_entrega_persistente_repeticao_controlada_e_cancelamento(setup, monkeypatch):
    config = dict(ACHIEVEMENT_NOTIFY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://example.test',
                  ACHIEVEMENT_NOTIFY_WHATSAPP=True, WHATSAPP_ENABLED=True)
    setup.set_user_profile('2', dict(phone_number='5511999999999',
                                    achievement_preferences=dict(whatsapp=True, webhook=True)))
    manager = Mock()
    manager._send_webhook_notification.side_effect = [False, True]
    manager._send_whatsapp_notification.return_value = True
    monkeypatch.setattr(extensions, 'notifier_manager', manager)
    monkeypatch.setattr(notices, 'load_or_create_config', lambda: config)
    sync(films(5), **config)
    sync(films(5), **config)
    assert XPDelivery.query.count() == 2
    notices.deliver()
    db.session.expire_all()
    webhook = XPDelivery.query.filter_by(channel='WEBHOOK').one()
    assert webhook.status == 'retry'
    webhook.next_attempt = notices.agora_utc()-DAY
    db.session.commit()
    notices.deliver()
    notices.deliver()
    assert manager._send_whatsapp_notification.call_count == 1
    calls = manager._send_webhook_notification.call_args_list
    assert len(calls) == 2 and calls[0].args[1] == calls[1].args[1]
    sync(films(10), **config)
    setup.set_user_profile('2', dict(achievement_preferences={}))
    notices.deliver()
    assert XPDelivery.query.filter_by(status='cancelled').count() == 2


def test_ledger_e_conquistas_compartilham_o_teto_em_qualquer_ordem(setup, monkeypatch):
    monkeypatch.setattr(ledger, 'agora_utc', lambda: NOW)
    config = dict(XP_PROTECT=True, XP_DAILY=85)
    rows = films(5)
    for uid, name, first in [('2', 'ana', True), ('3', 'bia', False)]:
        if first:
            service.sync(Source(rows), uid, name, config, NOW)
        for _ in range(2):
            ledger.sync(Source(rows), setup, uid, name, config)
            service.sync(Source(rows), uid, name, config, NOW)
        assert maintenance.recalculate(uid, False)['after'] == 85
        event = XPEvent.query.filter_by(media_user_id=uid, event_type='achievement').one()
        assert event.total_units == (25 if first else 10)*UNIT


def test_sem_reenvio_automatico_apos_interrupcao_durante_envio(setup, monkeypatch):
    config = dict(ACHIEVEMENT_NOTIFY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://example.test')
    setup.set_user_profile('2', dict(achievement_preferences=dict(webhook=True)))
    manager = Mock()
    monkeypatch.setattr(extensions, 'notifier_manager', manager)
    monkeypatch.setattr(notices, 'load_or_create_config', lambda: config)
    sync(films(5), **config)
    delivery = XPDelivery.query.one()
    delivery.status = 'running'
    delivery.last_attempt = notices.agora_utc()-DAY
    db.session.commit()
    notices.deliver()
    sync(films(5), **config)
    assert XPDelivery.query.one().status == 'uncertain'
    manager._send_webhook_notification.assert_not_called()


def test_biblioteca_grande_consulta_somente_as_chaves_assistidas(setup):
    class Library:
        def __init__(self):
            self.keys = range(1, 300001)
            self.calls = []

        def get(self, key):
            self.calls.append(key)
            assert int(key) in self.keys
            return dict(addedAt=TS-10000, duration=900000, summary='privado')

    library = Library()
    native, server = _fonte(itens=library)
    rows = [play(rating_key='300000'), play(2, rating_key='300000')]
    source = FonteDeEstatisticasDoPlex(native._obter_backend, Source(rows))
    service.sync(source, '2', 'ana', {}, NOW)
    assert library.calls == ['300000'] and len(server.pedidos) == 1
    assert AchievementState.query.one().progress['pioneer']['value'] == 1
    assert 'summary' not in AchievementMetadata.query.one().data


def test_raridade_exclui_perfil_removido_e_separa_servidor(setup):
    setup.set_user_profile('3', dict(username='bia'))
    sync(films(5), PLEX_URL='https://a.test')
    assert rarity.report(dict(PLEX_URL='https://a.test'))['medals'][BRONZE]['percent'] == 50
    assert rarity.report(dict(PLEX_URL='https://b.test'))['medals'][BRONZE]['holders'] == 0
    setup.delete_user_profile('2')
    result = rarity.report(dict(PLEX_URL='https://a.test'))['medals'][BRONZE]
    assert result['eligible'] == 1 and result['holders'] == 0


@pytest.mark.parametrize('hours,expected', [(1, 1), (72, 0)])
def test_pioneiro_le_progresso_confirmado_sem_buscar_biblioteca(setup, hours, expected):
    from app.services.tautulli.stats_handler import StatsHandler
    item = play(added_at=TS-3600-hours*3600)
    sync([item])
    api = Source([item])
    api.get_recently_added = Mock(side_effect=AssertionError)
    stats = StatsHandler(api, setup).get_user_watch_details('2', 'ana', 7)
    assert stats['details']['pioneer_count'] == expected
    api.get_recently_added.assert_not_called()
