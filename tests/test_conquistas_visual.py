"""Páginas reais, respostas locais e dados fictícios, sem acesso ao servidor de mídia."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.config import load_or_create_config
from app.services.achievements import admin as tasks, hub
from tests.test_conquistas import NOW, films, sync
from tests.test_conquistas_p3 import BASE, TOOLS, login
from tests.test_configuracoes_painel import admin, tela
from tests.test_estatisticas_no_navegador import _analise, _ESTATISTICAS, _NOVIDADES, _RECOMENDACOES
from tests.test_usuarios_no_navegador import navegador
from tests.test_xp_visual import amostra

pytestmark = pytest.mark.integration
SIZES = [(360,800), (390,844), (768,1024), (1366,768), (1920,1080)]


def photo(page, name, dark, selector=None):
    if folder := os.getenv('ACHIEVEMENT_SCREENSHOTS'):
        size = page.viewport_size
        path = Path(folder) / f"{size['width']}-{'dark' if dark else 'light'}" / (name+'.png')
        if selector:
            el = page.locator(selector).first
            page.set_viewport_size(dict(width=size['width'], height=max(size['height'], int(el.bounding_box()['height'])+220)))
            el.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
            el.screenshot(path=path, animations='disabled')
            page.set_viewport_size(size)
        else:
            page.screenshot(path=path, animations='disabled')


def layout(p):
    assert p.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert p.evaluate("""() => [...document.querySelectorAll('.ach-card,dialog[open],#achievement-tools')]
                       .every(el => el.scrollWidth <= el.clientWidth + 1)""")


@pytest.mark.parametrize('width,height', SIZES)
@pytest.mark.parametrize('dark', [False, True])
def test_central_e_ferramentas(tela, admin, data_manager, monkeypatch, width, height, dark):
    page, abrir, posts = tela
    page.set_viewport_size(dict(width=width, height=height))
    page.set_default_timeout(6500)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW)
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    data_manager.set_user_profile('2', dict(username='Rafael'))
    sync(films(17))
    tools = admin.get(TOOLS).get_json()
    monkeypatch.setattr(tasks, 'agora_utc', lambda: NOW)
    result = admin.post(TOOLS, json=dict(action='simulate', uid='2'))
    assert result.status_code == 200
    message = result.get_json()
    tasks.run_task(load_or_create_config())
    simulated = admin.get(TOOLS).get_json()
    from app.blueprints.api import achievements
    from app.services.achievements import service
    from tests.test_conquistas import DAY, Source
    operations = []
    login(admin)
    html = admin.get('/statistics').text
    content = admin.get(BASE+'mine').get_json()
    # Um ciclo com crédito parcial e outro totalmente limitado, seguido
    # de uma troca de meta. Os dados são os das rotas reais do painel.
    login(admin, '1', 'admin')
    config = dict(load_or_create_config(), ACHIEVEMENT_RECURRING=['movie_marathon'],
                  ACHIEVEMENT_PERIODS={'movie_marathon':'day'}, XP_PROTECT=True, XP_DAILY=40)
    monkeypatch.setattr(achievements, 'load_or_create_config', lambda: config)
    monkeypatch.setattr(service, 'agora_utc', lambda: NOW+DAY)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW+DAY)
    previous = [dict(r, row_id=100+i, date=r['date']+86400) for i,r in enumerate(films(22))]
    service.run_batch(Source(previous), dict(config, ADMIN_USER_ID=''))
    config.update(ACHIEVEMENT_MOVIE_MARATHON_GOLD=30)
    monkeypatch.setattr('app.config.load_or_create_config', lambda: config)
    simulated = admin.get(TOOLS).get_json()
    records = admin.get(BASE+'history?uid=2').get_json()
    volume = admin.get(BASE+'retention?days=0').get_json()
    first = records['rows'][0]
    args = dict(uid='2', action='revoke_one', medal=first['medal'], occurrence=first['occurrence'],
                scope=first['scope'], reason='Conferência')
    revoked = admin.post(TOOLS, json=args)
    assert revoked.status_code == 200
    after = admin.get(BASE+'history?uid=2').get_json()
    assert admin.post(TOOLS, json=dict(args, action='restore_one')).status_code == 200
    login(admin)
    recurring = admin.get(BASE+'mine').get_json()
    entries = admin.get(BASE+'mine/history?category=movie_marathon').get_json()
    fixture = amostra()
    responses = {'/api/statistics': _ESTATISTICAS, '/api/statistics/recently-added': _NOVIDADES,
                 '/api/statistics/recommendations': _RECOMENDACOES, '/api/statistics/user/2': _analise(),
                 BASE+'mine': content, TOOLS:tools, BASE+'mine/history':entries, BASE+'history':records,
                 BASE+'retention':volume, '/api/xp/progress':fixture['progress']}

    def serve(route):
        path = urlsplit(route.request.url).path.rstrip('/')
        if path == '/statistics':
            return route.fulfill(content_type='text/html', body=html)
        if path == TOOLS and route.request.method == 'POST':
            operations.append(route.request.post_data_json)
            responses[TOOLS] = simulated
            if operations[-1]['action'] == 'revoke_one':
                responses[BASE+'history'] = after
                return route.fulfill(json=revoked.get_json())
            return route.fulfill(json=message)
        if path in responses:
            return route.fulfill(json=responses[path])
        if path.startswith('/api/notifications'):
            return route.fulfill(json=dict(success=True, notifications=[], unread_count=0))
        route.fallback()

    page.route('**/*', serve)

    def theme():
        page.evaluate("dark=>document.documentElement.classList.toggle('dark',dark)", dark)

    page.goto('http://127.0.0.1/statistics', wait_until='domcontentloaded')
    theme()
    page.route('**/api/achievements/mine', lambda r: r.fulfill(json={}), times=1)
    page.click('#achievement-center > summary')
    page.click('[data-center-status] button')
    page.wait_for_selector('.ach-card')
    assert page.locator('.ach-card').count() == 8
    layout(page)
    photo(page, 'central', dark, '#achievement-center')
    card = page.locator('.ach-card[data-card-open=movie_marathon]')
    assert '85%' in card.inner_text()
    card.focus()
    page.keyboard.press('Enter')
    page.wait_for_selector('dialog[open]')
    assert page.locator('dialog[open] [data-close]').evaluate('el=>document.activeElement===el')
    layout(page)
    photo(page, 'details', dark)
    page.keyboard.press('Escape')
    assert card.evaluate('el => document.activeElement===el')
    page.select_option('[data-filter]', 'complete')
    assert page.locator('[data-no-results]').is_visible()
    for mode in ['rare','recent','locked','progress','won','all']:
        page.select_option('[data-filter]', mode)
    card.click()
    page.click('dialog[open] [data-close]')
    responses[BASE+'mine'] = recurring
    page.reload(wait_until='domcontentloaded')
    theme()
    page.click('#achievement-center > summary')
    page.wait_for_selector('.ach-card')
    layout(page)
    photo(page, 'recurring', dark, '#achievement-center')
    card.click()
    modal = page.locator('dialog[open]')
    assert '30 filmes' in modal.inner_text() and '22 filmes' in modal.inner_text()
    assert '60 XP' in modal.inner_text() and '150 XP' in modal.inner_text()
    modal.locator('.ach-tier').last.evaluate("el=>el.scrollIntoView({block:'end',behavior:'instant'})")
    photo(page, 'limits', dark)
    modal.locator('[data-occurrences]').click()
    page.wait_for_selector('[data-entries] article')
    assert '30 filmes' in modal.locator('[data-entries]').inner_text()
    layout(page)
    photo(page, 'history', dark)
    page.keyboard.press('Escape')
    abrir()
    theme()
    if page.is_visible('#main-tabs-select'):
        page.select_option('#main-tabs-select', 'gamificacao')
    else:
        page.click('[data-tab="gamificacao"]')
    page.wait_for_selector('#ACHIEVEMENT_ENABLED')
    layout(page)
    photo(page, 'settings', dark, '#gam-subtab-content-achievements')
    page.click('#achievement-goals > summary')
    page.fill('#ACHIEVEMENT_MOVIE_MARATHON_BRONZE', '15')
    page.click('#saveButton')
    assert not posts
    page.fill('#ACHIEVEMENT_MOVIE_MARATHON_BRONZE', '6')
    page.click('#saveButton')
    page.wait_for_selector('#review-changes', state='hidden')
    assert posts == [{'ACHIEVEMENT_MOVIE_MARATHON_BRONZE':6}]
    page.click('#achievement-tools > summary')
    page.wait_for_selector('[data-jobs] h4')
    page.select_option('[data-account]', '2')
    page.click('[data-operation=simulate]')
    page.wait_for_selector('[data-jobs] progress')
    assert len(operations) == 1 and operations[0]['uid'] == '2'
    assert operations[0]['action'] == 'simulate' and not operations[0]['pay']
    assert 'XP potencial' in page.locator('[data-jobs]').inner_text()
    page.check('[data-all]')
    page.once('dialog', lambda dialog: dialog.dismiss())
    page.click('[data-operation=recalculate]')
    assert len(operations) == 1
    page.uncheck('[data-all]')
    layout(page)
    photo(page, 'tools', dark, '#achievement-tools')
    page.click('[data-jobs] details summary')
    page.wait_for_selector('[data-report]')
    layout(page)
    photo(page, 'report', dark, '[data-jobs]')
    page.click('#achievement-tools details:has([data-preview]) summary')
    page.click('[data-preview]')
    page.wait_for_selector('[data-volume] .xp-grid')
    page.click('[data-load-history]')
    page.wait_for_selector('[data-operation=revoke_one]')
    page.fill('[data-reason]', 'Conferência')
    page.once('dialog', lambda dialog: dialog.accept())
    page.locator('[data-operation=revoke_one]').first.click()
    page.wait_for_selector('[data-operation=restore_one]')
    assert operations[-1]['occurrence'] == first['occurrence'] and operations[-1]['scope'] == first['scope']
    layout(page)
    photo(page, 'admin-history', dark, '[data-records]')


def test_toque_e_estados(navegador, admin, data_manager, monkeypatch):
    from flask_babel import force_locale
    from app.blueprints.api import achievements
    from app.services.achievements import service
    from tests.test_conquistas import Source
    from tests.test_estatisticas_no_navegador import _ficheiros_servidos

    config = load_or_create_config()
    monkeypatch.setattr(achievements, 'load_or_create_config', lambda: config)
    monkeypatch.setattr(hub, 'agora_utc', lambda: NOW)
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    data_manager.set_user_profile('2', dict(username='Rafael'))
    login(admin)
    html = admin.get('/statistics').text
    files = _ficheiros_servidos(None)
    errors = []
    page = navegador.new_page(viewport=dict(width=360, height=800), has_touch=True, service_workers='block')
    page.set_default_timeout(6000)
    page.on('pageerror', lambda exc: errors.append(str(exc)))

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == '/statistics':
            return route.fulfill(content_type='text/html', body=html)
        if path == BASE+'mine':
            return route.fulfill(json=content)
        if files.get(path):
            return route.fulfill(path=files[path])
        if path.startswith('/api/'):
            return route.fulfill(json={'success':False})
        route.abort()

    def show():
        page.goto('http://127.0.0.1/statistics', wait_until='domcontentloaded')
        page.tap('#achievement-center > summary')
        page.wait_for_selector('.ach-card')
        layout(page)

    page.route('**/*', serve)
    movie = '.ach-card[data-card-open=movie_marathon]'
    try:
        with force_locale('en'):
            content = admin.get(BASE+'mine').get_json()
        show()
        assert 'Movie Marathoner' in page.locator(movie).inner_text()
        assert not page.locator('.ach-card:not([data-rank="0"])').count()
        page.tap(movie)
        page.tap('dialog[open] [data-close]')
        config.update(ACHIEVEMENT_REWARDS_ENABLED=False, ACHIEVEMENT_RARITY_ENABLED=False,
                      ACHIEVEMENT_DISABLED=['director_fan'])
        sync(films(5), ACHIEVEMENT_REWARDS_ENABLED=False)
        content = admin.get(BASE+'mine').get_json()
        show()
        assert page.locator('.ach-card').count() == 7
        assert page.locator('.ach-card[data-rank="1"]').count() == 1
        assert not page.locator('[data-filter] option[value=rare]').count()
        assert '+75 XP' not in page.locator(movie).inner_text()
        offline = Source()
        offline.fail = 0
        service.run_batch(offline, config)
        content = admin.get(BASE+'mine').get_json()
        show()
        assert 'Fonte indisponível' in page.locator('#achievement-center').inner_text()
        assert page.locator(movie).get_attribute('data-status') == 'unavailable'
        config.update(ACHIEVEMENT_DISABLED=[])
        login(admin, '1', 'admin')
        for key in hub.definitions(config):
            assert admin.post(TOOLS, json=dict(action='grant', uid='2', medal=key+'_gold',
                                               reason='Cenário completo')).status_code == 200
        login(admin)
        content = admin.get(BASE+'mine').get_json()
        show()
        assert page.locator('.ach-card[data-status=complete]').count() == 8
        assert '24 / 24' in page.locator('#achievement-center').inner_text()
        page.select_option('[data-filter]', 'locked')
        assert page.locator('[data-no-results]').is_visible()
        assert not errors
    finally:
        page.close()
