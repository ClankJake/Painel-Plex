"""Contratos do P3 na aplicação e no SQLite do painel."""
import json

import pytest
from flask import g

from app.config import load_or_create_config
from app.extensions import db
from app.models import (AchievementState, AuditLog, Notification, Task,
                        UnlockedAchievement as Medal, UserProfile, XPEvent)
from app.services.achievements import admin as tasks, hub, service
from tests.test_conquistas import films, NOW, setup, sync, Source
from tests.test_configuracoes_painel import API, admin
from tests.test_users_api_authorization import _autenticar

pytestmark = pytest.mark.integration
BASE = '/api/achievements/'
TOOLS = BASE+'admin'
BRONZE = 'movie_marathon_bronze'


@pytest.fixture(autouse=True)
def cliente_das_conquistas(client):
    client.environ_base['REMOTE_ADDR'] = '192.0.2.121'


def login(client, uid='2', role='user'):
    _autenticar(client, uid, role)
    g.pop('_login_user', None)


def test_central_nao_mistura_contas(setup, client, monkeypatch):
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW)
    login(client)
    sync(films(17))
    data = hub.summary('2', {})
    assert data['count'] == 2 and data['total'] == 24 and data['xp'] == '100'
    card = data['cards'][0]
    assert card['target']['tier'] == 'gold' and card['percent'] == 85
    html = client.get(BASE+'mine').get_json()['html']
    assert '17 de 20 filmes' in html and '150 XP' in html
    setup.set_user_profile('3', dict(username='bia'))
    login(client, '3')
    assert '17 de 20 filmes' not in client.get(BASE+'mine?uid=2').get_json()['html']
    assert client.get(TOOLS).status_code == client.get(BASE+'history').status_code == 403
    assert client.post(TOOLS, json=dict(action='grant', uid='2')).status_code == 403
    assert client.post(API, json=dict(ACHIEVEMENT_ENABLED=False)).status_code == 403


@pytest.mark.parametrize('data', [
    dict(ACHIEVEMENT_SYNC_MINUTES=0), dict(ACHIEVEMENT_SYNC_MINUTES=1441),
    dict(ACHIEVEMENT_OWL_START=5), dict(ACHIEVEMENT_COMPLETION_PERCENT=101),
    dict(ACHIEVEMENT_SESSION_MINUTES=False), dict(ACHIEVEMENT_XP_BRONZE=-1),
    dict(ACHIEVEMENT_WEEKEND_SILVER_HOURS=10), dict(ACHIEVEMENT_MOVIE_MARATHON_GOLD=10),
    dict(ACHIEVEMENT_PERMANENT_BRONZE=9), dict(ACHIEVEMENT_PERIODS={'permanent':'day'}),
    dict(ACHIEVEMENT_DISABLED=['invalid']), dict(ACHIEVEMENT_RECURRING=['permanent']),
    dict(ACHIEVEMENT_PERIODS={'pioneer':'invalid'}), dict(ACHIEVEMENT_PUBLIC='false')])
def test_validacao_antes_de_gravar(admin, data):
    assert admin.post(API, json=data).status_code == 400


def test_desativa_sem_apagar_e_restringe_opcoes(admin, data_manager):
    data_manager.set_user_profile('2', dict(username='ana'))
    sync(films(5))
    changes = dict(ACHIEVEMENT_DISABLED=['movie_marathon'], ACHIEVEMENT_SHOW_PROGRESS=False,
                   ACHIEVEMENT_PUBLIC=False, ACHIEVEMENT_RARITY_ENABLED=False,
                   ACHIEVEMENT_RECURRING=['pioneer'], ACHIEVEMENT_PERIODS={'pioneer':'day'})
    assert admin.post(API, json=changes).status_code == 200
    config = load_or_create_config()
    assert all(config[k] == v for k, v in changes.items())
    data = hub.summary('2', config)
    assert not data['rare'] and not data['show'] and data['total'] == 21
    assert Medal.query.count() == 1
    assert admin.post(API, json=dict(ACHIEVEMENT_ENABLED=False)).status_code == 200
    assert admin.get(BASE+'mine').status_code == 404
    assert sync(films(20), ACHIEVEMENT_ENABLED=False) == {BRONZE}


def test_revoga_restauracao_explicita_e_auditoria(setup, client):
    login(client, '1', 'admin')
    sync(films(5))
    params = dict(uid='2', medal=BRONZE, reason='Revisão local')
    assert client.post(TOOLS, json=dict(params, action='revoke', reason='')).status_code == 400
    assert client.post(TOOLS, json=dict(params, action='revoke')).status_code == 200
    sync(films(20))
    assert BRONZE not in setup.get_unlocked_achievements('2')
    card = hub.summary('2', {})['cards'][0]
    assert card['target'] is None and card['medals'][0]['revoked']
    assert card['paid'] == '250' and card['status'] != 'complete'
    assert Medal.query.filter_by(achievement_id=BRONZE).one().revoked_at
    assert client.post(TOOLS, json=dict(params, action='grant')).status_code == 400
    assert client.post(TOOLS, json=dict(params, action='restore')).status_code == 200
    assert client.post(TOOLS, json=dict(params, action='grant', medal='pioneer_gold')).status_code == 200
    sync(films(20))
    assert len(setup.get_unlocked_achievements('2')) == 6
    assert XPEvent.query.count() == 3 and Notification.query.count() == 2
    assert db.session.get(UserProfile, '2').lifetime_xp == 250
    assert AuditLog.query.filter(AuditLog.acao.like('conquistas.%')).count() == 3
    assert len(client.get(BASE+'history?uid=2').get_json()['rows']) == 6


def test_autorizacao_estrita_das_operacoes(setup, client):
    login(client, '1', 'admin')
    for data in [dict(all=True, action='recalculate'), dict(action='recalculate', uid='../../'),
                 dict(action='recalculate', pay=True, uid='2'), dict(action='grant', all=True, confirm=True)]:
        assert client.post(TOOLS, json=data).status_code == 400
    assert client.post(TOOLS, json={}, headers={'Sec-Fetch-Site':'cross-site'}).status_code == 403
    assert client.post(TOOLS, data={}).status_code == 403
    assert not Task.query.count()


@pytest.mark.parametrize('pay', [False, True])
def test_simular_retomar_e_recalcular_sem_duplicar(setup, client, monkeypatch, pay):
    login(client, '1', 'admin')
    monkeypatch.setattr(tasks, 'agora_utc', lambda: NOW)
    sync(films(4))
    state = AchievementState.query.one()
    before = state.through, state.progress
    setup.set_user_profile('3', dict(username='bia'))
    assert client.post(API, json=dict(ACHIEVEMENT_MOVIE_MARATHON_BRONZE=4)).status_code == 200
    config = load_or_create_config()
    params = dict(all=True, confirm=True)
    assert client.post(TOOLS, json=dict(params, action='simulate')).status_code == 200
    tasks.run_task(config, size=1)
    assert client.post(TOOLS, json=dict(params, action='simulate')).status_code == 400
    tasks.run_task(config)
    db.session.expire_all()
    result = json.loads(Task.query.one().result)
    assert result['added'] == 1 and result['units'] == 25*60_000_000
    assert before == (state.through, state.progress)
    assert not any(m.query.count() for m in (XPEvent, Notification, Medal))
    for _ in range(2):
        assert client.post(TOOLS, json=dict(action='recalculate', uid='2', pay=pay, confirmXP=pay)).status_code == 200
        tasks.run_task(config)
    db.session.expire_all()
    assert Medal.query.one().origin == 'recalculation'
    assert not Notification.query.count() and XPEvent.query.count() == int(pay)
    assert db.session.get(UserProfile, '2').lifetime_xp == (25 if pay else 0)
    assert client.get(TOOLS).status_code == 200


def test_monitor_registra_falha_sem_expor_dados(setup, client):
    login(client, '1', 'admin')
    api = Source()
    api.fail = 0
    service.run_batch(api, {})
    html = client.get(TOOLS).get_json()['html']
    assert 'Falha no processamento' in html and 'TimeoutError' not in html


def test_mudanca_na_politica_interrompe_credito_autorizado(setup, client):
    login(client, '1', 'admin')
    assert client.post(TOOLS, json=dict(action='recalculate', uid='2', pay=True, confirmXP=True)).status_code == 200
    tasks.run_task(dict(load_or_create_config(), ACHIEVEMENT_XP_BRONZE=1000))
    assert Task.query.one().status == 'failed'
    assert not XPEvent.query.count()
    assert 'Configuração alterada' in client.get(TOOLS).get_json()['html']


def test_perfil_publico_sem_historico_e_com_privacidade(setup, client, monkeypatch):
    from app.blueprints.api import stats
    from app.services.stats_manager import StatsManager
    setup.set_user_profile('3', dict(username='bia'))
    sync(films(5))
    monkeypatch.setattr(stats, 'stats_manager', StatsManager(setup, Source(films(5))))
    login(client, '3')
    url = '/api/statistics/user/2'
    details = client.get(url).get_json()['details']
    assert 'achievement_progress' not in details
    assert 'criteria' not in details['achievements'][0]
    login(client, '1', 'admin')
    assert client.post(API, json=dict(ACHIEVEMENT_PUBLIC=False)).status_code == 200
    login(client, '3')
    assert 'achievements' not in client.get(url).get_json()['details']
    setup.set_user_profile('2', dict(hide_from_leaderboard=True))
    assert client.get(url).status_code == 403
    login(client)
    assert client.get(url).get_json()['details']['achievements'][0]['criteria']
    assert hub.summary('2', dict(PLEX_URL='https://other.test')) is None


def test_concessao_antes_da_primeira_sincronizacao(setup, client):
    login(client, '1', 'admin')
    assert client.post(TOOLS, json=dict(action='grant', uid='2', medal='pioneer_gold',
                                         reason='Revisão')).status_code == 200
    assert hub.summary('2', dict(PLEX_URL='https://outro.test')) is None
    assert hub.summary('2', {})['synced'] == '—'
    assert BRONZE in sync(films(5))
    assert AchievementState.query.one().source == 'tautulli'


@pytest.mark.parametrize('change', [dict(ACHIEVEMENT_ENABLED=False), dict(PLEX_URL='https://outro.test')])
def test_aviso_pendente_respeita_desativacao_e_servidor(setup, monkeypatch, change):
    from app.models import XPDelivery
    from app.services.xp import notices
    config = dict(ACHIEVEMENT_NOTIFY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://example.test')
    setup.set_user_profile('2', dict(achievement_preferences=dict(webhook=True)))
    sync(films(5), **config)
    monkeypatch.setattr(notices, 'load_or_create_config', lambda: config | change)
    monkeypatch.setattr(notices, 'send', lambda *args: pytest.fail('Envio indevido'))
    notices.deliver()
    assert XPDelivery.query.one().status == 'cancelled'
