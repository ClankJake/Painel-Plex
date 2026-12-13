"""Página real da conta, incluindo as consultas independentes de cada aba."""
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import render_template

from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_users_api_authorization import _autenticar, _criar_perfil
from tests.test_usuarios_no_navegador import navegador  # noqa: F401


@pytest.fixture
def usuario(client, db_session, config_file):
    config_file(IS_CONFIGURED=True, ADMIN_USER="dono", ADMIN_USER_ID="1")
    _criar_perfil(42)
    _autenticar(client, 42, "user")
    return client


@pytest.mark.integration
def test_busca_nao_muda_o_titulo(usuario, monkeypatch):
    from app.blueprints.api import stats

    def historico(user_id, page, length, search):
        return {"success": True, "page": page, "length": length, "search": search}

    monkeypatch.setattr(stats.media_server, "get_watch_history", historico)
    dados = usuario.get("/api/statistics/user/history", query_string={
        "search": "Tom & Jerry", "page": -1, "length": 9999
    }).get_json()
    assert dados == {"success": True, "page": 1, "length": 100, "search": "Tom & Jerry"}


@pytest.mark.integration
def test_falhas_parciais_nao_escondem_o_perfil(usuario, monkeypatch):
    from app import extensions

    def indisponivel(*args, **kwargs):
        raise ConnectionError("offline")

    monkeypatch.setattr(extensions.media_server, "get_user_libraries", indisponivel)
    monkeypatch.setattr(extensions.stats_manager, "get_user_watch_details", indisponivel)
    dados = usuario.get("/api/users/account/details").get_json()
    assert dados["success"] and not dados["libraries_available"]
    assert dados["watch_stats"] == {} and dados["is_admin"] is False


@pytest.mark.integration
def test_previa_do_cupom_usa_a_diferenca_proporcional(usuario, monkeypatch):
    from app import extensions

    def calcular(screens, coupon_code, media_user_id, apply_referral_credit):
        return dict(success=True, original_price=60, coupon_applied=True,
                    discounted_price=25 if apply_referral_credit else 30)

    monkeypatch.setattr(extensions.pricing_manager, "calculate_price", calcular)
    monkeypatch.setattr(extensions.pricing_manager, "calculate_upgrade_proration",
                        lambda uid, screens: dict(eligible=True, amount=10, is_free=False))
    dados = dict(code="METADE", screens=3, include_credit=True)
    url = "/api/payments/validate-coupon"
    assert usuario.post(url, json=dados).get_json()["discounted_price"] == 25
    assert usuario.post(url, json=dict(dados, proration=True)).get_json()["discounted_price"] == 5


@pytest.fixture
def conta(app, navegador):
    from app.models import User

    arquivos = _ficheiros_servidos(None)
    erros = []
    p = navegador.new_page(viewport={"width": 360, "height": 820}, service_workers="block")
    p.set_default_timeout(4500)
    p.on("pageerror", lambda exc: erros.append(str(exc)))
    chamadas = []
    perfil = dict(success=True, username="Júlia", email="julia.silva@exemplo.test",
                  libraries=["Filmes & Séries", "<b>Shows</b>"], screen_limit="2 Tela(s)", screens=2,
                  join_date="2 de maio de 2025", expiration_info=dict(status="active", date="22 de dezembro de 2026"),
                  profile_details=dict(name="Júlia Silva", overseerr_access=True, phone_number="5511999999999"))

    def abrir(admin=False, aba="", **dados):
        perfil.update(is_admin=admin, **dados)
        user = User(id="42", username="Júlia", role="admin" if admin else "user")
        with app.test_request_context("/account"), patch("flask_login.utils._get_user", lambda: user):
            html = render_template("account.html", autoatendimento=False)
        p.route("**/account", lambda r: r.fulfill(content_type="text/html", body=html))
        p.goto("http://127.0.0.1/account" + aba, wait_until="domcontentloaded")
        p.wait_for_selector("#accountDetailsContainer")

    def responder(route):
        url = urlsplit(route.request.url)
        path = url.path
        if arquivos.get(path):
            return route.fulfill(path=arquivos[path])
        if not path.startswith("/api/"):
            return route.abort()
        chamadas.append((path, route.request.post_data_json if route.request.post_data else None))
        if path.endswith("/account/details"):
            return route.fulfill(json=perfil)
        if path.endswith("/account/devices"):
            return route.fulfill(json=dict(success=True, devices=[
                dict(player="TV <b>Sala</b>", platform="Android", last_seen=0),
                dict(player="Celular", platform="iOS", last_seen=1700000000)]))
        if path.endswith("/payments/options"):
            return route.fulfill(json=dict(success=True, prices={"2": 40, "3": 60},
                                           providers={"efi": True}, can_downgrade=True, available_credit=5))
        if path.endswith("/payments/42"):
            return route.fulfill(json=dict(success=True, payments=[
                dict(value=31, status="CONCLUIDA", created_at="2026-11-28T14:00:00Z",
                     description="Plano <b>Família</b>", coupon_code="SEM&JUROS")]))
        if path.endswith("/upgrade-quote"):
            return route.fulfill(json=dict(success=True, eligible=True, amount=10, days_remaining=15))
        if path.endswith("/create-charge"):
            return route.fulfill(json=dict(success=True, txid="simulado", pix_copy_paste="simulado", qr_code_image=""))
        if path.endswith("/validate-coupon"):
            return route.fulfill(json=dict(success=True, discounted_price=5, message="Aceito"))
        if path.endswith("/user/history"):
            query = parse_qs(url.query)
            page = int(query["page"][0])
            item = dict(title=query.get("search", ["Horizonte"])[0], subtitle=f"Episódio {page}",
                        player="TV", date="12/12/2026", percent_complete=75)
            return route.fulfill(json=dict(success=True, history=[item], pagination=dict(current_page=page, total_pages=2)))
        if path.endswith("/account/requests"):
            return route.fulfill(json=dict(success=True, requests=[]))
        return route.fulfill(json=dict(success=True, message="Salvo"))

    p.route("**/*", responder)
    try:
        yield abrir, p, chamadas
        assert not erros
    finally:
        p.close()


def test_conta_e_dados_de_contato(conta):
    abrir, p, chamadas = conta
    abrir(username="A" * 56, email="b" * 55 + "@test.local")
    assert not any("/payments/" in url for url, _ in chamadas)
    assert "<b>Shows</b>" in p.inner_text("#library-list")
    assert not p.locator("#library-list b").count()
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert p.is_disabled("#saveContactDetails")
    p.fill("#profileName", "Tom & Jerry")
    p.click("#saveContactDetails")
    p.wait_for_function("document.querySelector('#contact-result').textContent === 'Salvo'")
    assert ("/api/users/account/profile", {"name": "Tom & Jerry"}) in chamadas
    assert p.is_disabled("#saveContactDetails")
    p.route("**/account/privacy", lambda r: r.fulfill(json=dict(success=False, message="Falhou")))
    p.click('label[for="hide-leaderboard-toggle"]')
    p.wait_for_function("!document.getElementById('hide-leaderboard-toggle').checked")


def test_administrador_dispositivos_e_abas(conta):
    abrir, p, chamadas = conta
    abrir(admin=True, aba="#payment")
    assert p.is_visible("#user-admin-badge")
    assert not p.locator('[data-tab="payment"]').count()
    p.fill("#device-search", "sala")
    assert p.inner_text("#device-count") == "1/2"
    assert "TV <b>Sala</b>" in p.inner_text("#device-list-container")
    assert "1970" not in p.inner_text("#device-list-container")
    assert not any("/payments/" in url for url, _ in chamadas)


def test_historico_preserva_pagina_e_busca(conta):
    abrir, p, _ = conta
    abrir()
    p.press('[data-tab="overview"]', "End")
    p.fill("#historySearchInput", "Tom & Jerry")
    p.wait_for_selector("#history-container >> text=Tom & Jerry")
    p.click("#hist-next")
    p.wait_for_selector("#history-container >> text=Episódio 2")
    p.click('[data-tab="security"]')
    p.click('[data-tab="history"]')
    assert "Tom & Jerry" in p.inner_text("#history-container")
    assert p.is_disabled("#hist-next")
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("com_dispositivo", [True, False])
def test_historico_distribui_colunas_no_desktop_e_empilha_no_celular(conta, com_dispositivo):
    abrir, p, _ = conta
    itens = [
        dict(title="Horizonte", subtitle="S01 · E02 - A chegada", date="12/12/2026 22:36",
             player="TV da sala" if com_dispositivo else "", percent_complete=75),
        dict(title="A" * 80, date="11/12/2026", player="", percent_complete=100),
    ]
    p.route("**/user/history?*", lambda r: r.fulfill(json=dict(success=True, history=itens)))
    p.set_viewport_size({"width": 1440, "height": 900})
    abrir(aba="#history")
    tabela = p.locator("#history-container table")
    tabela.wait_for()
    assert tabela.locator('th[scope="col"]').count() == (4 if com_dispositivo else 3)
    linha = tabela.locator("tbody tr").first
    assert "22:36" in linha.inner_text()
    assert ("Não informado" in tabela.inner_text()) == com_dispositivo
    for largura in (1440, 768):
        p.set_viewport_size({"width": largura, "height": 900})
        caixa = tabela.bounding_box()
        percentual = linha.get_by_text("75%").bounding_box()
        assert percentual["x"] > caixa["x"] + caixa["width"] * .85
        assert linha.evaluate("tr => [...tr.cells].every((c, i) => c.offsetLeft === tr.closest('table').rows[0].cells[i].offsetLeft)")
        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    p.set_viewport_size({"width": 320, "height": 820})
    assert linha.get_by_text("75%").bounding_box()["y"] > linha.get_by_text("22:36").bounding_box()["y"]
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_opcoes_indisponiveis_e_troca_de_plano(conta):
    abrir, p, chamadas = conta
    abrir()
    p.route("**/payments/options", lambda r: r.fulfill(status=404, json={"message": "Sem planos"}), times=1)
    p.click("#account-renew")
    p.wait_for_selector("#payment-section [role=alert]")
    assert "Plano <b>Família</b>" in p.inner_text("#payment-history-container")
    p.click("#payment-section button")
    p.check('input[name="payment-plan"][value="3"]')
    p.wait_for_selector("#proration-toggle")
    p.fill("#couponCodeInput", "metade")
    p.click("#applyCouponBtn")
    p.wait_for_selector("#coupon-status >> text=Aceito")
    assert ("/api/payments/validate-coupon", dict(code="METADE", screens="3", proration=True, include_credit=True)) in chamadas
    assert "5,00" in p.inner_text("#initiatePixButton")
    p.fill("#couponCodeInput", "outro")
    assert "10,00" in p.inner_text("#initiatePixButton")
    p.uncheck("#proration-toggle")
    assert "55,00" in p.inner_text("#initiatePixButton")
    p.check('input[name="payment-plan"][value="2"]')
    assert "35,00" in p.inner_text("#initiatePixButton")
    assert not p.is_visible("#proration-box")
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_cotacao_atrasada_nao_altera_o_plano_ou_o_pix(conta):
    abrir, p, chamadas = conta
    abrir(aba="#payment")
    pendentes = []
    p.route("**/upgrade-quote", lambda route: pendentes.append(route))
    with p.expect_request("**/upgrade-quote"):
        p.check('input[name="payment-plan"][value="3"]')
    assert p.is_disabled("#initiatePixButton")
    p.check('input[name="payment-plan"][value="2"]')
    with p.expect_response("**/upgrade-quote"):
        pendentes[0].fulfill(json=dict(success=True, eligible=True, amount=10, days_remaining=15))
    p.click("#initiatePixButton")
    p.wait_for_selector("#pix-display")
    assert ("/api/payments/create-charge", dict(screens="2", coupon_code=None, proration=False, provider="EFI", expected_cents=3500)) in chamadas
    assert not p.is_visible("#proration-box")


def test_bloqueio_manual_nao_oferece_renovacao(conta):
    abrir, p, chamadas = conta
    abrir(aba="#payment", is_blocked=True, block_reason="manual")
    assert p.is_visible("#status-banner")
    assert not p.is_visible("#account-renew")
    assert not any("/payments/" in url for url, _ in chamadas)
