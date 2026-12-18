"""Comparação do mesmo cenário nas páginas reais antes e depois do P4."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from tests.test_configuracoes_painel import admin, tela
from tests.test_estatisticas_no_navegador import _analise, _ESTATISTICAS, _NOVIDADES, _RECOMENDACOES
from tests.test_usuarios_no_navegador import navegador
from tests.test_users_api_authorization import _autenticar

ANTES = os.getenv('XP_VISUAL_BASE') == '1'
RESOLUCOES = [(320, 568), (360, 800), (390, 844), (412, 915), (768, 1024),
              (1024, 768), (1366, 768), (1920, 1080)]
DATA = '2026-10-07T14:00:00Z'


def amostra():
    niveis = [dict(icon=icon, name=name, threshold=xp) for icon, name, xp in [
        ('🍿', 'Espectador casual', 0), ('📺', 'Fã dedicado', 500), ('🎬', 'Cinéfilo', 1500),
        ('📝', 'Crítico amador', 3500), ('🎭', 'Crítico de cinema', 7000), ('🏆', 'Maratonista', 15000)]]
    nivel = dict(level_number=3, level_icon='🎬', level_name='Cinéfilo', xp=2750,
                 progress_percent=62.5, next_level=niveis[3], xp_for_next_level=750)
    saldo = dict(exact='2.750,75', fraction='0,75', missing='0,25')
    missoes = [dict(name=name, progress=value, goal=goal, reward=xp, done=value >= goal)
               for name, value, goal, xp in [('Minutos por dia', 30, 30, 15), ('Filmes por dia', 0, 1, 25),
                   ('Filmes por semana', 2, 3, 150), ('Dias ativos no mês', 13, 20, 400),
                   ('Sequência curta', 5, 7, 150)]]
    perfil = dict(enabled=True, level=nivel, levels=niveis, summary=dict(day=85, week=365, month=840),
                  synced=DATA, balance=saldo, missions=missoes, season=dict(id=2, name='Primavera',
                  levels=niveis, level=dict(nivel, level_number=2, level_name='Fã dedicado', level_icon='📺',
                  xp=840, next_level=niveis[2], progress_percent=34, xp_for_next_level=660),
                  balance=dict(saldo, exact='840,75'), position=2, next_reset_display='01/11/2026', days_remaining=25))
    eventos = [dict(type=kind, date=DATA, title=title, total=xp, bonus=bonus, season='Primavera',
                    reason=reason, breakdown=[['Fonte', 'Tautulli'], ['Tempo contabilizado', '1 h 15 min'],
                    ['XP base', '75'], ['Bônus de conclusão', '30'], ['XP detalhado', '105,75']])
               for kind, title, xp, bonus, reason in [('play', 'Duna: Parte Dois', 105, 30, ''),
               ('adjustment', '', -20, 0, 'Correção de lançamento'), ('ignored', 'O Resgate', 0, 0, 'Sessão sobreposta')]]
    nomes = ['Marina', 'Rafael', 'Clara', 'André', 'Sofia']
    ranking = [dict(position=n, avatar=name[0], name=name, icon='🎬', level=3, level_name='Cinéfilo',
                    xp=3000-125*n, mine=n == 2) for n, name in enumerate(nomes, 1)]
    monitor = dict(stats=dict(users=100, synced=96, errors=2, pending=2, running=1, day=1480, week=9800,
                   month=18320, missions=45, processed=721, duplicates=17, ignored=6, overlap=1, limited=2,
                   missing=0, notices=1, closing=1), season='Primavera', schedule=dict(last=DATA),
                   task=dict(state='running', done=60, total=100, percent=60, failed=2, success=58, elapsed=27),
                   rows=[dict(id=str(n), username=name, level=3, xp=2750, season_level=2, season_xp=840,
                              synced=DATA, state=state, pending=int(n == 3))
                         for n, (name, state) in enumerate(zip(nomes, ['synced','running','temporary','waiting','disabled']))])
    return dict(progress=perfil, monitor=monitor, events=dict(rows=eventos, more=True), ranking=dict(rows=ranking),
                seasons=dict(rows=[dict(id=1, name='Inverno', end=DATA, participants=38)]),
                maintenance=dict(users=[dict(id='1', username='Marina', xp=2750, synced=DATA)],
                                 task=dict(status='running', done=60, total=100, result={})),
                libraries=dict(rows=[dict(id='1', name='Filmes'), dict(id='2', name='Séries')]))


@pytest.mark.parametrize('dark', [False, True])
@pytest.mark.parametrize('width,height', [(390,844), (1366,768)])
def test_painel_visual(tela, admin, data_manager, monkeypatch, dark, width, height):
    page, abrir, _ = tela
    page.set_default_timeout(6500)
    page.set_viewport_size(dict(width=width, height=height))
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    data_manager.set_user_profile('2', dict(username='Rafael'))
    _autenticar(admin, 2, 'user')
    from flask import g
    g.pop('_login_user', None)
    fixture = amostra()
    for row in fixture['ranking']['rows'][:4]:
        row['thumb'] = f"/api/xp/avatar/amostra/{row['position']}"
    pages = {path: admin.get(path).text for path in ['/account','/statistics']}
    respostas = {'/api/statistics': _ESTATISTICAS, '/api/statistics/recently-added': _NOVIDADES,
                 '/api/statistics/recommendations': _RECOMENDACOES, '/api/statistics/user': _analise()}
    def servir(route):
        path = urlsplit(route.request.url).path
        if path in pages:
            return route.fulfill(body=pages[path], content_type='text/html')
        if path.startswith('/api/notifications'):
            return route.fulfill(json=dict(success=True, notifications=[], unread_count=0))
        if path.startswith('/api/xp/avatar/'):
            pos = int(path.split('/')[-1])
            if pos == 3:
                return route.fulfill(status=404)
            cor = ['#047857', '#4338ca', '#d97706', '#0369a1'][pos-1]
            return route.fulfill(content_type='image/svg+xml', body=f'''
                <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
                  <rect width="64" height="64" fill="{cor}"/>
                  <circle cx="32" cy="24" r="13" fill="white"/>
                  <circle cx="32" cy="65" r="24" fill="white"/>
                </svg>''')
        if path.startswith('/api/xp/'):
            return route.fulfill(json=dict(success=True, **fixture.get(path.split('/')[-1], {})))
        if path.startswith('/api/statistics'):
            return route.fulfill(json=respostas.get(path.rstrip('/'), _analise()))
        if path.startswith('/api/') and page.url.endswith('/account'):
            return route.fulfill(json=dict(success=True, username='Rafael', libraries=['Filmes','Séries'],
                profile_details={}, devices=[], requests=[], watch_stats=dict(level_info=fixture['progress']['level'])))
        route.fallback()
    page.route('**/*', servir)

    def tema():
        page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)', dark)

    def foto(nome, seletor=None):
        if pasta := os.getenv('XP_SCREENSHOTS'):
            arquivo = Path(pasta) / f"{width}-{'escuro' if dark else 'claro'}" / (nome+'.png')
            if seletor:
                el = page.locator(seletor).first
                el.wait_for()
                anterior = page.viewport_size
                h = int(el.bounding_box()['height'])+220
                if h > anterior['height']:
                    page.set_viewport_size(dict(width=width,height=h))
                el.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
                el.screenshot(path=arquivo, animations='disabled')
                page.set_viewport_size(anterior)
            else:
                page.evaluate('window.scrollTo(0,0)')
                page.screenshot(path=arquivo, full_page=True, animations='disabled')

    def conferir(seletor):
        if ANTES:
            return
        for w,h in RESOLUCOES:
            if (w < 768) != (width < 768):
                continue
            page.set_viewport_size(dict(width=w, height=h))
            # Os gráficos de Estatísticas ajustam o canvas depois do evento de resize.
            page.wait_for_function('document.body.scrollWidth <= innerWidth + 1', timeout=3000)
            assert page.locator(seletor).evaluate('el=>el.scrollWidth <= el.clientWidth + 1'), (w, seletor)
        page.set_viewport_size(dict(width=width,height=height))

    page.goto('http://127.0.0.1/account')
    page.wait_for_selector('#accountDetailsContainer')
    tema()
    if ANTES:
        page.click('#xp-panel > summary')
    page.wait_for_selector('[data-personal] h4')
    foto('01-conta')
    foto('03-permanente','[data-personal] section:first-of-type')
    foto('04-temporada','[data-personal] section:nth-of-type(2)')
    conferir('[data-personal]')
    if not ANTES:
        assert page.locator('[data-personal] [role=progressbar]').count() == 2
        assert not page.locator('#user-level-card').count()
        page.click('#xp-panel > summary')
    page.click('[data-view=levels]')
    conferir('#xp-panel')
    foto('05-niveis','#xp-panel')
    if not ANTES:
        page.keyboard.press('ArrowRight')
        page.wait_for_selector('[data-view=missions][aria-selected=true]')
    foto('06-missoes', '[data-personal]' if ANTES else '#xp-panel')
    conferir('#xp-panel')
    page.click('[data-view=events]')
    page.wait_for_selector('[data-rows] summary')
    foto('07-extrato','#xp-panel')
    page.locator('[data-rows] summary').first.click()
    foto('08-detalhes','#xp-panel')
    conferir('#xp-panel')
    page.click('[data-view=ranking]')
    page.wait_for_selector('[data-rows] strong')
    if not ANTES:
        page.wait_for_function('''() => {
            const fotos = [...document.querySelectorAll('[data-rows] article img')];
            return fotos.length === 3 && fotos.every(img => img.naturalWidth > 0);
        }''')
        assert page.locator('[data-podium] img').count() == 2
        assert page.locator('[data-rows] article').nth(2).locator('[aria-hidden=true]').first.inner_text().startswith('C')
        assert '🥇' in page.inner_text('[data-podium]')
    foto('09-ranking','#xp-panel')
    foto('10-podio','[data-rows]' if ANTES else '[data-podium]')
    conferir('#xp-panel')
    page.click('[data-view=archive]')
    page.wait_for_selector('[data-rows] button')
    foto('11-temporadas','#xp-panel')
    fixture['events'] = dict(rows=[])
    page.click('[data-view=events]')
    page.get_by_text('Ainda não há atividades neste período.').wait_for()
    foto('18-vazio','#xp-panel')
    page.route('**/api/xp/events*', lambda r:r.fulfill(status=503,json=dict(success=False)), times=1)
    page.select_option('[data-filters] [name=type]', 'play')
    page.get_by_text('Não foi possível carregar o XP. Tente novamente.').wait_for()
    foto('19-erro','#xp-panel')
    pendente = []
    page.route('**/api/xp/events*', lambda r:pendente.append(r), times=1)
    with page.expect_request('**/api/xp/events*'):
        page.select_option('[data-filters] [name=type]', 'mission')
    page.wait_for_function("document.querySelector('[data-rows]').textContent.includes('Carregando')")
    foto('20-carregamento','#xp-panel')
    pendente[0].fulfill(json=dict(rows=[]))
    page.goto('http://127.0.0.1/statistics')
    tema()
    page.wait_for_selector('#statsContainer')
    if ANTES:
        page.click('#xp-panel > summary')
    page.wait_for_selector('[data-personal] h4')
    page.wait_for_selector('#statsContainer canvas',state='attached')
    if not ANTES:
        assert page.locator('#statsContainer [role=progressbar][aria-label="Nível permanente"]').count() == 1
    conferir('#xp-panel')
    foto('02-estatisticas')
    abrir()
    tema()
    if width < 768:
        page.select_option('#main-tabs-select','gamificacao')
    else:
        page.click('[data-tab=gamificacao]')
    page.click('[data-subtab=xp]')
    page.wait_for_selector('#XP_ENABLED')
    page.wait_for_selector('#xp-libraries input')
    foto('12-geral')
    for nome, campo in [('13-editor','#xp-level-editor-rows'), ('14-missoes','#XP_MISSIONS'),
                        ('15-protecao','#XP_PROTECT'), ('17-manutencao','#xp-admin')]:
        el = page.locator(campo)
        el.evaluate("el=>{for(let d=el.closest('details'); d; d=d.parentElement.closest('details'))d.open=true}")
        alvo = el.locator('xpath=ancestor-or-self::*[self::section or self::details or @id="xp-admin" or contains(@class,"rounded-xl")][1]')
        if os.getenv('XP_SCREENSHOTS'):
            alvo.evaluate("el=>el.dataset.captura='atual'")
            foto(nome, '[data-captura=atual]')
            alvo.evaluate('el=>delete el.dataset.captura')
        conferir('#gam-subtab-content-xp')
    page.click('#xp-monitor > summary')
    page.wait_for_selector('#xp-monitor tbody select')
    foto('16-monitor','#xp-monitor')
    conferir('#xp-monitor')
    if not ANTES:
        page.click('#xp-monitor details:not([data-outbox]) > summary')
        page.wait_for_selector('[data-diagnostics] .xp-badge')
        fixture['events'] = amostra()['events']
        page.select_option('#xp-monitor tbody select >> nth=0', 'events')
        page.wait_for_selector('#xp-panel [data-rows] strong')


def test_textos_extensos_e_movimento_reduzido(tela, admin, data_manager):
    page = tela[0]
    data_manager.set_user_profile('2', dict(username='Rafael'))
    _autenticar(admin, 2, 'user')
    from flask import g
    from flask_babel import refresh
    g.pop('_login_user', None)
    refresh()
    html = admin.get('/account', headers={'Accept-Language':'en'}).text
    refresh()
    amostras = amostra()
    longo = 'Cinema' * 13
    amostras['progress']['level'].update(level_name=longo, xp=12345678901)
    amostras['ranking']['rows'][0]['name'] = longo
    amostras['events']['rows'][0].update(title=longo, reason=longo*3)
    amostras['progress']['missions'] = []
    amostras['progress']['season'] = None
    page.emulate_media(reduced_motion='reduce')
    page.route('**/account',lambda r:r.fulfill(content_type='text/html',body=html))
    page.route('**/api/xp/**', lambda r:r.fulfill(json=amostras[urlsplit(r.request.url).path.split('/')[-1]]))
    page.route('**/api/users/**', lambda r:r.fulfill(json=dict(success=True,username='Ana',
        profile_details={},requests=[],devices=[],libraries=[])))
    page.goto('http://127.0.0.1/account')
    page.wait_for_selector('[data-personal] h4')
    assert page.locator('html').get_attribute('lang') == 'en'
    assert page.locator('[data-personal] section').count() == 1
    assert '12,345,678,901' in page.inner_text('[data-personal]')
    # Alternar de aba enquanto o histórico chega não deve ocultar as temporadas.
    historico = []
    page.route('**/api/xp/seasons*', lambda r: historico.append(r), times=1)
    with page.expect_request('**/api/xp/seasons*'):
        page.click('#xp-panel > summary')
    assert page.locator('[data-view=missions]').is_hidden()
    page.click('[data-view=events]')
    page.wait_for_selector('[data-rows] summary')
    historico[0].fulfill(json=amostras['seasons'])
    page.wait_for_selector('[data-view=archive]', timeout=2500)
    assert page.locator('[data-view=events]').get_attribute('aria-selected') == 'true'
    assert page.locator('[name=season] option[value="1"]').count() == 1
    # O zoom do navegador reduz a largura CSS e altera os breakpoints.
    cdp = page.context.new_cdp_session(page)
    for zoom in (1.25, 2):
        cdp.send('Emulation.setDeviceMetricsOverride',dict(width=int(1280/zoom),height=int(800/zoom),
                                                           mobile=False,deviceScaleFactor=zoom))
        for mode in ('events','ranking'):
            page.click('[data-view='+mode+']')
            page.wait_for_selector('[data-rows] strong')
            assert longo in page.inner_text('[data-rows]')
            assert page.evaluate('document.body.scrollWidth <= document.body.clientWidth + 1')
    page.click('[data-view=events]')
    page.select_option('[data-filters] [name=type]', 'play')
    page.click('[data-clear]')
    assert not page.input_value('[data-filters] [name=type]')
