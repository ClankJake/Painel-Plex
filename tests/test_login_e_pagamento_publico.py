"""Fluxos públicos do painel. Não requer contas ou cobranças reais."""
from urllib.parse import urlsplit

import pytest
from flask import render_template

from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_usuarios_no_navegador import navegador  # noqa: F401
from tests.test_users_api_authorization import _autenticar, _criar_perfil


@pytest.mark.integration
def test_token_vencido_nao_usa_a_conta_da_sessao(client, config_file, db_session):
    config_file(IS_CONFIGURED=True)
    _criar_perfil(456)
    _autenticar(client, 456, 'user')
    dados = dict(token="invalido", screens="2", code="ABCD")
    assert client.post("/api/payments/validate-coupon", json=dados).status_code == 404
    assert client.post("/api/payments/create-charge", json=dados).status_code == 400


@pytest.mark.integration
def test_credito_e_cupom_na_previa_sem_debito(client, config_file, data_manager):
    config_file(IS_CONFIGURED=True, SCREEN_PRICES={"2": 30}, REFERRAL_ENABLED=True)
    perfil = data_manager.set_user_profile("72", dict(
        username="Ana", email="ana@example.test", screen_limit=2, referral_credit=8))
    token = perfil["payment_token"]
    data_manager.create_coupon(dict(code="PROMO", discount_type="percentage", value=50, max_uses=2))
    planos = client.get("/api/payments/options", query_string={"token": token}).get_json()
    assert planos["payable_prices"] == {"2": 22}
    assert "available_credit" not in planos
    dados = dict(token=token, screens="2", code="PROMO", include_credit=True)
    resultado = client.post("/api/payments/validate-coupon", json=dados).get_json()
    assert resultado["discounted_price"] == 7
    assert "referral_credit_available" not in resultado
    divergente = client.post("/api/payments/create-charge", json=dict(
        token=token, screens="2", coupon_code="PROMO", expected_cents=600))
    assert divergente.status_code == 409
    assert data_manager.get_available_referral_credit("72") == 8


@pytest.mark.integration
def test_retorno_da_conta_e_avatar_indisponivel(client, config_file, data_manager, monkeypatch):
    from app import extensions

    config_file(IS_CONFIGURED=True)
    perfil = data_manager.set_user_profile("84", dict(username="Bia", status="active", expiration_date="2026-11-30T14:20:00"))

    def falha(uid):
        raise ConnectionError("offline")

    monkeypatch.setattr(extensions.media_server, 'get_user_by_id', falha)
    dados = client.get('/api/users/public-profile-by-token/' + perfil['payment_token']).get_json()
    assert dados['profile']['thumb'] is None
    assert dados['profile']['expiration_date_iso'].endswith('+00:00')
    conta = client.get('/auth/login?next=/account').get_data(as_text=True)
    assert 'data-config-account-return="/account"' in conta
    externo = client.get('/auth/login?next=https://example.test/').get_data(as_text=True)
    assert 'data-config-account-return=""' in externo


@pytest.fixture()
def portal(app, navegador):
    arquivos = _ficheiros_servidos(None)
    page = navegador.new_page(viewport=dict(width=320, height=760), service_workers="block")
    page.set_default_timeout(5000)
    erros, chamadas = [], []
    page.on("pageerror", lambda error: erros.append(str(error)))
    planos = dict(success=True, prices={"2": 40}, payable_prices={"2": 35}, providers={"efi": True})
    url = 'http://127.0.0.1'

    perfil = dict(expiration_date_iso="2026-01-02T03:00:00Z", expiration_date_formatted="02/01/2026")

    def abrir(login=False, local=False, inativo=False, nome="Júlia"):
        perfil["username"] = nome
        servidor = dict(short_name="Jellyfin" if local else "Plex",
                        capabilities=dict(login_delegado=not local, convites_nativos=not local))
        caminho = '/auth/login' if login else '/pay/abc'
        with app.test_request_context(caminho):
            html = render_template("login.html" if login else "payment_public.html", media_server=servidor,
                                   username=nome, token="abc", is_reactivation=inativo, account_return="/account")
        page.route(url + caminho, lambda r: r.fulfill(content_type="text/html", body=html))
        page.goto(url + caminho, wait_until="domcontentloaded")

    def responder(route):
        path = urlsplit(route.request.url).path
        if arquivos.get(path):
            return route.fulfill(path=arquivos[path])
        if path == "/account":
            return route.fulfill(content_type="text/html", body="<p>Conta</p>")
        if path.endswith("/redirect-to-auth"):
            return route.fulfill(content_type="text/html", body="<p>Plex</p>")
        if not path.startswith(("/auth/", "/api/")):
            return route.abort()
        chamadas.append((path, route.request.post_data_json if route.request.post_data else None))
        if path.endswith("/credentials"):
            return route.fulfill(status=401, json=dict(success=False, message="Verifique seu acesso."))
        if path.endswith("/public-profile-by-token/abc"):
            return route.fulfill(json=dict(success=True, profile=perfil))
        if path.endswith("/options"):
            return route.fulfill(json=planos)
        if path.endswith("/validate-coupon"):
            return route.fulfill(json=dict(success=True, message="Cupom aplicado", discounted_price=15, referral_credit_applied=5))
        if path.endswith("/create-charge"):
            return route.fulfill(json=dict(success=True, txid="exemplo", pix_copy_paste="PIX" * 80))
        if path.endswith("/status/exemplo"):
            return route.fulfill(json=dict(success=True, status="CONCLUIDA", user_status="active"))
        route.abort()

    page.context.route('**/*', responder)
    try:
        yield abrir, page, chamadas, planos
        assert not erros
    finally:
        page.close()


def test_login_local_corrige_erro_e_retorna_para_a_conta(portal):
    abrir, p, chamadas, _ = portal
    abrir(login=True, local=True)
    p.click("#credentials-submit")
    assert not chamadas
    assert p.evaluate("document.activeElement.id") == "login-username"
    p.fill("#login-username", "  ana  ")
    p.fill("#login-password", " exemplo ")
    p.click("#toggle-password")
    assert p.get_attribute("#login-password", "type") == "text"
    p.click("#credentials-submit")
    p.wait_for_selector("#credentials-error")
    assert chamadas[-1][1] == dict(username="ana", password=" exemplo ")
    assert p.input_value("#login-password") == ""
    assert p.get_attribute("#login-password", "type") == "password"
    p.route("**/login/credentials", lambda r: r.fulfill(json=dict(success=True, action="login", redirect_url="/")))
    p.fill("#login-password", "outra")
    p.click("#credentials-submit")
    p.wait_for_url("**/account")


def test_janela_bloqueada_e_fechada_antes_do_pin(portal):
    abrir, p, _, _ = portal
    abrir(login=True)
    p.evaluate("() => { window.realOpen = window.open; window.open = () => null; }")
    p.click("#login-button")
    assert p.is_enabled("#login-button") and p.is_visible("#plex-error")
    p.evaluate("() => { window.open = window.realOpen; }")
    with p.expect_popup() as popup:
        p.click("#login-button")
    popup.value.close()
    p.wait_for_selector("#login-button:enabled")
    assert p.is_visible("#plex-error")
    with p.expect_popup() as nova:
        p.click("#login-button")
    with nova.value.expect_event("close"):
        p.click("#cancel-plex")
    assert p.is_enabled("#login-button")
    assert not p.is_visible("#plex-error")


def test_pin_confirmado_na_janela_do_login(portal):
    abrir, p, _, _ = portal
    abrir(login=True)
    p.route("**/check-pin/cliente/123", lambda r: r.fulfill(json=dict(success=True, action="login", redirect_url="/")))
    with p.expect_popup() as popup:
        p.click("#login-button")
    popup.value.evaluate("opener.postMessage({type:'plexAuthPin', client_id:'cliente', pin_id:123}, location.origin)")
    p.wait_for_url("**/account")


def test_cupom_total_e_confirmacao_pix(portal):
    abrir, p, chamadas, planos = portal
    planos["providers"]["gates2b"] = True
    abrir()
    p.wait_for_selector("#paymentContainer")
    assert "35,00" in p.inner_text("#payment-total")
    assert "vencida" in p.inner_text("#access-badge")
    p.click("#coupon-disclosure summary")
    p.fill("#couponCodeInput", "ana&bia")
    p.press("#couponCodeInput", "Enter")
    p.wait_for_selector("#coupon-line")
    assert chamadas[-1][1] == dict(token="abc", code="ANA&BIA", screens="2", include_credit=True)
    assert "15,00" in p.inner_text("#payment-total")
    p.fill("#couponCodeInput", "")
    assert "35,00" in p.inner_text("#payment-total")
    p.click("#initiatePixButton")
    p.click('[data-provider=GATES2B]')
    p.wait_for_selector("#pix-display")
    assert chamadas[-1][1] == dict(token="abc", screens="2", provider="GATES2B", coupon_code=None, expected_cents=3500)
    assert p.evaluate('document.documentElement.scrollWidth <= innerWidth')
    p.evaluate("document.execCommand = () => false; Object.defineProperty(navigator,'clipboard',{value:null})")
    p.click("#copy-pix-code")
    assert "manualmente" in p.inner_text("#copy-status")
    p.route("**/status/exemplo", lambda r: r.abort(), times=1)
    p.click("#check-payment")
    p.wait_for_selector("#polling-status >> text=Não foi possível")
    p.click("#check-payment")
    p.wait_for_selector("#success-display")
    assert not p.is_visible("#pix-display")


def test_cupom_atrasado_nao_troca_o_total(portal):
    abrir, p, _, _ = portal
    abrir()
    pendentes = []
    p.route("**/validate-coupon", lambda r: pendentes.append(r))
    p.click("#coupon-disclosure summary")
    p.fill("#couponCodeInput", "anterior")
    with p.expect_request("**/validate-coupon"):
        p.click("#applyCouponBtn")
    assert p.is_disabled("#initiatePixButton")
    p.fill("#couponCodeInput", "novo")
    with p.expect_response("**/validate-coupon"):
        pendentes[0].fulfill(json=dict(success=True, message="Antigo", discounted_price=0))
    p.click("#initiatePixButton")
    p.wait_for_selector("#pix-display")
    assert "35,00" in p.inner_text("#pix-amount")


def test_reativacao_local_sem_cobranca_nao_pede_plex(portal):
    abrir, p, chamadas, planos = portal
    planos.update(payable_prices={"2": 0}, providers={"efi": True, "mercadopago": True})
    p.route("**/create-charge", lambda r: r.fulfill(json=dict(success=True, free_renewal=True, user_status="inactive")))
    p.route("**/options?*", lambda r: r.abort(), times=1)
    abrir(local=True, inativo=True)
    p.click("#retry-load")
    p.click("#initiatePixButton")
    p.wait_for_selector("#success-display")
    assert "administrador" in p.inner_text("#reactivation-action-area")
    assert "Plex" not in p.inner_text("#success-display")
    assert not p.is_visible("#pix-display")


@pytest.mark.parametrize("login,local", [(True, True), (True, False), (False, False)])
def test_layout_publico_em_celular_e_computador(portal, login, local):
    abrir, p, _, _ = portal
    abrir(login=login, local=local, nome="Júlia" * 15)
    if not login:
        p.wait_for_selector("#paymentContainer")
    for largura in [320, 390, 1180]:
        p.set_viewport_size(dict(width=largura, height=820))
        p.click("#public-theme")
        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_atualizar_valor_nao_repete_cobranca(portal):
    abrir, p, chamadas, planos = portal
    abrir()
    p.wait_for_selector("#paymentContainer")
    p.route("**/create-charge", lambda r: r.fulfill(status=409, json=dict(
        success=False, price_changed=True, message="O total mudou.")), times=1)
    p.click("#initiatePixButton")
    p.wait_for_selector("#refresh-prices")
    assert p.is_disabled("#initiatePixButton")
    planos["payable_prices"]["2"] = 40
    p.click("#refresh-prices")
    p.wait_for_selector("#initiatePixButton:enabled")
    assert "40,00" in p.inner_text("#payment-total")
    assert not any(path.endswith("create-charge") for path, _ in chamadas)


def test_pagamento_recebido_retira_codigo_e_permite_reativacao(portal):
    abrir, p, _, _ = portal
    abrir(inativo=True)
    p.click("#initiatePixButton")
    p.route("**/status/exemplo", lambda r: r.fulfill(json=dict(success=True, status="PROCESSANDO")))
    p.click("#check-payment")
    p.wait_for_selector("#pix-tools", state="hidden")
    assert "recebido" in p.inner_text("#polling-status")
    p.route("**/status/exemplo", lambda r: r.fulfill(json=dict(success=True, status="CONCLUIDA", user_status="inactive")))
    p.click("#check-payment")
    p.route("**/check-pin-for-token/cliente/123", lambda r: r.fulfill(json=dict(success=True, token="plex")))
    p.route("**/finalize-reactivation", lambda r: r.fulfill(json=dict(success=True)))
    with p.expect_popup() as popup:
        p.click("#reactivate-plex-login-btn")
    with p.expect_request("**/finalize-reactivation") as pedido:
        popup.value.evaluate("opener.postMessage({type:'plexAuthPin', client_id:'cliente', pin_id:123}, location.origin)")
    assert pedido.value.post_data_json == dict(plex_token="plex", payment_token="abc")
    p.wait_for_selector("#login-button")
    assert not p.is_visible("#reactivation-action-area")


@pytest.mark.integration
def test_falha_na_renovacao_nao_volta_para_processando(client, config_file, monkeypatch):
    from app import extensions

    config_file(IS_CONFIGURED=True)
    monkeypatch.setattr(extensions.data_manager, "get_pix_payment", lambda txid: dict(status="FALHOU", provider="EFI"))
    monkeypatch.setattr(extensions.efi_manager, "detail_pix_charge",
                        lambda txid: dict(success=True, data=dict(status="CONCLUIDA")))
    assert client.get("/api/payments/status/tx1").get_json()["status"] == "FALHOU"
