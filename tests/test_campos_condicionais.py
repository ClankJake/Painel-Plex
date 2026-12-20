"""Homologação dos campos de configuração com o CSS compilado."""
import os
from pathlib import Path

import pytest

from tests.test_configuracoes_painel import admin, tela
from tests.test_estatisticas_no_navegador import _chromium
from tests.test_expansao_visual import SIZES, tab, settle

pytestmark = pytest.mark.integration


@pytest.fixture(scope='module')
def navegador():
    pw = pytest.importorskip('playwright.sync_api')
    engine = os.environ.get('PAINEL_MOTOR', 'chromium')
    opts = {}
    if engine == 'chromium':
        if not _chromium():
            if os.getenv('PAINEL_EXIGE_NAVEGADOR'):
                pytest.fail('Chromium obrigatório')
            pytest.skip('Chromium indisponível')
        opts['executable_path'] = _chromium()
    with pw.sync_playwright() as playwright:
        browser = getattr(playwright, engine).launch(**opts)
        yield browser
        browser.close()


def mudar(page, controle, painel, valor, atraso=0):
    # Mede a mesma transição antes e depois da troca de foco.
    return page.evaluate("""async ([id, selector, value, delay])=>{
        const el=document.getElementById(id), box=document.querySelector(selector);
        const frame=()=>new Promise(requestAnimationFrame);
        el.focus();
        const initial=box.offsetHeight;
        if (el.type==='checkbox') el.click();
        else {
            el.value=value;
            el.dispatchEvent(new Event('change',{bubbles:true}));
        }
        const anim=()=>box.getAnimations().find(a=>a.transitionProperty==='height');
        const height=box.offsetHeight;
        const transition=anim();
        if (transition) {
            while (transition.playState==='running' && transition.currentTime <= delay) await frame();
        }
        const mid=box.offsetHeight, opacity=Number(getComputedStyle(box).opacity);
        el.blur();
        const after=box.offsetHeight;
        const same=transition && transition===anim();
        const limit=performance.now()+1500;
        while (box.getAnimations().length && performance.now()<limit) await frame();
        await frame();
        return {initial,height,mid,after,opacity,same,final:box.offsetHeight,
            hidden:getComputedStyle(box).display==='none',
            advanced:CSS.supports('interpolate-size','allow-keywords') &&
                     CSS.supports('transition-behavior','allow-discrete')};
    }""",[controle,painel,valor,atraso])


@pytest.mark.parametrize('campo,area,valor,aba,subaba', [
    ('EFI_USE_MTLS','#efi-hmac-section',None,'pagamentos',None),
    ('WHATSAPP_PROVIDER','#whatsapp-custom-payload-wrapper','custom','notificacoes','whatsapp'),
    ('REFERRAL_REWARD_TYPE','[data-modalidade-indicacao=credit]','credit','gamificacao','referral')])
def test_troca_de_foco(tela,campo,area,valor,aba,subaba):
    page,abrir,posts=tela
    abrir()
    tab(page,aba)
    if subaba:
        page.click(f'[data-subtab="{subaba}"]')
    original=page.input_value('#'+campo)
    page.locator('#'+campo).scroll_into_view_if_needed()
    folder = os.getenv('PAINEL_TRACES')
    if folder:
        page.context.tracing.start(screenshots=True, snapshots=False, sources=False)
    for abrir_grupo in (True, False):
        r=mudar(page,campo,area,valor if abrir_grupo else original,50)
        assert r['hidden'] != abrir_grupo and (r['final']>0) == abrir_grupo, r
        if r['advanced']:
            assert r['same'] and abs(r['mid']-r['after'])<=1, r
            assert 0 < r['opacity'] < 1 and 0 < r['mid'] < max(r['initial'],r['final']), r
    if folder:
        page.context.tracing.stop(path=Path(folder)/f'{campo}.zip')
    assert not posts


def terminou(page):
    page.wait_for_function("""() => !document.querySelector('[data-disclosure-animating]') &&
        !document.getAnimations().some(a=>a.transitionProperty==='grid-template-rows' &&
            a.playState==='running')""")


def test_recolher_com_foco_interno(tela):
    page, abrir, _ = tela
    abrir()
    tab(page, 'gamificacao')
    group = page.locator('#achievement-goals')
    header = group.locator(':scope > summary')
    header.focus()
    page.keyboard.press('Enter')
    settle(group)
    field = group.locator('input').first
    field.wait_for(state='visible')
    field.focus()
    assert field.evaluate('el=>el===document.activeElement')
    header.evaluate('el=>el.click()')
    settle(group)
    assert field.is_hidden()
    assert header.evaluate('el=>el===document.activeElement')
    page.keyboard.press('Tab')
    assert group.evaluate('el=>!el.contains(document.activeElement)')


@pytest.mark.parametrize('delay',[50,100])
def test_tab_durante_expansao(tela,delay):
    page, abrir, _ = tela
    abrir()
    tab(page,'pagamentos')
    checkbox = page.locator('#EFI_USE_MTLS')
    box = page.locator('#efi-hmac-section')
    checkbox.focus()
    page.keyboard.press('Space')
    if page.evaluate("CSS.supports('interpolate-size','allow-keywords')"):
        page.wait_for_function("""delay=>{
            const panel=document.getElementById('efi-hmac-section');
            const anim=panel.getAnimations().find(a=>a.transitionProperty==='height');
            return !anim || anim.currentTime>=delay;
        }""",arg=delay)
    page.keyboard.press('Tab')
    assert page.evaluate("document.activeElement.id==='EFI_SANDBOX'")
    page.keyboard.press('Shift+Tab')
    assert checkbox.evaluate('el=>el===document.activeElement')
    terminou(page)
    assert box.is_visible()
    box.locator('input').focus()
    checkbox.evaluate('el=>el.click()')
    assert checkbox.evaluate('el=>el===document.activeElement')
    terminou(page)
    assert box.is_hidden() and box.evaluate('el=>el.inert && el.getAttribute("aria-hidden")==="true"')


def test_sem_recursos_avancados(tela):
    page, abrir, _ = tela
    abrir()
    # Simula um motor que ignora os blocos @supports das transições discretas.
    removed = page.evaluate("""()=>{
        let n=0;
        function prune(sheet){
            for(let i=sheet.cssRules.length-1;i>=0;i--){
                const rule=sheet.cssRules[i];
                if(rule instanceof CSSSupportsRule && /allow-discrete/.test(rule.conditionText)){
                    sheet.deleteRule(i);
                    n++;
                } else if(rule.cssRules && rule.deleteRule) prune(rule);
            }
        }
        for(const sheet of document.styleSheets) if(!sheet.href || sheet.href.startsWith(location.origin)) prune(sheet);
        return n;
    }""")
    assert removed >= 2
    tab(page, 'gamificacao')
    header = page.locator('#achievement-goals > summary')
    header.focus()
    for key in ('Space','Enter'):
        page.keyboard.press(key)
        assert page.locator('#ACHIEVEMENT_MOVIE_MARATHON_BRONZE').is_visible() == (key=='Space')
    tab(page, 'pagamentos')
    page.uncheck('#EFI_USE_MTLS')
    assert page.is_visible('#efi-hmac-section')
    page.check('#EFI_USE_MTLS')
    assert not page.is_visible('#efi-hmac-section')


@pytest.mark.parametrize('width,height', SIZES)
@pytest.mark.parametrize('dark', [False, True])
def test_fluxo_visual(tela, admin, width, height, dark):
    page, abrir, posts = tela
    calls = []
    monitor = admin.get('/api/achievements/admin').get_json()

    def respond(route):
        calls.append(route.request.url)
        route.fulfill(json=monitor)

    page.route('**/api/achievements/admin?*', respond)
    page.set_viewport_size(dict(width=width, height=height))
    page.add_init_script("""window.initialTransitions=[];
        document.addEventListener('transitionrun',e=>{
            if(e.target.matches('[data-disclosure-animating]')) window.initialTransitions.push(e.propertyName);
        });""")
    abrir()
    page.evaluate('d=>document.documentElement.classList.toggle("dark",d)',dark)
    assert page.evaluate('!initialTransitions.length')
    folder = os.getenv('PAINEL_TRACES')
    record = folder and width in (390,1366) and dark == (width==390)
    if record:
        page.context.tracing.start(screenshots=True, snapshots=False, sources=False)

    tab(page,'pagamentos')
    mtls=page.locator('#EFI_USE_MTLS')
    mtls.scroll_into_view_if_needed()
    mtls.focus()
    page.keyboard.press('Space')
    page.keyboard.press('Tab')
    terminou(page)
    assert page.is_visible('#EFI_WEBHOOK_HMAC_SECRET')
    page.keyboard.press('Shift+Tab')
    page.keyboard.press('Space')
    page.keyboard.press('Tab')
    terminou(page)
    assert not page.is_visible('#EFI_WEBHOOK_HMAC_SECRET')
    for _ in range(4):
        mtls.evaluate('el=>el.click()')
    terminou(page)
    assert mtls.is_checked()

    tab(page,'notificacoes')
    page.click('[data-subtab="whatsapp"]')
    provider=page.locator('#WHATSAPP_PROVIDER')
    provider.scroll_into_view_if_needed()
    provider.focus()
    for value in ('custom','evolution','custom'):
        provider.select_option(value)
    payload=page.locator('#whatsapp-custom-payload-wrapper textarea')
    payload.focus()
    payload.fill('{"teste":1}')
    terminou(page)
    assert payload.evaluate('el=>el===document.activeElement')
    provider.select_option('evolution')
    terminou(page)
    assert payload.is_hidden() and provider.evaluate('el=>el===document.activeElement')
    provider.select_option('custom')
    terminou(page)
    assert payload.input_value()=='{"teste":1}'

    tab(page,'gamificacao')
    page.click('[data-subtab="referral"]')
    reward=page.locator('#REFERRAL_REWARD_TYPE')
    reward.scroll_into_view_if_needed()
    reward.focus()
    reward.select_option('credit')
    page.focus('#REFERRAL_REWARD_CREDIT')
    page.fill('#REFERRAL_REWARD_CREDIT','12')
    terminou(page)
    assert page.is_disabled('#REFERRAL_REWARD_DAYS')
    for value in ('days','credit'):
        reward.select_option(value)
        terminou(page)
    assert page.input_value('#REFERRAL_REWARD_CREDIT')=='12'

    page.click('[data-subtab="achievements"]')
    outer=page.locator('#achievement-tools')
    heading=outer.locator(':scope > summary')
    heading.scroll_into_view_if_needed()
    heading.focus()
    page.keyboard.press('Enter')
    page.wait_for_selector('[data-jobs] h4')
    settle(outer)
    terminou(page)
    nested=outer.locator('details:has([data-preview])')
    nested.locator('summary').focus()
    page.keyboard.press('Space')
    terminou(page)
    settle(nested)
    nested.locator('[data-preview]').wait_for(state='visible')
    assert nested.locator('[data-preview]').is_visible()
    assert len(calls)==1
    outer.locator('[data-search-user]').fill('Ana')
    page.emulate_media(reduced_motion='reduce')
    heading.focus()
    page.keyboard.press('Enter')
    assert not outer.locator('[data-search-user]').is_visible()
    page.keyboard.press('Space')
    assert nested.evaluate('el=>el.open')
    assert page.input_value('[data-search-user]')=='Ana'
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if record:
        page.context.tracing.stop(path=Path(folder)/f'{width}.zip')
    assert not posts


def test_salvar_apos_alternar(tela):
    page, abrir, posts = tela
    abrir()
    tab(page, 'gamificacao')
    page.click('[data-subtab="referral"]')
    reward = page.locator('#REFERRAL_REWARD_TYPE')
    reward.select_option('credit')
    page.fill('#REFERRAL_REWARD_CREDIT', '12')
    for value in ('days', 'credit'):
        reward.select_option(value)
        terminou(page)
    page.click('#saveButton')
    page.wait_for_selector('#save-bar', state='hidden')
    assert len(posts) == 1 and posts[0]['REFERRAL_REWARD_TYPE'] == 'credit'
    assert float(posts[0]['REFERRAL_REWARD_CREDIT']) == 12


def test_rotacao_intermediaria(tela):
    page, abrir, _ = tela
    abrir()
    tab(page, 'gamificacao')
    header = page.locator('#achievement-goals > summary')
    for _ in range(2):
        samples = header.evaluate("""async el => {
            const transform = () => getComputedStyle(el,'::after').transform;
            const frames = [transform()];
            el.click();
            const end = performance.now()+420;
            while(performance.now() < end){
                await new Promise(requestAnimationFrame);
                frames.push(transform());
            }
            return frames;
        }""")
        assert samples[0] != samples[-1] and len(set(samples)) > 2, samples
