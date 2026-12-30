"""Fluxo real da loja em Chromium. As requisições da loja passam pelo Flask."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest

from app.models import RewardRedemption, Coupon, StoreEntry
from app.services.xp import store
from tests.test_configuracoes_painel import admin, tela
from tests.test_usuarios_no_navegador import navegador
from tests.test_xp_browser import conta, capture
from tests.test_xp_ledger import setup
from tests.test_xp_store import add, SCREEN, DAYS, COUPON, redeem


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
    capture(page,'#xp-store','loja-'+str(width))
    page.locator('#xp-store article button').last.click()
    page.wait_for_selector('#xp-store dialog[open]')
    capture(page,'#xp-store dialog','confirmar-'+str(width))
    page.locator('#xp-store dialog [data-content] button').click()
    page.get_by_text('Consultar com a mesma chave').click()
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
