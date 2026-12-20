"""Transições observadas no painel real. Nenhuma espera por tempo fixo."""
import os
from pathlib import Path

import pytest

from tests.test_configuracoes_painel import admin, tela
from tests.test_usuarios_no_navegador import navegador

pytestmark = pytest.mark.integration
SIZES = [(360,800), (390,844), (768,1024), (1366,768), (1920,1080)]


def tab(page, key):
    if page.is_visible('#main-tabs-select'):
        page.select_option('#main-tabs-select', key)
    else:
        page.click(f'[data-tab="{key}"]')


def settle(group):
    group.evaluate("""async el => {
        await new Promise(requestAnimationFrame);
        const until = performance.now()+1500;
        const body = el.querySelector(':scope > .disclosure-body');
        while (body && performance.now()<until && (el.open ?
            body.scrollHeight > body.clientHeight + 1 : body.clientHeight > 0))
            await new Promise(requestAnimationFrame);
        while (performance.now()<until && el.getAnimations({subtree:true})
               .some(a=>a instanceof CSSTransition && a.playState==='running'))
            await new Promise(requestAnimationFrame);
    }""")


def motion(group, opening):
    heights = group.evaluate("""async el => {
        const frame = () => new Promise(requestAnimationFrame);
        const height = () => el.getBoundingClientRect().height;
        const samples = [height()];
        el.querySelector('summary').click();
        await frame();
        const body = el.querySelector(':scope > .disclosure-body');
        const until = performance.now()+1200;
        while (performance.now()<until && (el.open ?
               body.clientHeight===0 || body.scrollHeight > body.clientHeight+1 : body.clientHeight>0)) {
            samples.push(height());
            await frame();
        }
        samples.push(height());
        return samples;
    }""")
    a,b = heights[0], heights[-1]
    assert (b > a) == opening and abs(b-a) > 5, heights
    assert any(min(a,b)+1 < v < max(a,b)-1 for v in heights[1:-1]), heights


def test_altura_intermediaria(tela):
    page, abrir, _ = tela
    abrir()
    tab(page, 'gamificacao')
    group = page.locator('#achievement-goals')
    group.locator('summary').click(trial=True)
    motion(group, True)
    motion(group, False)


def fits(page, group):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    settle(group)
    result = group.evaluate("""el => {
        const b = el.querySelector(':scope > .disclosure-body');
        return [el.style.height, b.scrollHeight-b.clientHeight, b.scrollWidth-b.clientWidth,
            [...b.children].filter(x=>x.scrollWidth>x.clientWidth+1).map(x=>x.className)];
    }""")
    assert result[0] == '' and result[1] <= 1 and result[2] <= 1, result


@pytest.mark.parametrize('width,height', SIZES)
@pytest.mark.parametrize('dark',[False,True])
def test_grupos_e_movimento(tela, admin, width, height, dark):
    page, abrir, posts = tela
    monitor = admin.get('/api/achievements/admin').get_json()
    calls = []
    def respond(route):
        calls.append(route.request.url)
        route.fulfill(json=monitor)
    page.route('**/api/achievements/admin?*',respond)
    folder = os.getenv('EXPANSION_SCREENSHOTS')
    path = Path(folder) / f"{width}-{'escuro' if dark else 'claro'}" if folder else None
    def photo(name):
        if path:
            page.screenshot(path=path / (name+'.png'), animations='disabled')
    page.set_viewport_size(dict(width=width,height=height))
    abrir()
    page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)', dark)
    photo('geral')
    tab(page,'gamificacao')
    initial = page.locator('#gam-subtab-content-achievements > details').first
    assert initial.evaluate('el=>el.open && !el.getAnimations().length')
    group = page.locator('#achievement-goals')
    heading = group.locator(':scope > summary')
    heading.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
    heading.focus()
    y = page.evaluate('scrollY')
    closed = group.bounding_box()['height']
    rotation = heading.evaluate("el=>getComputedStyle(el,'::after').transform")
    photo('fechado')
    record = path and width in (390,1366) and dark
    if record:
        page.context.tracing.start(screenshots=True, snapshots=False, sources=False)
    page.keyboard.press('Enter')
    settle(group)
    assert initial.evaluate('el=>el.open')
    assert heading.evaluate("el=>el===document.activeElement && getComputedStyle(el,'::after').transform") != rotation
    assert abs(page.evaluate('scrollY')-y) < 2
    fits(page,group)
    photo('aberto')
    page.keyboard.press('Space')
    settle(group)
    assert abs(group.bounding_box()['height']-closed) < 1
    assert not group.evaluate('el=>el.open')
    page.keyboard.press('Tab')
    assert not group.evaluate('el=>el.contains(document.activeElement)')
    outer = page.locator('#achievement-tools')
    outer.locator(':scope > summary').first.click()
    settle(outer)
    page.wait_for_selector('[data-jobs] h4')
    assert len(calls) == 1
    nested = outer.locator('details:has([data-preview])')
    nested.locator('summary').click(trial=True)
    motion(nested,True)
    fits(page,outer)
    photo('aninhado')
    motion(outer,False)
    assert nested.evaluate('el=>el.open')
    motion(outer,True)
    assert nested.evaluate('el=>el.open')
    page.fill('[data-search-user]', 'Exemplo')
    motion(outer,False)
    motion(outer,True)
    assert page.input_value('[data-search-user]') == 'Exemplo'
    page.emulate_media(reduced_motion='reduce')
    page.wait_for_function('matchMedia("(prefers-reduced-motion:reduce)").matches')
    settle(outer)
    instant = outer.evaluate("""el=>{
        const h=el.offsetHeight;
        el.querySelector('summary').click();
        const collapsed=el.offsetHeight;
        el.querySelector('summary').click();
        return [h,collapsed,el.open,el.offsetHeight,
            el.getAnimations({subtree:true}).filter(a=>a instanceof CSSTransition).map(a=>a.transitionProperty)];
    }""")
    assert instant[1] < instant[0] and instant[2] and instant[3] == instant[0] and not instant[4], instant
    if record:
        page.context.tracing.stop(path=path / 'movimento.zip')
    page.emulate_media(reduced_motion='no-preference')
    page.click('[data-subtab="xp"]')
    motion(page.locator('#xp-score'),True)
    motion(page.locator('#xp-seasons'),True)
    fits(page,page.locator('#xp-score'))
    tab(page,'pagamentos')
    checkbox = page.locator('#EFI_USE_MTLS')
    checkbox.focus()
    checkbox.uncheck()
    conditional = page.locator('#efi-hmac-section')
    settle(conditional)
    assert conditional.is_visible()
    conditional.evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
    photo('pagamentos')
    checkbox.check()
    settle(conditional)
    assert not conditional.is_visible()
    tab(page,'notificacoes')
    page.click('[data-subtab="whatsapp"]')
    page.focus('#WHATSAPP_PROVIDER')
    page.select_option('#WHATSAPP_PROVIDER','custom')
    payload = page.locator('#whatsapp-custom-payload-wrapper')
    settle(payload)
    assert payload.is_visible()
    page.select_option('#WHATSAPP_PROVIDER','evolution')
    settle(payload)
    assert not payload.is_visible()
    page.click('nav[data-msg-group="whatsapp"] [data-msg-tab="auto"]')
    channel = page.locator('#whatsapp-auto-campos details').first
    channel.locator('summary').click(trial=True)
    motion(channel,True)
    channel.locator('summary').evaluate("el=>el.scrollIntoView({block:'center',behavior:'instant'})")
    photo('integracoes')
    fits(page,channel)
    assert not posts


def test_reversao_redimensionamento_e_conteudo(tela):
    page, abrir, posts = tela
    abrir()
    tab(page,'gamificacao')
    group = page.locator('#achievement-goals')
    group.locator('summary').click(trial=True)
    folder = os.getenv('EXPANSION_SCREENSHOTS')
    if folder:
        page.context.tracing.start(screenshots=True,snapshots=False,sources=False)
    # Reverte quando a animação já está avançada, sem adivinhar um tempo de espera.
    sizes = group.evaluate("""async el=>{
        const frame=()=>new Promise(requestAnimationFrame);
        const header=el.querySelector('summary');
        const height=()=>el.getBoundingClientRect().height;
        const closed=height();
        const body=el.querySelector('.disclosure-body');
        header.click();
        await frame();
        const limit=performance.now()+1000;
        while (height()<closed+body.scrollHeight*.6 && performance.now()<limit) await frame();
        const mid=height();
        header.click();
        const reversed=height();
        await frame();
        for (let i=0;i<10;i++) header.click();
        while (height()>closed+1 && performance.now()<limit) await frame();
        const final=height();
        header.click();
        await frame();
        const message=document.createElement('p');
        message.textContent='Validação: verifique os campos. '.repeat(15);
        body.prepend(message);
        return [closed,mid,reversed,final];
    }""")
    closed,mid,reversed_height,final = sizes
    assert abs(mid-reversed_height)<2 and abs(closed-final)<1 and mid>closed+5
    page.set_viewport_size(dict(width=844,height=390))
    settle(group)
    fits(page,group)
    before = group.bounding_box()['height']
    group.evaluate("""async el=>{
        const message=document.createElement('p');
        message.textContent='Alteração assíncrona. '.repeat(30);
        await new Promise(requestAnimationFrame);
        el.querySelector('.disclosure-body').append(message);
    }""")
    assert group.bounding_box()['height'] > before
    page.set_viewport_size(dict(width=360,height=800))
    page.evaluate('document.documentElement.classList.toggle("dark")')
    fits(page,group)
    assert group.evaluate("""async el=>{
        const copy=el.cloneNode(true);
        el.after(copy);
        copy.querySelector('summary').click();
        await new Promise(requestAnimationFrame);
        const animations=copy.getAnimations({subtree:true});
        copy.remove();
        await new Promise(requestAnimationFrame);
        return !animations.some(a=>a.playState==='running');
    }""")
    if folder:
        page.context.tracing.stop(path=Path(folder) / 'reversao.zip')
    assert not posts


def test_menu_e_notificacoes(tela):
    page, abrir, _ = tela
    abrir()
    menu = page.locator('#mobile-menu-button')
    bell = page.locator('#notification-button')
    panel = page.locator('#notification-panel')
    for reduced in ('no-preference', 'reduce'):
        page.emulate_media(reduced_motion=reduced)
        menu.focus()
        page.keyboard.press('Enter')
        settle(page.locator('#mobile-menu'))
        assert menu.get_attribute('aria-expanded') == 'true'
        assert page.locator('#mobile-menu').evaluate('el=>!el.inert && el.offsetHeight>0')
        page.keyboard.press('Escape')
        assert menu.evaluate('el=>el===document.activeElement')
        bell.click()
        settle(panel)
        assert panel.evaluate('el=>!el.inert && el.offsetHeight>0')
        assert bell.get_attribute('aria-expanded') == 'true'
        page.keyboard.press('Escape')
        if reduced != 'reduce':
            settle(panel)
        assert panel.evaluate('el=>el.inert && !el.offsetHeight')
        assert bell.evaluate('el=>el===document.activeElement')
        assert bell.get_attribute('aria-expanded') == 'false'


def test_atualizacao_agendada_sem_duplicar(tela, admin, data_manager, monkeypatch):
    import re
    from tests.test_conquistas_p3 import BASE, login
    from tests.test_estatisticas_no_navegador import _ESTATISTICAS

    page, _, _ = tela
    data_manager.set_user_profile('2',dict(username='Rafael'))
    login(admin)
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    html = admin.get('/statistics').text
    result = admin.get(BASE+'mine').get_json()
    requests = []
    def refresh(route):
        requests.append(route.request.url)
        markup = re.sub(r'data-refresh-seconds="\d+"', 'data-refresh-seconds="60"', result['html'])
        route.fulfill(json=dict(html=markup+f'<span data-refresh-count="{len(requests)}"></span>'))
    page.route('**/statistics',lambda route: route.fulfill(content_type='text/html',body=html))
    page.route('**/api/statistics',lambda route: route.fulfill(json=_ESTATISTICAS))
    page.route('**'+BASE+'mine',refresh)
    page.clock.install()
    page.goto('http://127.0.0.1/statistics',wait_until='domcontentloaded')
    header = page.locator('#achievement-center > summary')
    header.click()
    page.wait_for_selector('[data-filter]')
    page.select_option('[data-filter]', 'locked')
    assert len(requests) == 1
    page.clock.fast_forward(61000)
    page.wait_for_selector('[data-refresh-count="2"]',state='attached')
    assert page.input_value('[data-filter]') == 'locked'
    header.click()
    page.wait_for_selector('#achievement-center:not([open])',state='attached')
    page.clock.fast_forward(61000)
    assert len(requests) == 2
