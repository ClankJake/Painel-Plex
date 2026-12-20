"""A subaba completa, em Chromium com APIs simuladas."""
from tests.test_configuracoes_painel import admin, tela
from tests.test_usuarios_no_navegador import navegador


def test_sazonal_missoes_e_extrato_em_tela_pequena(tela):
    page, open_settings, posts = tela
    page.route('**/api/xp/progress*', lambda r:r.fulfill(json=dict(enabled=True,
        level=dict(level_number=1,level_icon='A',level_name='Casual',xp=80,progress_percent=16,
                   next_level=dict(icon='B',name='Fã'),xp_for_next_level=420),
        levels=[],summary=dict(day=1,week=2,month=3))))
    page.route('**/api/xp/seasons*',lambda r:r.fulfill(json=dict(rows=[])))
    page.route('**/api/xp/events*',lambda r:r.fulfill(json=dict(rows=[dict(
        date='2026-02-03T12:00:00Z',type='play',seconds=300,base=5,bonus=0,total=5,
        title='<img src=x onerror=alert(1)>')],more=False)))
    page.route('**/api/xp/maintenance*', lambda r:r.fulfill(json=dict(success=True, users=[], closing=[
        dict(id=7, name='Outubro', end='2026-11-01T00:00:00Z', due='2026-11-02T00:00:00Z',
             pending=1, failed=1)])))
    page.route('**/api/xp/closing/7*', lambda r:r.fulfill(json=dict(success=True, more=False,
        rows=[dict(name='Ana', attempts=3, failure='active', retry='2026-11-03T00:00:00Z')])))
    page.route('**/api/xp/libraries', lambda r:r.fulfill(json=dict(success=True, rows=[
        dict(id='1',name='Filmes'), dict(id='2',name='Cinema 🎥 (Baixa Qualidade)')])))
    open_settings()
    page.select_option('#main-tabs-select','gamificacao')
    page.click('[data-subtab="xp"]')
    page.locator('details:has(#season-level-editor-rows) > summary').last.click()
    page.click('#season-level-add')
    page.locator('#season-level-editor-rows [data-role="name"]').last.fill('Top')
    page.locator('#season-level-editor-rows [data-role="threshold"]').last.fill('1e5')
    page.click('#xp-seasons > summary')
    page.fill('#XP_SEASON_CLOSING_GRACE_HOURS', '36')
    page.click('#xp-admin > summary')
    page.locator('#xp-closing button').first.click()
    assert 'Ana' in page.inner_text('#xp-closing li')
    assert 'Outubro' in page.inner_text('#xp-closing')
    page.fill('#XP_LIBRARIES','Legado')
    page.locator('#xp-libraries [data-field="XP_LIBRARIES"] input').last.check()
    assert 'Legado' in page.inner_text('#xp-libraries [role="status"]')
    page.click('#xp-protection > summary')
    page.check('#XP_PROTECT')
    page.locator('details:has(#XP_MISSIONS) > summary').last.click()
    page.check('#XP_MISSIONS')
    page.fill('#XP_REWARD_D_MOVIE','50')
    page.click('#saveButton')
    page.wait_for_selector('#save-bar',state='hidden')
    assert posts[0]['XP_SEASON_LEVEL_TABLE'][-1]['name'] == 'Top'
    assert posts[0]['XP_SEASON_LEVEL_TABLE'][-1]['threshold'] == 100000
    assert posts[0]['XP_SEASON_CLOSING_GRACE_HOURS'] == 36
    assert posts[0]['XP_LIBRARIES'] == 'Legado, 2'
    assert posts[0]['XP_PROTECT'] and posts[0]['XP_MISSIONS']
    assert posts[0]['XP_REWARD_D_MOVIE'] == 50
    page.click('#xp-panel summary')
    page.wait_for_selector('#xp-panel [data-rows] strong')
    assert 'Casual' in page.inner_text('#xp-panel')
    assert '<img' in page.inner_text('#xp-panel [data-rows]')
    assert page.locator('#xp-panel img').count() == 0
    assert page.evaluate("document.body.scrollWidth <= window.innerWidth")


import os
from pathlib import Path
from urllib.parse import urlsplit
import pytest
from tests.test_configuracoes_painel import API
from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import setup, sync, play, TS
from tests.test_xp_privacidade import hide
from tests.test_xp_closing import MANUAL


@pytest.fixture(autouse=True)
def captura(request):
    page = request.getfixturevalue('tela')[0] if 'tela' in request.fixturenames else request.getfixturevalue('conta')
    request.node.xp_page = page
    page.context.tracing.start(screenshots=True, snapshots=True, sources=False)
    yield
    if not page.is_closed():
        page.context.tracing.stop()


def capture(page,selector,name):
    if folder := os.environ.get('XP_SCREENSHOTS'):
        # Reserve espaço para a barra fixa fora da captura de componentes altos.
        target = page.locator(selector)
        previous = page.viewport_size
        height = int(target.bounding_box()['height']) + 240
        if height > previous['height']:
            page.set_viewport_size(dict(width=previous['width'], height=height))
        try:
            target.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
            target.screenshot(path=Path(folder)/(name+'.png'),animations='disabled')
        finally:
            page.set_viewport_size(previous)


def api(route,client):
    req = route.request
    path = urlsplit(req.url)
    response = client.open(path.path+'?'+path.query,method=req.method,
                           json=req.post_data_json if req.method == 'POST' else None)
    route.fulfill(status=response.status_code,content_type=response.content_type,body=response.data)


@pytest.fixture
def conta(request,setup,config_file,client,navegador,monkeypatch):
    width,dark,enabled,seasonal = request.param
    c = dict(MANUAL,XP_RESET_ENABLED=seasonal,XP_ENABLED=enabled,XP_SEASON_NAME='Primavera')
    config_file(**c)
    _autenticar(client,2,'user')
    monkeypatch.setattr('app.estatisticas_disponiveis', lambda: True)
    if enabled:
        sync(setup,[play(i,60,TS-60*i) for i in range(1,26)]+[play(26,45,TS-45)],c)
        sync(setup,[play()],c,uid='3')
        hide(['3'])
    else:
        setup.set_user_profile('2',dict(username='Ana'))
    html = client.get('/account').text
    files = _ficheiros_servidos(None)
    page = navegador.new_page(viewport=dict(width=width,height=900), service_workers='block',
                              color_scheme='dark' if dark else 'light')
    errors = []
    page.on('pageerror',lambda e:errors.append(str(e)))
    page.set_default_timeout(6500)

    def respond(route):
        path = urlsplit(route.request.url).path
        if path == '/account':
            return route.fulfill(content_type='text/html',body=html)
        if files.get(path):
            return route.fulfill(path=files[path])
        if path.startswith('/api/xp/'):
            return api(route,client)
        if path.startswith('/api/'):
            return route.fulfill(json=dict(success=True,username='Ana',profile_details={},requests=[],devices=[]))
        route.abort()

    page.context.route('**/*',respond)
    try:
        yield page
        assert not errors
    finally:
        page.close()


@pytest.mark.parametrize('conta',[(390,True,True,True),(1366,False,True,False),(390,False,False,False)],indirect=True)
def test_minha_conta(conta,request):
    page = conta
    width,dark,enabled,seasonal = request.node.callspec.params['conta']
    page.goto('http://127.0.0.1/account')
    page.wait_for_selector('#accountDetailsContainer')
    page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)',dark)
    assert not page.locator('#xp-monitor, #xp-user, [data-csv]').count()
    if not enabled:
        assert not page.locator('#xp-panel').count()
        return
    page.focus('#xp-panel > summary')
    page.keyboard.press('Enter')
    page.wait_for_selector('[data-personal] h4')
    assert 'permanente' in page.inner_text('[data-personal]').lower()
    assert ('primavera' in page.inner_text('[data-personal]').lower()) == seasonal
    assert page.locator('[data-personal] > p').count() == 1
    page.locator('[data-personal] summary').first.click()
    page.locator('[data-personal] details[open] .disclosure-body > p').first.wait_for(state='visible')
    assert '25,75' in page.inner_text('[data-personal]') and '0,25' in page.inner_text('[data-personal]')
    page.click('[data-view=events]')
    page.wait_for_selector('[data-rows] strong')
    page.locator('[data-rows] summary').first.click()
    page.locator('[data-rows] details[open] .disclosure-body > dl').first.wait_for(state='visible')
    assert '0,75' in page.inner_text('[data-rows] dl >> nth=0')
    assert page.evaluate('document.querySelector("#xp-panel").scrollWidth <= document.querySelector("#xp-panel").clientWidth')
    capture(page,'[data-personal]',f'conta-{width}')
    page.click('[data-next-page]')
    page.wait_for_function("document.querySelectorAll('[data-rows] strong').length === 1")
    page.select_option('[data-filters] [name=source]','plex')
    page.wait_for_function("document.querySelector('[data-rows]').innerText.includes('Ainda')")
    page.click('[data-view=ranking]')
    page.wait_for_selector('[data-rows] strong')
    assert 'ana2' in page.inner_text('[data-rows]') and 'ana3' not in page.inner_text('[data-rows]')
    for path in ('monitor','events?user=3','deliveries'):
        assert page.evaluate("path=>fetch('/api/xp/'+path).then(r=>r.status)",path) == 403


def test_monitor_e_persistencia(tela,admin,setup):
    page,open_settings,_ = tela
    page.set_viewport_size(dict(width=1366,height=930))
    from app.models import Task
    from app.extensions import db
    from tests.test_xp_ledger import NOW, History
    from unittest.mock import Mock
    sync(setup,[play(1,45), play(2,3600)])
    failed = History()
    failed.get_history = Mock(side_effect=TimeoutError('segredo'))
    with pytest.raises(TimeoutError):
        sync(setup,failed)
    job = Task(name='xp_batch',started_at=NOW,status='running',progress_current=10,progress_total=20,
               result='{"failed": 1}')
    db.session.add(job)
    db.session.commit()
    page.route('**'+API, lambda r:api(r,admin))
    page.route('**/api/xp/monitor*',lambda r:api(r,admin))
    page.route('**/api/xp/maintenance*',lambda r:api(r,admin))
    page.on('dialog', lambda dialog:dialog.accept())
    def load():
        open_settings()
        page.click('[data-tab="gamificacao"]')
        page.click('[data-subtab="xp"]')
    load()
    page.click('#xp-protection > summary')
    page.fill('#XP_OVERLAP_TOLERANCE_SECONDS','301')
    page.click('#saveButton')
    assert not page.locator('#XP_OVERLAP_TOLERANCE_SECONDS').evaluate('el=>el.checkValidity()')
    page.fill('#XP_OVERLAP_TOLERANCE_SECONDS','18')
    with page.expect_response('**'+API) as response:
        page.click('#saveButton')
    assert response.value.ok
    page.wait_for_selector('#save-bar',state='hidden')
    load()
    assert page.input_value('#XP_OVERLAP_TOLERANCE_SECONDS') == '18'
    page.click('#xp-monitor > summary')
    page.wait_for_selector('#xp-monitor tbody select')
    assert 'ana2' in page.inner_text('#xp-monitor')
    assert '50%' in page.inner_text('#xp-monitor [data-progress]')
    page.select_option('#xp-monitor tbody select','review')
    assert 'Tempo de espera' in page.inner_text('#xp-monitor [data-report]')
    assert 'segredo' not in page.inner_text('#xp-monitor')
    capture(page,'#xp-monitor','monitor')
    job.status, job.progress_current, job.completed_at = 'failed',20,NOW
    db.session.commit()
    page.click('#xp-monitor [data-update]')
    page.wait_for_function("document.querySelector('#xp-monitor [data-progress]').innerText.includes('100%')")
    page.set_viewport_size(dict(width=390,height=820))
    assert page.evaluate("document.body.scrollWidth <= window.innerWidth")
    page.set_viewport_size(dict(width=1366,height=930))
    page.select_option('#xp-monitor tbody select','adjust')
    page.fill('#xp-delta','10')
    page.fill('#xp-reason','Revisão')
    with page.expect_response('**/api/xp/maintenance') as response:
        page.click('[data-job=adjust]')
    assert response.value.ok
    assert admin.get('/api/xp/events?user=2&type=adjustment').json['rows'][0]['reason'] == 'Revisão'
