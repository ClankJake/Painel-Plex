"""Fluxo real da loja em Chromium. As requisições da loja passam pelo Flask."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from unittest.mock import Mock

import pytest

from app import extensions
from app.extensions import db
from app.models import RewardRedemption, Coupon, StoreEntry, RewardItem, UserProfile, agora_utc
from app.services.xp import store, screens, store_jobs
from tests.test_configuracoes_painel import admin as admin, tela as tela
from tests.test_usuarios_no_navegador import navegador as navegador
from tests.test_xp_browser import conta as conta, capture
from tests.test_xp_ledger import setup as setup
from tests import test_loja_periodos as periods
from tests.test_xp_store import add, SCREEN, DAYS, COUPON, redeem


shop = periods.shop


def bridge(route, client, lost=None):
    req = route.request
    path = urlsplit(req.url)
    key = req.headers.get('idempotency-key')
    response = client.open(path.path+'?'+path.query, method=req.method,
                           json=req.post_data_json if req.method != 'GET' else None,
                           headers={'Idempotency-Key': key} if key else {})
    if key and lost is not None:
        lost.append(key)
        if len(lost) == 1:
            return route.abort()
    route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)


def seed(dm, config_file):
    config_file(XP_STORE_ENABLED=True, XP_STORE_STACK=False)
    dm.set_user_profile('2',dict(username='Marina',screen_limit=2,
        expiration_date=(datetime.now(timezone.utc)+timedelta(days=30)).isoformat()))
    store.initial_credit('2', 1200, 'Abertura')
    add(DAYS, name='Tempo de sobra', icon='📅', cost_xp=600, max_per_user=1, limit_period='month')
    screen = add(SCREEN, name='Sessão em família', icon='📺', cost_xp=150)
    add(COUPON, name='Desconto na renovação', icon='🎟️', cost_xp=350, max_stock=30)
    redeem(screen)


@pytest.mark.parametrize('conta',[(390,True,True,False),(1366,False,True,False)],indirect=True)
def test_loja_e_repeticao_pos_timeout(conta, client, setup, config_file):
    seed(setup, config_file)
    page = conta
    if page.viewport_size['width'] < 500:
        page.add_init_script("Object.defineProperty(navigator,'clipboard',{value:undefined})")
    else:
        page.add_init_script("Object.defineProperty(navigator,'clipboard',{value:{writeText:t=>window.copied=t}})")
    keys = []
    page.route('**/api/xp/store**',lambda route:bridge(route,client,keys))
    page.goto('http://127.0.0.1/account')
    width = page.viewport_size['width']
    page.evaluate('dark=>document.documentElement.classList.toggle("dark", dark)',width < 500)
    page.wait_for_selector('#xp-store > summary')
    page.locator('#xp-store > summary').press('Enter')
    page.wait_for_selector('#xp-store [data-offers] article')
    assert page.locator('#xp-store article button:disabled').count() == 1
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#xp-store').evaluate('el=>Promise.all(el.getAnimations().map(a=>a.finished))')
    capture(page,'#xp-store','loja-'+str(width))
    page.locator('#xp-store article button').last.click()
    page.wait_for_selector('#xp-store dialog[open]')
    capture(page,'#xp-store dialog','confirmar-'+str(width))
    page.locator('#xp-store dialog [data-content] button').click()
    page.get_by_text('Consultar com a mesma chave').click()
    page.wait_for_selector('#xp-store dialog code')
    assert 'Resgate concluído' in page.inner_text('#xp-store dialog')
    assert page.inner_text('#xp-store dialog code') == Coupon.query.one().code
    capture(page,'#xp-store dialog','comprovante-'+str(width))
    page.get_by_role('button', name='Copiar código', exact=True).click()
    page.wait_for_selector('dialog :text("Código copiado.")')
    if width >= 500:
        assert page.evaluate('window.copied') == Coupon.query.one().code
    page.keyboard.press('Escape')
    page.wait_for_selector('#xp-store dialog',state='hidden')
    page.click('#xp-store [data-history]')
    page.wait_for_selector('#xp-store dialog code')
    assert page.inner_text('#xp-store dialog code') == Coupon.query.one().code
    assert len(keys) == 2 and keys[0] == keys[1] and RewardRedemption.query.count() == 2
    page.keyboard.press('Escape')
    assert page.locator('#xp-store [data-history]').evaluate('el=>el === document.activeElement')
    page.click('#xp-store [data-statement]')
    page.wait_for_selector('#xp-store dialog strong')
    assert 'Crédito inicial' in page.inner_text('#xp-store dialog')


@pytest.mark.parametrize('width',[390,1366])
def test_gerenciar_loja(tela, admin, data_manager, config_file, width):
    seed(data_manager, config_file)
    data_manager.set_user_profile('3',dict(username='marina.s', name='Marina Santos'))
    page, show, posts = tela
    page.route('**/api/admin/xp/store**', lambda route:bridge(route,admin))
    page.set_viewport_size(dict(width=width,height=870))
    show()
    if width < 500:
        page.select_option('#main-tabs-select','gamificacao')
    else:
        page.click('#main-tabs [data-tab=gamificacao]')
    page.click('[data-subtab=xp]')
    page.click('#xp-store-admin > summary')
    page.wait_for_selector('#xp-store-admin [data-report] strong')
    page.check('#XP_STORE_ENABLED')
    page.evaluate('dark=>document.documentElement.classList.toggle("dark", dark)',width < 500)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#xp-store-admin').evaluate('el=>Promise.all(el.getAnimations().map(a=>a.finished))')
    capture(page,'#xp-store-admin','admin-'+str(width))
    search = page.locator('#store-filter-user')
    search.fill('mari')
    page.wait_for_selector('#store-filter-user-users [role=option]:has-text("Marina Santos")')
    capture(page,'#xp-store-admin','busca-'+str(width))
    search.press('ArrowDown')
    search.press('ArrowDown')
    search.press('Enter')
    page.wait_for_selector('[data-report] :text("Nenhum resgate concluído.")')
    search.fill('Marina')
    search.press('Enter')
    page.wait_for_selector('[data-report] :text("Sessão em família")')
    page.click('#xp-store-admin [data-credit]')
    recipient = page.locator('#store-credit-user')
    recipient.fill('mari')
    choice = page.locator('#store-credit-user-users [role=option]:has-text("Marina Santos")')
    choice.wait_for()
    capture(page,'dialog[open]','credito-'+str(width))
    choice.click()
    assert recipient.input_value() == 'marina.s · ID 3'
    recipient.fill('outra')
    assert not recipient.evaluate('el=>el.checkValidity()')
    page.wait_for_selector('dialog[open] :text("Nenhum usuário encontrado.")')
    recipient.fill('santos')
    choice.click()
    page.fill('dialog[open] [name=amount]','120')
    page.fill('dialog[open] [name=reason]','Abertura da loja')
    page.click('dialog[open] [type=submit]')
    page.wait_for_selector('#xp-store-admin [data-feedback]:has-text("marina.s")')
    assert StoreEntry.query.filter_by(user_id='3',event_id='opening').count() == 1
    page.click('#xp-store-admin [data-new]')
    page.fill('dialog[open] [name=name]','Acesso por dois dias')
    page.fill('dialog[open] [name=cost_xp]','300')
    page.fill('dialog[open] [name=days]','2')
    page.click('dialog[open] [type=submit]')
    page.wait_for_selector('#xp-store-admin [data-items] :text("Acesso por dois dias")')
    page.click('#saveButton')
    page.wait_for_selector('#save-bar',state='hidden')
    assert posts[0]['XP_STORE_ENABLED'] is True


def open_store(page):
    page.set_default_timeout(12000)
    page.goto('http://127.0.0.1/account')
    page.locator('#xp-store > summary').press('Enter')
    page.wait_for_selector('#xp-store article button')


@pytest.mark.parametrize('conta', [(390, True, True, False)], indirect=True)
def test_recupera_com_mesma_chave_apos_erros_e_reload(conta, client, setup, config_file):
    seed(setup, config_file)
    page = conta
    attempts = []
    errors = [429, 401, 403, 408, 500, 'json', 'ausente']
    def respond(route):
        req = route.request
        key = req.headers.get('idempotency-key')
        if key:
            assert key not in req.url
            attempts.append((req.method, key))
        if req.method == 'POST':
            return bridge(route, client, [])
        if key and errors:
            result = errors.pop(0)
            if result == 'json':
                return route.fulfill(body='<!doctype html>')
            if result == 'ausente':
                return route.fulfill(json=dict(success=True, found=False))
            return route.fulfill(status=result, json=dict(success=False, message='Indisponível'))
        return bridge(route, client)

    page.route('**/api/xp/store**', respond)
    open_store(page)
    page.evaluate("""() => { Object.defineProperty(document,'hidden',{value:true});
        document.dispatchEvent(new Event('visibilitychange')); }""")
    page.locator('#xp-store article button').last.click()
    page.locator('dialog[open] [data-content] button').evaluate('b=>{b.click();b.click()}')
    page.get_by_text('Consultar com a mesma chave').click()
    for _ in range(6):
        page.wait_for_selector('#xp-store [data-feedback] :text("A chave do pedido foi preservada.")')
        btn = page.get_by_text('Verificar resgate')
        old = btn.element_handle()
        btn.click()
        page.wait_for_function('b=>!b.isConnected',arg=old)
    page.wait_for_selector('#xp-store [data-feedback] :text("Pedido ainda não localizado")')
    assert not errors and not page.locator('#xp-store article button:enabled').count()
    saved = page.evaluate("JSON.parse(sessionStorage.getItem('xp:resgate:2'))")
    assert set(saved) == {'id','version','key'} and saved['key'] == attempts[0][1]
    page.reload()
    page.wait_for_function("!sessionStorage.getItem('xp:resgate:2')")
    page.locator('#xp-store > summary').press('Enter')
    page.wait_for_selector('#xp-store [data-feedback]:has-text("Benefício aplicado")')
    assert '700 XP' in page.inner_text('#xp-store [data-summary]')
    assert attempts == [('POST',saved['key'])]+[('GET',saved['key'])]*8
    assert RewardRedemption.query.count() == 2


@pytest.mark.parametrize('conta', [(1366, False, True, False)], indirect=True)
def test_conta_datas_limites_e_timers(conta, client, setup, config_file):
    seed(setup,config_file)
    page = conta
    profile = db.session.get(UserProfile, '2')
    def account(route):
        with client.application.app_context():
            end = datetime.fromisoformat(db.session.get(UserProfile,'2').expiration_date).strftime('%d/%m/%Y')
            effective = screens.effective_limit('2',2)
        route.fulfill(json=dict(success=True, username='Marina', profile_details={}, requests=[],
                                screens=2, effective_screens=effective,
                                expiration_info=dict(date=end, status='active', days_left=33)))
    page.route('**/account/details*',account)
    page.route('**/api/xp/store**',lambda route:bridge(route,client))
    open_store(page)
    original = page.inner_text('#user-expiration')
    assert page.inner_text('#user-screen-limit') == '3'
    assert '2' in page.inner_text('#user-screen-limit-note')
    page.locator('#xp-store article button').first.click()
    page.get_by_text('Confirmar por 600 XP').click()
    page.wait_for_selector('#xp-store dialog :text("Resgate concluído")')
    page.wait_for_function("d=>document.querySelector('#user-expiration').textContent!==d",arg=original)
    db.session.refresh(profile)
    assert page.inner_text('#user-expiration') == datetime.fromisoformat(profile.expiration_date).strftime('%d/%m/%Y')
    assert '450 XP' in page.inner_text('#xp-store [data-summary]')
    assert '33' in page.inner_text('#user-expiration-note')
    page.get_by_text('Meus resgates',exact=True).last.click()
    page.wait_for_selector('dialog[open] strong:text("Tempo de sobra")')
    page.keyboard.press('Escape')
    row = RewardRedemption.query.filter_by(reward_type='extra_screen_temp').one()
    item = db.session.get(RewardItem,row.reward_item_id)
    item.cooldown_days = 1
    row.expires_at = agora_utc()+timedelta(seconds=5)
    row.created_at = row.expires_at - timedelta(days=1)
    db.session.commit()
    open_store(page)
    page.wait_for_selector('[data-screen][data-until]')
    page.wait_for_selector('article [data-until]')
    page.wait_for_selector('#xp-store [data-active] [data-screen]',state='detached')
    page.wait_for_selector(f'article button[data-reward="{item.id}"]:enabled')
    page.wait_for_function("document.querySelector('#user-screen-limit').textContent==='2'")
    assert profile.screen_limit == 2


def widths(page, selector):
    for width in [360,390,768,1024,1366,1920]:
        page.set_viewport_size(dict(width=width,height=850))
        for dark in [True, False]:
            page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)',dark)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'), (width,dark)
            assert page.locator(selector).evaluate('e=>e.scrollWidth<=e.clientWidth+1'), (width,dark)


@pytest.mark.parametrize('conta', [(360,True,True,False)], indirect=True)
def test_larguras_progressao_e_historico(conta, client, setup, config_file):
    seed(setup,config_file)
    add(DAYS, cost_xp=100000000, name='M'*100, description='a'*500)
    for i in range(5):
        redeem(add(COUPON, cost_xp=1), 'teste'+str(i))
    page = conta
    page.route('**/api/xp/store**',lambda route:bridge(route,client))
    open_store(page)
    page.wait_for_selector('article :text("Faltam")')
    widths(page,'#xp-store')
    page.click('#xp-store [data-history]')
    page.select_option('dialog[open] select','expired')
    page.wait_for_selector('dialog[open] :text("Você ainda não fez resgates.")')
    page.select_option('dialog[open] select','completed')
    page.wait_for_selector('dialog[open] code')
    widths(page,'#xp-store dialog[open]')
    page.keyboard.press('Escape')
    assert page.locator('#xp-store [data-history]').evaluate('el=>el===document.activeElement')


def test_duplicar_revisar_e_filtrar(tela,admin,data_manager,config_file,monkeypatch):
    seed(data_manager, config_file)
    config_file(XP_STORE_STACK=True, XP_STORE_ATTEMPTS=1)
    remote = Mock()
    remote.esta_disponivel.return_value = True
    remote.definir_limite.side_effect = TimeoutError()
    remote.limite_individual.return_value = 4
    monkeypatch.setattr(extensions, 'media_server', Mock(stream_limit=remote))
    redeem(add(SCREEN,name='Tela pendente'),'outro')
    row = RewardRedemption.query.filter_by(status='manual_review').one()
    page, show, _ = tela
    page.set_default_timeout(12000)
    page.route('**/api/admin/xp/store**',lambda route:bridge(route,admin))
    show()
    page.select_option('#main-tabs-select','gamificacao')
    page.click('[data-subtab=xp]')
    page.click('#xp-store-admin > summary')
    panel = page.locator('#xp-store-admin')
    panel.locator('[data-report] button:text("Detalhes")').first.wait_for()
    recovery = panel.locator('summary:has-text("Recuperação de falhas")')
    recovery.click()
    page.wait_for_selector('#XP_STORE_ATTEMPTS')
    assert recovery.get_attribute('aria-expanded') == 'true'
    page.emulate_media(reduced_motion='reduce')
    recovery.press('Enter')
    page.wait_for_selector('#XP_STORE_ATTEMPTS',state='hidden')
    assert recovery.get_attribute('aria-expanded') == 'false'
    panel.locator('[data-items] button:text("Duplicar")').nth(1).click()
    assert page.input_value('dialog[open] [name=is_active]') == 'no'
    page.fill('dialog[open] [name=name]','Segunda tela')
    page.wait_for_selector('dialog[open] article :text("Segunda tela")')
    page.click('dialog[open] [type=submit]')
    panel.locator('[data-items] strong:has-text("Segunda tela")').wait_for()
    duplicate = RewardItem.query.filter_by(name='Segunda tela').one()
    assert not duplicate.is_active and duplicate.stock_used == 0
    panel.locator('[data-filter=status]').select_option('manual_review')
    panel.locator('[data-apply]').click()
    panel.locator('[data-report] :text("Sessão em família")').wait_for(state='detached')
    panel.locator('[data-report] button:text("Detalhes")').click()
    page.wait_for_selector('dialog[open] button:text("Confirmar resolução")')
    capture(page,'dialog[open]','revisao-390')
    widths(page,'dialog[open]')
    page.click('dialog[open] button:text("Confirmar resolução")')
    confirm = page.locator('dialog[open]').last
    confirm.locator('[name=reason]').fill('Tela verificada no servidor')
    confirm.locator('[type=checkbox]').check()
    confirm.locator('[type=submit]').click()
    page.wait_for_selector('dialog[open] :text("Situação atualizada.")')
    db.session.refresh(row)
    assert row.status == 'completed' and row.resolved_by and row.delivered_at
    assert remote.definir_limite.call_count==1
    page.keyboard.press('Escape')
    store_jobs.process()
    assert row.status == 'completed'


@pytest.mark.parametrize('conta', [(390,False,True,False)], indirect=True)
def test_polling_pausa_retorna_e_termina_sem_novo_post(conta,client,setup,config_file,monkeypatch):
    seed(setup,config_file)
    config_file(XP_STORE_STACK=True)
    remote = Mock()
    remote.esta_disponivel.return_value = None
    monkeypatch.setattr(extensions, 'media_server', Mock(stream_limit=remote))
    page, calls = conta, []
    def serve(route):
        if key := route.request.headers.get('idempotency-key'):
            calls.append((route.request.method,key))
        bridge(route,client)
    page.route('**/api/xp/store**',serve)
    open_store(page)
    page.locator('article:has-text("Sessão em família") button').click()
    page.wait_for_selector('dialog[open] :text("4 telas")')
    page.get_by_text('Confirmar por 150 XP').click()
    page.wait_for_selector('#xp-store [data-feedback]:has-text("Em processamento")')
    assert not page.locator('#xp-store dialog[open]').count()
    page.evaluate("""() => {Object.defineProperty(document,'hidden',{value:true,configurable:true});
        document.dispatchEvent(new Event('visibilitychange'));}""")
    row = RewardRedemption.query.filter_by(status='processing').one()
    row.next_attempt = agora_utc()
    db.session.commit()
    remote.esta_disponivel.return_value = remote.definir_limite.return_value = True
    store_jobs.process()
    assert row.status == 'completed'
    page.wait_for_timeout(5200)
    assert [c[0] for c in calls] == ['POST','GET']
    page.evaluate("() => {delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));}")
    page.wait_for_selector('#xp-store dialog :text("Resgate concluído")')
    assert '900 XP' in page.inner_text('#xp-store [data-summary]')
    page.keyboard.press('Escape')
    page.wait_for_timeout(3000)
    assert [c[0] for c in calls] == ['POST','GET','GET'] and len(set(c[1] for c in calls)) == 1
    assert page.locator('#xp-store [data-screen]').count() == 2


@pytest.mark.parametrize('conta', [(390,False,True,False)], indirect=True)
def test_reenvio_manual_4xx_5xx_preserva_o_pedido(conta,client,setup,config_file):
    seed(setup,config_file)
    page, keys, errors = conta, [], [0,429,401,500]
    def serve(route):
        if key := route.request.headers.get('idempotency-key'):
            keys.append(key)
            if route.request.method == 'GET' and errors:
                return route.fulfill(json=dict(success=True,found=False))
            if route.request.method == 'POST' and errors:
                status = errors.pop(0)
                if status:
                    return route.fulfill(status=status,json=dict(success=False))
                return bridge(route,client,[])
        bridge(route,client)
    page.route('**/api/xp/store**',serve)
    open_store(page)
    page.evaluate("Object.defineProperty(document,'hidden',{value:true})")
    page.locator('#xp-store article button').last.click()
    page.locator('dialog[open] [data-content] button').click()
    page.get_by_text('Consultar com a mesma chave').click()
    page.get_by_text('Verificar resgate').click()
    for _ in range(3):
        page.get_by_text('Reenviar o mesmo pedido').click()
        page.get_by_text('Consultar com a mesma chave').wait_for()
        assert page.evaluate("JSON.parse(sessionStorage.getItem('xp:resgate:2')).key")==keys[0]
        page.get_by_text('Consultar com a mesma chave').click()
    page.wait_for_selector('#xp-store dialog :text("Resgate concluído")')
    assert not errors and len(set(keys))==1 and RewardRedemption.query.count()==2


def pending_screen(dm, config_file, monkeypatch):
    seed(dm, config_file)
    config_file(XP_STORE_STACK=True, XP_STORE_ATTEMPTS=1)
    active = RewardRedemption.query.one()
    active.expires_at = agora_utc() + timedelta(minutes=30)
    db.session.commit()
    remote = Mock()
    remote.esta_disponivel.return_value = True
    remote.definir_limite.side_effect = TimeoutError()
    remote.limite_individual.return_value = 4
    monkeypatch.setattr(extensions, 'media_server', Mock(stream_limit=remote))
    redeem(add(SCREEN, name='Tela em análise'), 'tela')
    return RewardRedemption.query.filter_by(status='manual_review').one(), remote


@pytest.mark.parametrize('conta', [(390, True, True, False)], indirect=True)
def test_outra_sessao_sem_armazenamento(conta, client, setup, config_file, monkeypatch):
    row, remote = pending_screen(setup, config_file, monkeypatch)
    page = conta
    errors, requests = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('request', lambda r: requests.append((r.method, urlsplit(r.url).path)))
    page.add_init_script("""Object.defineProperty(window,'sessionStorage',{get(){throw new Error('Sem storage')}})""")
    page.route('**/api/xp/store**', lambda route: bridge(route, client))
    open_store(page)
    panel = page.locator('#xp-store')
    panel.locator('[data-outstanding] :text("1 resgate em análise")').wait_for()
    panel.locator('[data-screen]:has-text("Expira em")').wait_for()
    assert 'Plano de 2 telas' in panel.locator('[data-active]').inner_text()
    assert panel.locator('article:has-text("Desconto na renovação") button').is_enabled()
    assert panel.locator('article:has-text("Tela em análise") button').is_disabled()
    assert '200 XP' in panel.locator('[data-summary]').inner_text()
    capture(page, '#xp-store', 'outra-sessao-390')
    panel.locator('[data-outstanding] button').click()
    page.wait_for_selector('dialog[open] :text("Tela em análise")')
    page.click('dialog[open] button:text("Atualizar resgates")')
    page.wait_for_selector('dialog[open] .xp-badge:text("Revisão administrativa")')
    page.keyboard.press('Escape')
    page.click('#xp-store [data-statement]')
    page.wait_for_selector('dialog[open] :text("Crédito inicial")')
    assert 'Resgate' in page.inner_text('dialog[open]') and '+1' in page.inner_text('dialog[open]')
    page.keyboard.press('Escape')
    widths(page, '#xp-store')
    capture(page, '#xp-store', 'outra-sessao-1920')
    store_jobs.intervene(row.id, '1', 'resolve', row.revision, True, 'Histórico conferido')
    page.wait_for_selector('#xp-store [data-outstanding]', state='hidden')
    page.wait_for_selector('#xp-store [data-screen]', state='attached', strict=False)
    assert panel.locator('[data-screen]').count() == 2
    polls = requests.count(('GET', '/api/xp/store/pending'))
    page.wait_for_timeout(3000)
    assert polls > 0 and polls == requests.count(('GET', '/api/xp/store/pending'))
    assert not [r for r in requests if r[0] == 'POST' and '/xp/store/' in r[1]]
    assert row.status == 'completed' and remote.definir_limite.call_count == 1
    assert not errors


def test_painel_apuracao_mudanca_de_plano(tela, admin, data_manager, config_file, monkeypatch):
    row, remote = pending_screen(data_manager, config_file, monkeypatch)
    row.recovery_started = agora_utc() - timedelta(days=2)
    db.session.get(UserProfile, '2').screen_limit = 3
    db.session.commit()
    store_jobs.intervene(row.id, '1', 'verify', row.revision, True, '')
    row.recovery_started = agora_utc() - timedelta(days=2)
    db.session.commit()
    page, show, _ = tela
    page.set_default_timeout(12000)
    errors = []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.route('**/api/admin/xp/store**', lambda route: bridge(route, admin))
    show()
    page.select_option('#main-tabs-select', 'gamificacao')
    page.click('[data-subtab=xp]')
    panel = page.locator('#xp-store-admin')
    panel.locator('summary [data-attention]:has-text("1 em atenção")').wait_for()
    page.locator('#xp-store-admin > summary').click()
    panel.locator('[data-show-attention]').click()
    panel.locator('[data-report] :text("Pendente há mais de 24 horas")').wait_for()
    assert panel.locator('[data-filter=attention]').input_value() == '1'
    panel.locator('[data-report] button:text("Detalhes")').click()
    page.wait_for_selector('dialog[open] :text("Plano original")')
    for label, value in [('Plano original', '2'), ('Plano atual', '3'), ('Limite efetivo esperado', '5'),
                         ('Último limite remoto confirmado', '4'), ('Outros bônus ativos', '1')]:
        assert page.locator(f'dialog dt:text-is("{label}") + dd').inner_text() == value
    page.click('dialog[open] summary:text("Linha do tempo")')
    page.wait_for_selector('dialog[open] li :text("XP debitado")')
    assert page.locator('dialog[open] li :text("XP debitado")').count() == 1
    page.set_viewport_size({'width':390, 'height':850})
    capture(page, 'dialog[open]', 'linha-do-tempo-390')
    page.locator('dialog[open]').evaluate('el=>el.scrollTop=0')
    capture(page, 'dialog[open]', 'conflito-390')
    widths(page, 'dialog[open]')
    page.set_viewport_size({'width':1366, 'height':900})
    capture(page, 'dialog[open]', 'conflito-1366')
    for action in ('Registrar evidência', 'Aplicar tela devida'):
        page.click(f'dialog[open] button:text("{action}")')
        form = page.locator('dialog[open] form')
        assert page.locator('dialog[open]').count() == 1
        if action == 'Registrar evidência':
            form.locator('[name=finding]').select_option('absent')
            form.locator('[name=reference]').fill('Registro do provedor no chamado 859')
        else:
            remote.definir_limite.side_effect = None
            remote.definir_limite.return_value = True
        form.locator('[name=reason]').fill('Ausência de acesso confirmada')
        form.locator('[type=checkbox]').check()
        form.locator('[type=submit]').click()
        page.wait_for_selector('dialog[open] :text("Situação atualizada.")')
    db.session.refresh(row)
    assert row.status == 'completed' and panel.locator('[data-attention]').is_hidden()
    remote.definir_limite.assert_called_with('2', 5)
    assert not errors


def partial_order(config_file, monkeypatch):
    row, _ = periods.paid(config_file, monkeypatch)
    row.next_attempt = periods.ORIGIN
    db.session.commit()
    with monkeypatch.context() as clock:
        clock.setattr(store_jobs, 'agora_utc', lambda: periods.ORIGIN + timedelta(days=5))
        store_jobs.process()
    periods.document(row, 'inconclusive')
    return row


def open_investigation(tela, client):
    periods.admin(client)
    page, show, _ = tela
    page.set_default_timeout(12000)
    page.route('**/api/admin/xp/store**', lambda route: bridge(route, client))
    page.route('**/socket.io.min.js*', lambda r: r.fulfill(content_type='text/javascript',
               body='window.io=()=>({on(){},emit(){},off(){}})'))
    page.emulate_media(reduced_motion='reduce')
    show()
    page.select_option('#main-tabs-select', 'gamificacao')
    page.click('[data-subtab=xp]')
    page.click('#xp-store-admin > summary')
    page.click('#xp-store-admin [data-show-attention]')
    page.click('#xp-store-admin [data-report] button:text("Detalhes")')
    page.wait_for_selector('dialog[open] :text("Evidências disponíveis")')
    return page


def test_apuracao_parcial_e_encerramento(tela, shop, client, config_file, monkeypatch):
    row = partial_order(config_file, monkeypatch)
    page = open_investigation(tela, client)
    posts, errors = [], []
    page.on('request', lambda r: posts.append(r.url) if r.method == 'POST' else None)
    page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
    dialog = page.locator('dialog[open]')
    for label, value in [('Duração adquirida', '72 h'), ('Acesso comprovado', '0 h'),
                         ('Período incorporado', '1 h'), ('Tempo não comprovado', '71 h')]:
        assert dialog.locator(f'dt:text-is("{label}") + dd').inner_text() == value
    assert 'Entrega parcial' in dialog.inner_text()
    assert not dialog.locator('button:text("Estornar resgate")').count()
    widths(page, 'dialog[open]')
    for width in (390, 1366):
        page.set_viewport_size({'width': width, 'height': 880})
        page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)', width == 390)
        dialog.locator('dt:text("Acesso comprovado")').evaluate('el=>el.scrollIntoView({block:"center"})')
        capture(page, 'dialog[open]', f'periodo-{width}')
    dialog.locator('button:text("Encerrar após apuração")').click()
    assert dialog.count() == 1
    page.keyboard.press('Escape')
    page.wait_for_selector('dialog[open] button:text("Encerrar após apuração")')
    assert dialog.locator('button:focus').count() == 1
    dialog.locator('button:text("Encerrar após apuração")').click()
    assert 'o estoque consumido e a cota utilizada' in dialog.inner_text()
    assert 'sem devolução de XP' in dialog.inner_text()
    assert dialog.locator('[type=submit]').is_disabled()
    widths(page, 'dialog[open]')
    for width in (390, 1366):
        page.set_viewport_size({'width': width, 'height': 880})
        page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)', width == 390)
        dialog.evaluate('el=>el.scrollTop=0')
        capture(page, 'dialog[open]', f'encerrar-{width}')
    dialog.locator('[name=acknowledge]').check()
    dialog.locator('[name=reason]').fill('Curto')
    dialog.locator('[name=reference]').fill(periods.REF)
    assert dialog.locator('[type=submit]').is_disabled()
    dialog.locator('[name=reason]').fill(periods.NOTE)
    dialog.locator('[name=acknowledge]').uncheck()
    assert dialog.locator('[type=submit]').is_disabled()
    dialog.locator('[name=acknowledge]').check()
    dialog.locator('[type=submit]').press('Enter')
    page.wait_for_selector('dialog[open] :text("Situação atualizada.")')
    assert row.status == 'closed' and len(posts) == 1 and not errors
    assert 'Encerrado sem compensação' in dialog.inner_text()
    assert not dialog.locator('button:text("Encerrar após apuração")').count()


def test_reconstrucao_documental_na_interface(tela, shop, client, config_file, monkeypatch):
    row, _, _ = periods.legacy_screen(config_file, monkeypatch, previous=True)
    page = open_investigation(tela, client)
    dialog = page.locator('dialog[open]')
    assert 'Encerrar uso sem prazo recuperável' in dialog.inner_text()
    dialog.locator('button:text("Registrar evidência")').click()
    dialog.locator('[name=finding]').select_option('delivered')
    assert not dialog.locator('[name=delivered_at]').count()
    dialog.locator('[name=historical_hours]').fill('12')
    dialog.locator('[name=reference]').fill(periods.REF)
    dialog.locator('[name=reason]').fill(periods.NOTE)
    dialog.locator('[type=checkbox]').check()
    dialog.locator('[type=submit]').click()
    page.wait_for_selector('dialog[open] :text("Reconstrução administrativa")')
    assert row.snapshot == {} and row.redemption_details['reconstructed']['hours'] == 12
    assert 'Confirmar resolução' in dialog.inner_text()


@pytest.mark.parametrize('conta', [(360, True, True, False)], indirect=True)
def test_historico_parcial_fechado_e_extrato(conta, shop, client, config_file, monkeypatch):
    row = partial_order(config_file, monkeypatch)
    page = conta
    page.route('**/api/xp/store**', lambda route: bridge(route, client))
    open_store(page)
    page.click('#xp-store [data-outstanding] button')
    dialog = page.locator('#xp-store dialog[open]')
    dialog.locator('.xp-badge:text("Entrega parcial")').wait_for()
    assert 'saldo permanece reservado' in dialog.inner_text()
    capture(page, '#xp-store dialog[open]', 'parcial-assinante-360')
    store_jobs.intervene(row.id, '1', **periods.close_args(row))
    dialog.locator('button:text("Atualizar resgates")').click()
    dialog.locator('.xp-badge:text("Encerrado sem compensação")').wait_for()
    assert 'XP permaneceu debitado' in dialog.inner_text() and periods.REF not in dialog.inner_text()
    widths(page, '#xp-store dialog[open]')
    page.keyboard.press('Escape')
    page.click('#xp-store [data-statement]')
    dialog.locator(':text("Gasto líquido de 50 XP")').wait_for()
    assert '0 XP reservados' in dialog.inner_text()
    capture(page, '#xp-store dialog[open]', 'extrato-1920')
