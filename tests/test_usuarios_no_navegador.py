"""Página administrativa real, com usuários e respostas de rede simulados."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from flask import render_template

from tests.test_estatisticas_no_navegador import DIST, _chromium, _ficheiros_servidos, _saltar_ou_falhar


@pytest.fixture(scope="module")
def navegador():
    pw = pytest.importorskip("playwright.sync_api")
    executavel = _chromium()
    if not executavel or not DIST.is_dir():
        _saltar_ou_falhar("A página de usuários precisa do Chromium e do build do frontend.")
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=executavel)
        yield browser
        browser.close()


@pytest.fixture()
def pagina(app, navegador):
    from app.models import User

    admin = User(id="1", username="admin", role="admin")
    with app.test_request_context("/users"), patch("flask_login.utils._get_user", lambda: admin):
        html = render_template("users.html", app_base_url="https://pagamentos.test/")

    arquivos = _ficheiros_servidos(None)
    agora = datetime.now(timezone.utc)
    users = [dict(id=str(i), username=f"Pessoa {i}", status="active") for i in range(2, 16)]
    users[0].update(name="Júlia <b>Silva</b>", expiration_date=(agora + timedelta(days=3)).isoformat())
    users[1].update(status="inactive", expiration_date=(agora - timedelta(days=1)).isoformat())
    users[2].update(is_on_trial=True, trial_end_date=(agora + timedelta(hours=2)).isoformat())
    users[3].update(is_blocked=True, email="pessoa@example.test")
    users[4].update(id="0c80f9ca-1c75-4d15-8995-7621158429ca")

    def responder(route):
        path = urlsplit(route.request.url).path
        if path == "/users":
            route.fulfill(content_type="text/html", body=html)
        elif path == "/api/users/status":
            route.fulfill(json={"users": users, "libraries": [{"title": "Filmes"}, {"title": "Séries"}]})
        elif path.startswith("/api/invites/"):
            route.fulfill(json={"success": True, "invites": [], "ativos": 0})
        elif path.startswith("/api/"):
            route.fulfill(json={"success": True})
        elif arquivos.get(path):
            route.fulfill(path=arquivos[path])
        else:
            route.abort()

    aba = navegador.new_page(viewport={"width": 360, "height": 800}, service_workers="block")
    aba.set_default_timeout(8000)
    erros = []
    aba.on("pageerror", lambda e: erros.append(str(e)))
    aba.add_init_script("""localStorage.setItem('userListViewState', '{"filter":"antigo","sortBy":null}');""")
    aba.route("**/*", responder)
    try:
        aba.goto("http://127.0.0.1/users", wait_until="domcontentloaded")
        aba.wait_for_selector("#userGrid article")
        yield aba
        assert not erros
    finally:
        aba.close()


def test_busca_paginacao_e_vencimentos(pagina):
    p = pagina
    cards = p.locator("#userGrid article")
    assert cards.count() == 12
    assert not p.locator("#invitePanel").is_visible()
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    p.click("#userNext")
    assert cards.count() == 2
    p.fill("#searchInput", "JULIA")
    p.wait_for_selector("#userGrid article:only-child")
    assert "<b>Silva</b>" in cards.inner_text()
    assert not cards.locator("b").count()
    assert not p.locator("#userPagination").is_visible()
    p.fill("#searchInput", "0c80f9ca")
    p.wait_for_selector('article[aria-label="Pessoa 6"]')
    p.click("#resetUsers")
    p.select_option("#usersPerPage", "24")
    assert cards.count() == 14
    p.select_option("#sortSelect", "exp_desc")
    assert cards.first.get_attribute("aria-label") == "Pessoa 2"
    p.select_option("#expiryFilter", "week")
    assert cards.count() == 2
    assert p.locator("#count-trial").inner_text() == "1"
    p.click('#userTabs [data-filter="trial"]')
    assert cards.get_attribute("aria-label") == "Pessoa 4"
    p.select_option("#expiryFilter", "expired")
    assert not cards.count()
    p.click('#userTabs [data-filter="inactive"]')
    assert cards.locator('[data-action="reactivate"]').is_visible()
    p.click("#resetUsers")
    p.locator('#userTabs [data-filter="all"]').press("End")
    assert cards.get_attribute("aria-label") == "Pessoa 3"


def test_selecionar_bibliotecas_nao_altera_downloads(pagina):
    p = pagina
    p.route("**/api/users/libraries/2", lambda route: route.fulfill(json={
        "success": True, "libraries": ["Filmes"], "allow_sync": False,
    }))
    card = p.locator("#userGrid article").first
    card.locator("[aria-expanded]").click()
    card.locator('[data-action="manage-libraries"]').click()
    p.click("#modalSelectAllLibs")
    assert p.locator(".library-checkbox:checked").count() == 2
    assert not p.locator("#modalAllowSync").is_checked()
    assert "Desmarcar" in p.locator("#modalSelectAllLibs").inner_text()
    p.locator("#modalAllowSync").check(force=True)
    p.click("#modalSelectAllLibs")
    assert not p.locator(".library-checkbox:checked").count()
    assert p.locator("#modalAllowSync").is_checked()


def test_link_atual_e_copia_manual_quando_navegador_recusa(pagina):
    p = pagina
    p.evaluate("""() => {
        Object.defineProperty(navigator, 'clipboard', { value: undefined });
        document.execCommand = () => false;
    }""")
    p.route("**/api/users/payment-link/2", lambda route: route.fulfill(json={"success": True, "token": "novo"}))
    with p.expect_request("**/api/users/payment-link/2") as pedido:
        p.locator('[data-action="copy-payment-link"]').first.click()
    assert pedido.value.method == "POST"
    assert p.locator("#inviteLinkInput").input_value() == "https://pagamentos.test/pay/novo"


def test_erro_de_atualizacao_preserva_lista_e_permite_repetir(pagina):
    p = pagina
    p.route("**/api/users/status**", lambda route: route.fulfill(status=503, json={}), times=1)
    p.click("#refreshButton")
    p.wait_for_selector("#userLoadError")
    assert p.locator("#userGrid article").count() == 12
    p.click("#retryUsers")
    p.wait_for_selector('#userGrid[aria-busy="false"]')
    assert not p.locator("#userLoadError").is_visible()


def test_resposta_atrasada_nao_substitui_outro_perfil(pagina):
    p = pagina
    pendente = []
    p.route("**/api/users/profile/2", lambda route: pendente.append(route))
    p.route("**/api/users/profile/4", lambda route: route.fulfill(json={"success": True, "profile": {"name": "Carlos"}}))
    with p.expect_request("**/api/users/profile/2"):
        p.locator('article[aria-label="Pessoa 2"] [data-action="manage-profile"]').click()
    assert p.locator("#saveProfileButton").is_disabled()
    p.click("#userProfileModal #modalCancel")
    p.locator('article[aria-label="Pessoa 4"] [data-action="manage-profile"]').click()
    p.wait_for_selector("#profileName")
    with p.expect_response("**/api/users/profile/2"):
        pendente.pop().fulfill(json={"success": True, "profile": {"name": "Júlia"}})
    p.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    assert p.locator("#profileName").input_value() == "Carlos"


def test_abas_compactas_preservam_nome_acessivel(pagina):
    pagina.set_viewport_size({"width": 320, "height": 750})
    abas = pagina.locator("#userTabs")
    assert abas.locator(".tab-icon:visible").count() == 5
    assert abas.locator(".tab-count:visible").count() == 5
    assert abas.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert abas.locator(".tab-text").evaluate_all("labels => labels.every(label => label.offsetWidth <= 1)")
    abas.get_by_role("tab", name="Bloqueados").click()
    assert pagina.locator("#userGrid article").get_attribute("aria-label") == "Pessoa 5"
    pagina.set_viewport_size({"width": 1100, "height": 800})
    assert abas.locator(".tab-text").evaluate_all("labels => labels.every(label => label.offsetWidth > 1)")


def test_expansores_de_convites_e_acoes_rapidas(pagina):
    p = pagina
    botao = p.locator('#toggleInvites')
    painel = p.locator('#invitePanel')
    assert painel.evaluate('el => el.inert')
    botao.press('Enter')
    painel.wait_for(state='visible')
    assert botao.get_attribute('aria-expanded') == 'true'
    assert not painel.evaluate('el => el.inert')
    botao.press('Enter')
    painel.wait_for(state='hidden')
    assert botao.get_attribute('aria-expanded') == 'false'

    card = p.locator('#userGrid article').first
    acoes = card.locator('button[aria-expanded]')
    acoes.evaluate('button => { button.click(); button.click(); button.click(); }')
    assert acoes.get_attribute('aria-expanded') == 'true'
    card.locator('[data-action="manage-libraries"]').wait_for(state='visible')
    acoes.press('Space')
    assert card.locator('div.disclosure-panel').evaluate('el => el.inert')
    assert acoes.get_attribute('aria-expanded') == 'false'


def test_confirmacao_lote_sem_duplicar_e_repeticao(pagina):
    p = pagina
    enviados, pendentes = [], []

    def responder(route):
        corpo = route.request.post_data_json
        if corpo.get('preview'):
            route.fulfill(json=dict(scope='abc', eligible=1 if corpo.get('retry_ids') else 2))
        else:
            enviados.append(corpo)
            pendentes.append(route)

    p.route('**/api/users/update-all-limits', responder)
    p.click('#bulkActionsButton')
    p.click('#bulkUpdateLimits')
    p.click('#bulkScreenLimitModal [data-screens="-1"]')
    p.wait_for_selector('#usersConfirmationModal:visible')
    assert not enviados
    assert '(2)' in p.locator('#usersConfirmationModal').inner_text()
    with p.expect_request('**/api/users/update-all-limits'):
        p.eval_on_selector('#usersConfirmationModal #modalConfirm', 'b => { b.click(); b.click(); }')
    assert p.locator('#usersConfirmationModal #modalConfirm').is_disabled()
    p.keyboard.press('Escape')
    assert p.locator('#usersConfirmationModal').is_visible()
    pendentes.pop().fulfill(json=dict(success=False, partial=True, eligible=2, processed=2, updated=1,
                                     skipped=0, failed=1, failures=[dict(id='5', reason='failed')]))
    p.click('#retryFailures')
    p.click('#usersConfirmationModal #modalConfirm')
    assert enviados == [dict(screens=-1, scope='abc'), dict(screens=-1, scope='abc', retry_ids=['5'])]
    pendentes.pop().fulfill(json=dict(success=True, updated=1, failures=[]))
    p.wait_for_selector('#bulkResultModal:visible')
    assert not p.locator('#retryFailures').count()
