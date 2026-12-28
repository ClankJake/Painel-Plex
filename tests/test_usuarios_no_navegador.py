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
    users = [dict(id=str(i), username=f"Pessoa {i}", status="active", renewal_version="cartao") for i in range(2, 16)]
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
        elif path.startswith("/api/notifications"):
            route.fulfill(json=dict(success=True, notifications=[], unread_count=0))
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

    def conferir_console(mensagem):
        # Erros de rede são provocados pelas rotas simuladas de 409 e 503.
        if mensagem.type == "error" and not mensagem.text.startswith("Failed to load resource:"):
            erros.append(mensagem.text)

    def conectar(socket):
        def responder_conexao(mensagem):
            if mensagem in ('40', '40/dashboard,'):
                socket.send(mensagem + '{"sid":"teste"}')

        socket.on_message(responder_conexao)
        socket.send('0{"sid":"painel","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')

    aba.route_web_socket('**/socket.io/**', conectar)
    aba.on("console", conferir_console)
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
        "success": True, "libraries": ["Filmes"], "allow_sync": False, "version": "v1",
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
                                     skipped=0, failed=1, retry_ref='origem', retry_ids=['5'], failures=[dict(id='5', reason='failed')]))
    p.click('#retryFailures')
    p.click('#usersConfirmationModal #modalConfirm')
    assert enviados == [dict(screens=-1, scope='abc'), dict(screens=-1, scope='abc', retry_ids=['5'], retry_ref='origem')]
    pendentes.pop().fulfill(json=dict(success=True, updated=1, failures=[]))
    p.locator('#bulkResultModal').get_by_text('Relatório original').wait_for()
    assert not p.locator('#retryFailures').count()


def test_filtros_combinados_e_preferencias_sem_busca(pagina):
    p = pagina
    assert not p.locator('#telegramFilter').is_visible()
    usuarios = [dict(id=str(i), username=f'usuário{i}', email='joao@example.test',
                     expiration_date=(datetime.now(timezone.utc) + timedelta(days=i)).isoformat(),
                     screen_limit=i % 2, status='active', telegram_estado='vinculado' if i < 3 else 'disponivel')
                for i in range(1, 20)]
    p.route('**/api/users/status**', lambda r: r.fulfill(json=dict(users=usuarios, telegram_enabled=True)))
    p.click('#refreshButton')
    p.select_option('#telegramFilter', 'linked')
    p.select_option('#screenFilter', '0')
    p.fill('#searchInput', 'JOAO@EXAMPLE.TEST')
    p.select_option('#expiryFilter', '3')
    assert p.locator('#userGrid article').get_attribute('aria-label') == 'usuário2'
    p.select_option('#telegramFilter', 'unlinked')
    assert p.locator('#count-all').inner_text() == '0'
    p.select_option('#expiryFilter', '15')
    assert p.locator('#count-all').inner_text() == '6'
    p.select_option('#expiryFilter', '30')
    assert p.locator('#count-all').inner_text() == '8'
    p.select_option('#usersPerPage', '24')
    salvo = p.evaluate("JSON.parse(localStorage.getItem('userListViewState'))")
    assert salvo['pageSize'] == '24' and salvo['screens'] == '0'
    assert 'searchTerm' not in salvo and '@' not in str(salvo)
    p.click('#resetUsers')
    assert p.locator('#count-all').inner_text() == '19'


def test_atualizacao_preserva_pagina_foco_expansao_e_edicao(pagina):
    p = pagina
    p.click('#userNext')
    card = p.locator('#userGrid article').first
    botao = card.locator('[aria-expanded]')
    botao.click()
    p.evaluate('''async () => {
        const ui = await import('/static/js/users_modules/ui.js');
        const card = document.querySelector('#userGrid article');
        await ui.loadStatus(true);
        window.mesmoCartao = card === document.querySelector('#userGrid article');
    }''')
    assert p.evaluate('window.mesmoCartao && document.activeElement.getAttribute("aria-expanded") === "true"')
    assert p.locator('#userGrid article').count() == 2
    p.route('**/api/users/profile/*', lambda r: r.fulfill(json=dict(success=True, profile={})))
    card.locator('[data-action="manage-profile"]').click()
    p.fill('#profileName', 'Ainda editando')
    p.evaluate("async () => (await import('/static/js/users_modules/ui.js')).loadStatus(true)")
    assert p.locator('#profileName').input_value() == 'Ainda editando'
    assert p.evaluate("document.activeElement.id === 'profileName'")
    p.keyboard.press('Escape')
    p.wait_for_function("document.activeElement.dataset.action === 'manage-profile'")
    assert botao.get_attribute('aria-expanded') == 'true'


def test_relogio_local_vira_o_dia_sem_consultar_usuarios(pagina):
    p = pagina
    # Fixar o relógio antes de registrar os intervalos da página.
    p.clock.install(time=datetime(2026, 1, 1, 23, 59, 15, tzinfo=timezone.utc))
    pedidos = []

    def responder(r):
        pedidos.append(r.request.url)
        r.fulfill(json=dict(users=[
            dict(id='a', username='Ana', status='active', expiration_date='2026-01-02T14:00:00Z'),
            dict(id='b', username='Bia', status='active', is_on_trial=True, trial_end_date='2026-01-02T00:00:00Z')
        ]))

    p.route('**/api/users/status**', responder)
    p.reload(wait_until='domcontentloaded')
    p.wait_for_selector('#userGrid article')
    assert 'amanhã' in p.locator('#userGrid').inner_text()
    assert p.locator('#count-trial').inner_text() == '1'
    p.clock.fast_forward(60000)
    assert 'hoje' in p.locator('#userGrid').inner_text()
    assert p.locator('#count-trial').inner_text() == '0'
    p.evaluate("window.dispatchEvent(new Event('pagehide'))")
    p.clock.fast_forward(86400000)
    assert 'hoje' in p.locator('#userGrid').inner_text()
    p.evaluate("window.dispatchEvent(new Event('pageshow'))")
    assert 'Vencido' in p.locator('#userGrid').inner_text()
    assert len(pedidos) == 1


def test_reconexao_e_atualizacoes_consolidadas(pagina):
    p = pagina
    p.route('**/socket.io.min.js*', lambda r: r.fulfill(content_type='text/javascript', body="""
        window.eventos = {};
        window.io = () => ({ on(chave, callback) { window.eventos[chave] = callback; }, emit() {} });
    """))
    p.reload(wait_until='domcontentloaded')
    p.wait_for_selector('#userGrid article')
    p.evaluate('window.eventos.connect()')
    pendentes, convites = [], []
    p.route('**/api/users/status**', lambda r: pendentes.append(r))
    p.route('**/api/invites/*list*', lambda r: (convites.append(1), r.fulfill(json=dict(invites=[], ativos=0))))
    with p.expect_request('**/api/users/status**'):
        p.evaluate("window.eventos.user_list_updated({}); document.dispatchEvent(new Event('data-refresh-requested'))")
    p.evaluate("window.eventos.user_list_updated({})")
    p.wait_for_timeout(250)
    assert len(pendentes) == 1 and not convites
    with p.expect_request('**/api/users/status**'):
        pendentes.pop().fulfill(json=dict(users=[]))
    assert p.locator('#userGrid article').count() == 12
    pendentes.pop().fulfill(json=dict(users=[dict(id=9, username='Nova', status='active')]))
    p.wait_for_selector('article[aria-label="Nova"]')
    p.route('**/api/users/status**', lambda r: r.fulfill(json=dict(users=[])))
    with p.expect_response('**/api/users/status**'):
        p.evaluate('window.eventos.connect()')
    assert len(convites) == 1
    p.wait_for_selector('#userGrid[aria-busy="false"]')
    assert not p.locator('#userGrid article').count()


def test_larguras_temas_e_modal_baixo(pagina):
    p = pagina
    p.emulate_media(reduced_motion='reduce')
    p.route('**/api/users/status**', lambda r: r.fulfill(json={
        'users': [dict(id=str(i), username='Pessoa' + str(i), status='active',
                       email=('m' * 96 + '@exemplo.test') if i == 2 else 'pessoa@exemplo.test',
                       name='A' * 85 if i == 2 else None, telegram_estado='vinculado') for i in range(2, 6)],
        'telegram_enabled': True, 'libraries': [dict(title='Séries' * 18)] * 6,
    }))
    p.click('#refreshButton')
    p.wait_for_selector('#telegramFilter')
    for escuro in [False, True]:
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", escuro)
        for largura in (320, 360, 390, 412, 768, 1024, 1366, 1920):
            p.set_viewport_size(dict(width=largura, height=800))
            assert p.evaluate("""() => {
                const [a,b] = document.querySelectorAll('#userGrid article');
                const topo = el => el.querySelector('.user-actions').getBoundingClientRect().top;
                const controles = [...document.querySelectorAll('#userGrid article, #userTabs, .user-filters')];
                return document.documentElement.scrollWidth <= innerWidth &&
                    controles.every(el => el.scrollWidth <= el.clientWidth + 1) &&
                    (a.offsetTop !== b.offsetTop || Math.abs(topo(a) - topo(b)) < 1);
            }"""), (largura, escuro)
    p.set_viewport_size(dict(width=320, height=380))
    p.click('#bulkActionsButton')
    p.click('#bulkUpdateLibs')
    modal = p.get_by_role('dialog')
    assert modal.get_attribute('aria-modal') == 'true'
    assert modal.evaluate('el => el.scrollWidth <= innerWidth')
    salvar = modal.locator('#saveLibraryBtn')
    caixa = salvar.bounding_box()
    assert caixa['y'] >= 0 and caixa['y'] + caixa['height'] <= 380
    p.keyboard.press('Shift+Tab')
    assert p.evaluate("document.activeElement.id === 'libMgmtCancel'")
    p.keyboard.press('Escape')
    p.wait_for_function("document.activeElement.id === 'bulkActionsButton'")


def test_erro_no_modal_preserva_selecao_e_nao_exibe_resposta(pagina):
    p = pagina
    p.route('**/api/users/update-all-libraries', lambda r: r.fulfill(status=503, json=dict(message='segredo')))
    p.click('#bulkActionsButton')
    p.click('#bulkUpdateLibs')
    p.click('#modalSelectAllLibs')
    p.click('#saveLibraryBtn')
    p.wait_for_selector('#toast.show')
    assert 'segredo' not in p.locator('body').inner_text()
    assert p.locator('#saveLibraryBtn').is_enabled()
    assert p.locator('.library-checkbox:checked').count() == 2


def test_limites_confirmados_herdados_e_pendentes(pagina, tmp_path):
    p = pagina
    usuarios = [
        dict(id='2', username='Ana', status='active', screen_limit=0, limit_state='inherited',
             effective_limit=2, server_default=2),
        dict(id='3', username='Bia', status='active', screen_limit=0, limit_state='unknown'),
        dict(id='4', username='Caio', status='active', screen_limit=4, limit_state='pending'),
        dict(id='5', username='Davi', status='active', screen_limit=1, limit_state='panel')
    ]
    p.route('**/api/users/status**', lambda r: r.fulfill(json=dict(users=usuarios)))
    p.click('#refreshButton')
    p.wait_for_selector('article[data-id="2"][aria-label="Ana"]')
    assert 'Padrão do servidor: 2 telas' in p.locator('article[data-id="2"]').inner_text()
    assert 'Limite efetivo não confirmado' in p.locator('article[data-id="3"]').inner_text()
    assert 'Sincronização pendente' in p.locator('article[data-id="4"]').inner_text()
    assert 'Limite aplicado pelo painel' in p.locator('article[data-id="5"]').inner_text()
    assert 'ilimitadas' not in p.locator('#userGrid').inner_text()
    p.click('article[data-id="2"] [aria-expanded]')
    p.route('**/api/users/profile/2?limit_policy=true', lambda r: r.fulfill(json=dict(
        profile=dict(screen_limit=0), limit_version='v1', removal_version='r1',
        stream_policy=dict(plugin=True, default=3))))
    p.click('article[data-id="2"] [data-action=manage-limit]')
    p.click('#screenLimitModal [data-screens="0"]')
    assert 'padrão do servidor de 3 telas' in p.locator('#usersConfirmationModal').inner_text()
    _validar_aviso(p, '#usersConfirmationModal', tmp_path, 'politica')
    p.keyboard.press('Escape')
    p.keyboard.press('Escape')
    p.wait_for_function("document.activeElement.dataset.action === 'manage-limit'")


def test_relatorio_grande_e_repeticao_seletiva(pagina):
    p = pagina
    p.emulate_media(reduced_motion='reduce')
    motivos = ['profile_changed', 'local_pending', 'remote_unknown', 'timeout']
    problemas = [dict(id=str(i), reason=motivos[i % 4]) for i in range(80)]
    falhas = problemas[3::4]
    ids = [f['id'] for f in falhas]
    tentativas = []

    def enviar(r):
        corpo = r.request.post_data_json
        if corpo.get('preview'):
            tentativas.append(corpo)
            r.fulfill(json=dict(scope='pre-1', eligible=80, stream_policy=dict(plugin=True, default=2)))
        else:
            r.fulfill(json=dict(total=80, eligible=80, updated=0, processed=80, conflicts=20,
                                pending=40, failed=20, issues=problemas, failures=falhas, retry_ids=ids, retry_ref="origem",
                                usernames={'0': '<img src=x>' + 'A' * 100}, duration_ms=1740))

    p.route('**/api/users/update-all-limits', enviar)
    p.click('#bulkActionsButton')
    p.click('#bulkUpdateLimits')
    p.click('#bulkScreenLimitModal [data-screens="-1"]')
    # A resposta da prévia é assíncrona. O contêiner oculto já existe antes dela.
    p.wait_for_selector('#usersConfirmationModal:visible')
    assert 'padrão do servidor de 2 telas' in p.locator('#usersConfirmationModal').inner_text()
    p.click('#usersConfirmationModal #modalConfirm')
    modal = p.locator('#bulkResultModal')
    modal.wait_for()
    assert modal.locator('details').count() == 4
    assert modal.locator('li').count() == 80
    assert not modal.locator('img').count()
    modal.locator('summary').first.press('Enter')
    assert 'preservados' in modal.inner_text()
    for escuro in (True, False):
        p.evaluate('dark => document.documentElement.classList.toggle("dark", dark)', escuro)
        for largura in (320, 360, 390, 412, 768, 1024, 1366, 1920):
            p.set_viewport_size(dict(width=largura, height=380))
            assert modal.evaluate('''m => {
                const corpo = m.querySelector('.modal-body');
                const botao = m.querySelector('#retryFailures').getBoundingClientRect();
                return corpo.scrollWidth <= corpo.clientWidth + 1 && corpo.scrollHeight > corpo.clientHeight &&
                    m.scrollWidth <= innerWidth && botao.top > 0 && botao.bottom <= innerHeight;
            }'''), (largura, escuro)
    p.click('#retryFailures')
    p.wait_for_selector('#usersConfirmationModal:visible')
    assert tentativas[-1]['retry_ids'] == ids


def test_confirmacao_vencida_exige_nova_previa(pagina):
    p = pagina
    def enviar(r):
        if r.request.post_data_json.get('preview'):
            r.fulfill(json=dict(scope='expira', eligible=2))
        else:
            r.fulfill(status=409, json=dict(reason='new_preview', message='segredo'))
    p.route('**/api/users/update-all-limits', enviar)
    p.click('#bulkActionsButton')
    p.click('#bulkUpdateLimits')
    p.click('#bulkScreenLimitModal [data-screens="2"]')
    p.click('#usersConfirmationModal #modalConfirm')
    p.wait_for_selector('#usersConfirmationModal', state='hidden')
    assert 'confirme novamente' in p.locator('#toast').text_content()
    assert 'segredo' not in p.locator('body').inner_text()
    assert p.locator('#bulkScreenLimitModal [data-screens="2"]').is_enabled()


def _validar_aviso(p, seletor, pasta, nome):
    modal = p.locator(seletor)
    for escuro in (True, False):
        p.evaluate('dark => document.documentElement.classList.toggle("dark", dark)', escuro)
        for largura in (320, 360, 390, 768, 1366, 1920):
            p.set_viewport_size(dict(width=largura, height=380 if largura == 320 else 800))
            assert modal.evaluate('''m => {
                const corpo = m.querySelector('.modal-body');
                const rodape = corpo.nextElementSibling.getBoundingClientRect();
                const titulo = m.querySelector('h3');
                if (titulo.clientHeight < parseFloat(getComputedStyle(titulo).lineHeight) - 1) return false;
                return corpo.scrollWidth <= corpo.clientWidth + 1 && m.scrollWidth <= innerWidth &&
                    rodape.top > 0 && rodape.bottom <= innerHeight + 1;
            }'''), (largura, escuro)
            if largura in (390, 1366):
                tema = 'escuro' if escuro else 'claro'
                modal.locator('.modal-body').evaluate('b => b.scrollTop = 0')
                p.screenshot(path=pasta / f'{nome}-{largura}-{tema}.png', animations='disabled')


@pytest.mark.parametrize('telas', [True, False])
def test_edicao_desatualizada_recarrega_sem_reenviar(pagina, telas, tmp_path):
    p = pagina
    p.emulate_media(reduced_motion='reduce')
    envios = []
    rota = 'profile' if telas else 'libraries'
    acao = 'limit' if telas else 'libraries'
    seletor = '#screenLimitModal' if telas else '#libraryManagementModal'
    modal = p.locator(seletor)

    def ler(r):
        versao = 'atual' if envios else 'antiga'
        r.fulfill(json=dict(success=True, profile=dict(screen_limit=4 if envios else 2),
                            limit_version=versao, libraries=['Filmes'], version=versao, allow_sync=bool(envios)))

    def enviar(r):
        envios.append(r.request.post_data_json)
        if len(envios) == 1:
            r.fulfill(status=409, json=dict(reason='profile_changed', message='segredo'))
        else:
            r.fulfill(json=dict(success=True, message='Salvo'))

    p.route(f'**/api/users/{rota}/2*', ler)
    p.route(f'**/api/users/update-{acao}', enviar)
    p.click('article[data-id="2"] [aria-expanded]')
    p.click(f'article[data-id="2"] [data-action=manage-{acao}]')
    if not telas:
        p.click('#modalSelectAllLibs')
    botao = modal.locator('[data-screens="1"]' if telas else '#saveLibraryBtn')
    botao.click()
    p.wait_for_function("document.activeElement.textContent === 'Recarregar dados'")
    assert 'segredo' not in modal.inner_text() and botao.is_disabled()
    assert envios[0]['version'] == 'antiga'
    if not telas:
        assert modal.locator('.library-checkbox:checked').count() == 2
    _validar_aviso(p, seletor, tmp_path, acao)
    p.keyboard.press('Enter')
    p.wait_for_selector(seletor + (' [data-screens="1"]:enabled' if telas else ' #saveLibraryBtn:enabled'))
    assert len(envios) == 1
    if telas:
        assert '4 telas' in modal.inner_text()
    else:
        assert modal.locator('#modalAllowSync').is_checked()
        assert modal.locator('.library-checkbox:checked').count() == 1
    botao.click()
    modal.wait_for(state='hidden')
    assert [e['version'] for e in envios] == ['antiga', 'atual']
    p.wait_for_function('acao => document.activeElement.dataset.action === acao', arg='manage-' + acao)


@pytest.mark.parametrize('elegiveis', [0, 1])
def test_repeticao_preserva_relatorio_e_conflitos(pagina, elegiveis, tmp_path):
    p = pagina
    falhas = [dict(id=uid, reason='timeout') for uid in ['2', '4']]
    envios = []

    def responder(r):
        corpo = r.request.post_data_json
        envios.append(corpo)
        if not corpo.get('retry_ref'):
            if corpo.get('preview'):
                r.fulfill(json=dict(scope='inicio', eligible=2))
            else:
                r.fulfill(json=dict(total=2, eligible=2, failed=2, failures=falhas,
                                    retry_ids=['2', '4'], retry_ref='origem'))
        elif corpo.get('preview'):
            r.fulfill(json=dict(eligible=elegiveis, conflicts=2-elegiveis, scope='outra' if elegiveis else None,
                                issues=[dict(id=f['id'], reason='profile_changed') for f in falhas[elegiveis:]]))
        else:
            r.fulfill(json=dict(total=2, eligible=1, processed=1, partial=True, updated=1, conflicts=1, failures=[],
                                issues=[dict(id='2', reason='profile_changed')]))

    p.route('**/api/users/update-all-limits', responder)
    p.click('#bulkActionsButton')
    p.click('#bulkUpdateLimits')
    p.click('#bulkScreenLimitModal [data-screens="2"]')
    p.click('#usersConfirmationModal #modalConfirm')
    p.click('#retryFailures')
    modal = p.locator('#bulkResultModal')
    if elegiveis:
        p.wait_for_selector('#usersConfirmationModal:visible')
        assert 'Ainda elegíveis: 1' in p.locator('#usersConfirmationModal').inner_text()
        p.click('#usersConfirmationModal #modalConfirm')
        modal.get_by_text('Relatório original').click()
        assert 'preservados' in modal.inner_text()
        assert envios[-1]['retry_ref'] == 'origem'
    else:
        p.wait_for_function("document.activeElement.id === 'retryNotice'")
        assert 'Excluídos: 2' in modal.inner_text() and len(envios) == 3
        assert modal.locator('#retryNotice li').count() == 2
    assert not p.locator('#usersConfirmationModal').is_visible()
    assert not p.locator('#retryFailures').count()
    assert 'Tempo esgotado' in modal.inner_text()
    _validar_aviso(p, '#bulkResultModal', tmp_path, f'repeticao-{elegiveis}')


def test_renovacao_conflito_recarga_e_confirmacao(pagina, tmp_path):
    p = pagina
    leituras, envios = [], []

    def ler(r):
        leituras.append(r)
        data = '2027-01-15' if len(leituras) == 1 else '2027-04-15'
        r.fulfill(json=dict(success=True, renewal_version=data, expiration_version='edicao',
                            profile=dict(name='Ana', expiration_date=data + 'T18:00:00Z')))

    p.route('**/api/users/profile/2', ler)
    p.route('**/api/users/renew/2', lambda r: envios.append(r))
    p.click('article[data-id="2"] [data-action=manage-profile]')
    p.fill('#profileName', 'Rascunho')
    p.click('#renew-same-day')
    with p.expect_request('**/api/users/renew/2'):
        p.eval_on_selector('#modalConfirm', 'b => { b.click(); b.click(); }')
    p.evaluate("""() => {
        for (const id of ['renew-same-day','confirm-renew','saveProfileButton','modalConfirm']) {
            const b = document.getElementById(id);
            if (!b.disabled) throw Error(id);
            b.click();
        }
    }""")
    assert envios[0].request.post_data_json == dict(months=1, base='expiry_date', version='2027-01-15')
    envios[0].fulfill(status=409, json=dict(reason='profile_changed'))
    p.wait_for_function("document.activeElement.textContent === 'Recarregar dados'")
    assert p.locator('#userProfileModal [role=alert]').count() == 1
    assert p.is_disabled('#saveProfileButton') and p.is_disabled('#renew-same-day')
    _validar_aviso(p, '#userProfileModal', tmp_path, 'perfil')
    p.keyboard.press('Enter')
    p.wait_for_function("document.querySelector('#profileExpiration')?.value === '2027-04-15'")
    assert p.input_value('#profileName') == 'Rascunho'
    assert len(envios) == 1 and len(leituras) == 2
    p.click('#renew-same-day')
    with p.expect_request('**/api/users/renew/2'):
        p.click('#modalConfirm')
    assert envios[1].request.post_data_json == dict(months=1, base='expiry_date', version='2027-04-15')
    envios[1].fulfill(json=dict(success=True, message='Concluído'))
    p.wait_for_selector('#userProfileModal', state='hidden')
    assert len(envios) == 2


@pytest.mark.parametrize('base', ['custom', 'today', 'rapida'])
def test_renovacao_sem_resposta_nao_repete(pagina, base, tmp_path):
    p = pagina
    envios = []

    def enviar(r):
        envios.append(r.request.post_data_json)
        r.fulfill(status=504, json={})

    p.route('**/api/users/profile/2', lambda r: r.fulfill(json=dict(
        success=True, renewal_version='perfil', profile=dict(expiration_date='2027-04-15T18:00:00Z'))))
    p.route('**/api/users/renew/2', enviar)
    if base == 'rapida':
        p.click('article[data-id="2"] [data-action=renew-month]')
        esperado = dict(months=1, base='expiry_date', version='cartao')
    else:
        p.click('article[data-id="2"] [data-action=manage-profile]')
        esperado = dict(months=1, base=base, version='perfil', confirm_replace=True)
        if base == 'custom':
            p.fill('#profileExpiration', '2027-01-15')
            esperado['base_date'] = '2027-01-15'
        p.click('#confirm-renew')
        assert 'pode reduzir' in p.inner_text('#usersConfirmationModal')
        if base == 'custom':
            _validar_aviso(p, '#usersConfirmationModal', tmp_path, 'substituir')
    p.click('#modalConfirm')
    p.wait_for_function("document.activeElement.textContent === 'Recarregar dados'")
    assert 'Resultado não confirmado' in p.inner_text('[role=alert]:visible')
    assert envios == [esperado]
    p.keyboard.press('Enter')
    p.wait_for_selector('#renew-same-day:enabled')
    assert envios == [esperado]


def test_editar_data_requer_nova_decisao_apos_pagamento(pagina):
    p = pagina
    leituras, envios = [], []

    def perfil(r):
        if r.request.method == 'POST':
            envios.append(r.request.post_data_json)
            return r.fulfill(status=409, json=dict(reason='profile_changed'))
        leituras.append(r)
        data = '2027-01-15' if len(leituras) == 1 else '2027-04-15'
        r.fulfill(json=dict(success=True, expiration_version='edicao', renewal_version='renovar',
                            profile=dict(name='Ana' if len(leituras) == 1 else 'Bia',
                                         expiration_date=data + 'T18:00:00Z')))

    p.route('**/api/users/profile/2', perfil)
    p.click('article[data-id="2"] [data-action=manage-profile]')
    p.fill('#profileName', 'Rascunho')
    p.fill('#profileExpiration', '')
    p.click('#saveProfileButton')
    assert 'Remover o vencimento' in p.inner_text('#usersConfirmationModal')
    assert not envios
    p.click('#modalConfirm')
    p.wait_for_function("document.activeElement.textContent === 'Recarregar dados'")
    assert p.is_disabled('#confirm-renew') and p.is_disabled('#saveProfileButton')
    p.keyboard.press('Enter')
    p.wait_for_function("document.querySelector('#profileExpiration')?.value === '2027-04-15'")
    assert p.input_value('#profileName') == 'Bia'
    assert envios == [dict(name='Rascunho', expiration_datetime_local=None, version='edicao', confirm_replace=True)]
