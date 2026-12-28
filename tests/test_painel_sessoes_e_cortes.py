"""Sessões e histórico de cortes no painel administrativo."""
from datetime import datetime, timezone
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from flask import render_template

from tests.test_estatisticas_no_navegador import DIST, _ficheiros_servidos
from tests.test_saude_das_integracoes import _autenticar
from tests.test_usuarios_no_navegador import navegador  # noqa: F401


@pytest.mark.integration
def test_historico_com_filtros_paginacao_e_remocao(client, config_file, db_session):
    from app.extensions import data_manager

    config_file(IS_CONFIGURED=True, ADMIN_USER="dono", ADMIN_USER_ID="1")
    _autenticar(client)
    url = "/api/system/termination-logs"
    instante = datetime(2026, 1, 2, 15, 30, tzinfo=timezone.utc)

    def registrar(nome, titulo, motivo="limit_exceeded"):
        registro = data_manager.log_stream_termination("42", nome, titulo, "Android", motivo, timestamp=instante)
        assert registro["id"]
        return registro["id"]

    primeiro = registrar("Ana", "100% Brasil")
    segundo = registrar("Ana", "Outro")
    ultimo = registrar("Bia", "Filme", "plugin_limit_blocked")
    pagina = client.get(url, query_string={"por_pagina": 2}).get_json()
    assert pagina["total"] == 3 and pagina["paginas"] == 2
    assert [r["id"] for r in pagina["logs"]] == [ultimo, segundo]
    assert pagina["logs"][0]["timestamp"] == "2026-01-02T15:30:00"
    for q, motivo, ids in [("ana", "", [segundo, primeiro]), ("%", "", [primeiro]),
                           ("android", "plugin_limit_blocked", [ultimo]), ("ana", "blocked_manual", [])]:
        resposta = client.get(url, query_string={"q": q, "motivo": motivo}).get_json()
        assert [r["id"] for r in resposta["logs"]] == ids
    assert client.get(url + "?pagina=abc").status_code == 400
    assert client.delete(f"{url}/{ultimo}").get_json()["success"]
    pagina = client.get(url + "?pagina=2&por_pagina=2").get_json()
    assert pagina["pagina"] == 1 and pagina["total"] == 2
    assert client.post(url + "/clear-all").get_json()["success"]
    assert client.get(url).get_json()["logs"] == []
    assert data_manager.get_last_termination_timestamp("plugin_limit_blocked") is not None


def test_sessoes_indisponiveis_e_recuperacao(monkeypatch):
    from app import extensions, sockets

    servidor = Mock()
    monkeypatch.setattr(extensions, "media_server", servidor)
    servidor.is_connected.return_value = False
    servidor.reload_connections.return_value = False, "offline"
    assert sockets._safe_get_active_sessions() == (None, None)
    servidor.is_connected.return_value = True
    servidor.get_active_sessions.return_value = {"success": False, "sessions": []}
    assert sockets._safe_get_active_sessions() == (None, None)
    servidor.get_active_sessions.return_value = {"success": True, "sessions": []}
    assert sockets._safe_get_active_sessions() == (0, [])


def test_socket_do_painel_restrito_a_administradores(app):
    from app import sockets
    from app.models import User

    usuario = User(id="9", username="Ana", role="user")
    with app.test_request_context("/"), patch("flask_login.utils._get_user", lambda: usuario):
        assert sockets.handle_dashboard_connect() is False


@pytest.mark.parametrize("base,origem,proxy", [
    ("https://Painel.test:443/conta/", "https://painel.test", {}),
    ("https://painel.test:8443", "https://painel.test:8443", {}),
    ("https://painel.test", "http://interno:5000", {}),
    ("", "https://painel.test", {"X-Forwarded-Host": "painel.test:443", "X-Forwarded-Proto": "https"}),
    ("", "https://painel.test", {"X-Forwarded-Host": "painel.test", "X-Forwarded-Proto": "wss"}),
])
def test_socket_aceita_origem_publica_e_acesso_direto(app, client, monkeypatch, base, origem, proxy):
    monkeypatch.setitem(app.config, "APP_BASE_URL", base)
    resposta = client.options("/socket.io/?EIO=4&transport=polling", base_url="http://interno:5000",
                              headers={"Origin": origem, **proxy})
    assert resposta.status_code == 200
    assert resposta.headers["Access-Control-Allow-Origin"] == origem


@pytest.mark.parametrize("origem", ["https://painel.test.evil.test", "http://painel.test",
                                    "https://painel.test:8443", "null"])
def test_socket_recusa_outras_origens(app, client, monkeypatch, origem):
    monkeypatch.setitem(app.config, "APP_BASE_URL", "https://painel.test/")
    resposta = client.get("/socket.io/?EIO=4&transport=websocket", base_url="http://interno:5000",
                          headers={"Origin": origem, "Upgrade": "websocket"})
    assert resposta.status_code == 400
    assert b"Not an accepted origin" in resposta.data
    assert "Access-Control-Allow-Origin" not in resposta.headers


@pytest.fixture()
def painel(app, navegador):
    from app.models import User

    admin = User(id="1", username="admin", role="admin")
    with app.test_request_context("/"), patch("flask_login.utils._get_user", lambda: admin):
        html = render_template("index.html")
    arquivos = _ficheiros_servidos(None)
    sessoes = [
        dict(session_key=1, user="Júlia", title="Horizonte", subtitle="Temporada 1 · Episódio 5",
             state="paused", platform="Android", player="TV da sala", duration=600000, view_offset=300000,
             stream_details=dict(is_transcoding=True, video_codec="HEVC", video_resolution="1080p")),
        dict(session_key="abc", user="Mário", title="Uma noite de verão", state="playing", platform="iOS",
             player="iPhone", duration=0, view_offset=12000, stream_details=dict(is_transcoding=False)),
    ]
    registros = [
        dict(id=i, username=nome, platform="Android", media_title="Horizonte", reason=motivo,
             timestamp=datetime.now(timezone.utc).isoformat())
        for i, nome, motivo in [(3, "Ana", "blocked_manual"), (2, "Bia", "limit_exceeded"),
                                (1, "Júlia", "plugin_limit_blocked")]
    ]

    def responder(route):
        url = urlsplit(route.request.url)
        path = url.path
        if path == "/":
            route.fulfill(content_type="text/html", body=html)
        elif path.endswith("/socket.io.min.js"):
            route.fulfill(content_type="text/javascript", body="""
                window.events = {};
                window.io = () => ({ on: (key, fn) => window.events[key] = fn });
            """)
        elif path.endswith("/active-streams"):
            route.fulfill(json=dict(success=True, sessions=sessoes))
        elif path.endswith("/termination-logs"):
            params = parse_qs(url.query)
            motivo = params.get("motivo", [""])[0]
            busca = params.get("q", [""])[0]
            logs = [r for r in registros if (not motivo or r["reason"] == motivo) and busca in r["username"]]
            pagina = int(params.get("pagina", [1])[0])
            route.fulfill(json=dict(success=True, total=len(logs), paginas=max(1, (len(logs)+1)//2),
                                    pagina=pagina, por_pagina=2, logs=logs[2*pagina-2:2*pagina]))
        elif path.startswith("/api/"):
            route.fulfill(json=dict(success=True, summary={"active_streams": 2}, health={}))
        elif arquivos.get(path):
            route.fulfill(path=arquivos[path])
        else:
            route.abort()

    aba = navegador.new_page(viewport={"width": 360, "height": 820}, service_workers="block")
    aba.set_default_timeout(5000)
    erros = []
    aba.on("pageerror", lambda e: erros.append(str(e)))
    aba.route("**/*", responder)
    try:
        aba.goto("http://127.0.0.1/", wait_until="domcontentloaded")
        aba.wait_for_selector(".stream-card")
        aba.wait_for_selector("[data-log-id]")
        yield aba, sessoes, registros
        assert not erros
    finally:
        aba.close()


def test_notificacoes_e_dashboard_iniciam_com_polling(painel):
    p, _, _ = painel
    p.route("**/socket.io.min.js*", lambda r: r.fulfill(path=DIST / "socket.io.min.js"))
    with p.expect_request("**/socket.io/?*") as pedido:
        p.reload(wait_until="domcontentloaded")
    assert parse_qs(urlsplit(pedido.value.url).query)["transport"] == ["polling"]


def test_sessoes_filtros_troca_de_midia_e_reconexao(painel):
    p, sessoes, _ = painel
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert p.inner_text("#percent-1") == "50%"
    assert not p.is_visible("#progress-abc")
    p.fill("#streamSearch", "julia")
    assert p.inner_text("#streamCount") == "1/2"
    p.select_option("#streamFilter", "playing")
    assert p.is_visible("#streamEmpty")
    p.select_option("#streamFilter", "transcode")
    p.click(".stream-card:visible summary")
    p.wait_for_selector(".stream-card:visible dl")
    sessoes[0].update(playback_key="novo", view_offset=0, player="Sala <b>2</b>")
    p.evaluate("sessions => events.active_streams_update({sessions})", sessoes)
    assert p.inner_text("#percent-1") == "0%"
    assert "Sala <b>2</b>" in p.inner_text(".stream-card:visible dl")
    p.evaluate("events.active_streams_update({success:false,sessions:[]})")
    assert p.is_visible("#streamError") and p.is_visible(".stream-card")
    assert p.inner_text("#streamCount") == "—"
    p.click("#streamRefresh")
    p.wait_for_selector("#streamError", state="hidden")
    p.evaluate("events.active_streams_update({sessions:[]})")
    assert p.locator(".stream-card").count() == 0
    assert p.is_visible("#streamEmpty") and not p.is_visible("#streamFilters")


def test_historico_atualiza_sem_perder_filtros_ou_nomes(painel):
    p, _, registros = painel
    p.click("#auditNext")
    p.wait_for_selector('[data-log-id="1"]')
    p.select_option("#auditReason", "blocked_manual")
    p.wait_for_selector('[data-log-id="3"]')
    assert not p.is_visible("#clear-all-logs-btn")
    registros.insert(0, dict(registros[0], id=4, username="Leo"))
    p.evaluate("events.new_termination_log({id:4})")
    p.wait_for_selector('[data-log-id="4"]')
    assert p.locator("#auditLogContainer strong").all_text_contents() == ["Leo", "Ana"]
    p.fill("#auditSearch", "Júlia")
    p.wait_for_selector("#auditLogContainer > p")
    p.click("#auditReset")
    p.wait_for_selector('[data-log-id="4"]')
    assert p.is_enabled("#clear-all-logs-btn")
    p.route("**/termination-logs?*", lambda route: route.fulfill(json={"success": False}))
    p.click("#auditRefresh")
    p.wait_for_selector("#auditError")
    assert p.is_visible('[data-log-id="4"]')


def test_ocultar_um_registro_e_limpar_o_historico(painel):
    p, _, registros = painel

    def remover(route):
        if route.request.method == "DELETE" and route.request.url.endswith("/3"):
            registros.pop(0)
        elif route.request.method == "POST" and route.request.url.endswith("/clear-all"):
            registros.clear()
        else:
            route.abort()
            return
        route.fulfill(json={"success": True, "message": "OK"})

    p.route("**/termination-logs/*", remover)
    p.click('[data-log-id="3"] .delete-log-btn')
    p.click("#modalCancel")
    assert len(registros) == 3
    p.click('[data-log-id="3"] .delete-log-btn')
    p.click("#modalConfirm")
    p.wait_for_selector('[data-log-id="3"]', state="detached")
    assert len(registros) == 2
    p.click("#clear-all-logs-btn")
    assert "banco" in p.inner_text("#confirmationModal")
    p.click("#modalConfirm")
    p.wait_for_selector("#auditLogContainer > p")
    assert not registros
    assert p.is_disabled("#clear-all-logs-btn")



def test_atualizacao_anterior_nao_substitui_o_evento_mais_recente(painel):
    p, _, _ = painel
    p.evaluate("""async () => {
        const { refreshSessions } = await import('/static/js/dashboard_modules/streams.js');
        window.pedido = refreshSessions(new Promise(resolve => { window.resolver = resolve; }));
    }""")
    p.evaluate("events.active_streams_update({sessions:[]})")
    p.evaluate("""async () => {
        resolver({success: true, sessions: [{session_key: 'antiga', title: 'Antiga'}]});
        await pedido;
    }""")
    assert p.inner_text("#streamCount") == "0"
    assert p.inner_text("#active-streams-card [data-card-value]") == "0"
    assert p.locator(".stream-card").count() == 0


def test_detalhes_tecnicos_teclado_e_movimento_reduzido(painel):
    p, _, _ = painel
    card = p.locator('.stream-card').first
    resumo = card.locator('summary')
    detalhes = card.locator('details')
    dados = card.locator('dl')
    resumo.press('Enter')
    dados.wait_for(state='visible')
    resumo.press('Space')
    dados.wait_for(state='hidden')
    assert not detalhes.evaluate('el => el.open')
    assert resumo.evaluate('el => el === document.activeElement')

    p.emulate_media(reduced_motion='reduce')
    resumo.press('Enter')
    assert dados.is_visible()
    assert detalhes.evaluate('el => el.getAnimations({subtree: true}).length === 0')
    resumo.press('Space')
    assert not dados.is_visible()
