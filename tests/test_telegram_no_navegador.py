"""Fluxo real da página de convite com respostas locais, sem abrir o Telegram."""
import os
from urllib.parse import urlsplit

import pytest

from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_pagina_de_convite import servidor
from tests.test_usuarios_no_navegador import navegador, pagina
from tests.test_configuracoes_painel import admin, tela
from tests.test_expansao_visual import tab

LARGURAS = [360, 390, 768, 1024, 1440]


def capturar(page, alvo, nome, largura):
    alvo.evaluate("el => el.scrollIntoView({block:'center'})")
    page.wait_for_timeout(330)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert alvo.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
    if pasta := os.environ.get('CAPTURAS_TELEGRAM'):
        page.screenshot(path=f'{pasta}/{nome}-{largura}.png')


@pytest.mark.parametrize('largura', LARGURAS)
def test_card_telegram(navegador, largura, client, db_session, servidor, config_file):
    from app.blueprints.telegram import _qr
    config_file(IS_CONFIGURED=True)
    servidor(cria_contas=True)
    html = client.get('/invite/ABC').get_data(as_text=True)
    arquivos = _ficheiros_servidos(None)
    pagina = navegador.new_page(viewport={'width': largura, 'height': 920}, service_workers='block')
    erros = []
    pagina.on('pageerror', lambda erro: erros.append(str(erro)))
    pagina.on('console', lambda msg: erros.append(msg.text) if msg.type == 'error' else None)
    pagina.set_default_timeout(7000)
    consultas = []
    estado = 'pendente'

    def responder(route):
        caminho = urlsplit(route.request.url).path
        if caminho == '/invite/ABC':
            route.fulfill(content_type='text/html', body=html)
        elif caminho.startswith('/api/invites/details/'):
            route.fulfill(json=dict(success=True, details={}))
        elif caminho == '/api/invites/claim':
            route.fulfill(json=dict(success=True, user_data=dict(username='Ana', contact_channels=['telegram'])))
        elif caminho == '/api/invites/claim/telegram':
            link = 'https://t.me/BotExemplo?start=vincular_' + ('a' if not consultas else 'b') * 32
            route.fulfill(json=dict(success=True, estado='pendente', segundos=900, versao='teste', link=link, qr=_qr(link)))
        elif caminho.endswith('/telegram/status'):
            consultas.append(route.request.post_data_json)
            route.fulfill(json=dict(success=True, estado=estado, versao="teste", segundos=899 if estado == 'pendente' else 0))
        elif arquivos.get(caminho):
            route.fulfill(path=arquivos[caminho])
        else:
            route.fulfill(status=204)

    pagina.route('**/*', responder)
    try:
        pagina.goto('http://127.0.0.1/invite/ABC')
        pagina.evaluate("escuro => document.documentElement.classList.toggle('dark', escuro)", largura in (768, 1440))
        pagina.fill('#register-username', 'Ana')
        pagina.fill('#register-password', 'SenhaDeTeste')
        pagina.click('#register-submit')
        card = pagina.locator('[data-telegram]')
        card.wait_for()
        assert card.locator('[aria-live=polite]').count() == 1
        assert card.evaluate('el => el.scrollWidth <= el.clientWidth')
        card.evaluate("el => el.scrollIntoView({block:'center'})")
        pasta = os.environ.get('CAPTURAS_TELEGRAM')
        if largura < 768:
            if pasta:
                capturar(pagina, card, 'convite', largura)
            with pagina.expect_request('https://t.me/**'):
                card.locator('[data-acao=gerar]').click()
            assert not card.locator('img').is_visible()
        else:
            gerar = card.locator('[data-acao=gerar]')
            gerar.focus()
            pagina.keyboard.press('Enter')
            imagem = card.locator('img')
            imagem.wait_for()
            assert imagem.get_attribute('src').startswith('data:image/png;base64,')
            original = imagem.get_attribute('src')
            assert card.get_attribute('aria-busy') == 'false'
            card.evaluate("el => el.scrollIntoView({block:'center'})")
            if pasta:
                capturar(pagina, card, 'convite', largura)
            estado = 'expirado'
            card.locator('[data-acao=verificar]').click()
            imagem.wait_for(state='hidden')
            assert 'expirado' in card.locator('[role=status]').text_content()
            gerar.click()
            imagem.wait_for()
            assert original != imagem.get_attribute('src')
            estado = 'vinculado'
            pagina.wait_for_selector('[data-estado=vinculado]')
            assert not imagem.is_visible()
            pagina.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            assert len(consultas) == 2
            if pasta and largura == 1024:
                capturar(pagina, card, 'sucesso', largura)
        assert not erros
    finally:
        pagina.close()


@pytest.mark.parametrize('largura', LARGURAS)
def test_minha_conta_desvincula_com_confirmacao(navegador, client, data_manager, config_file, largura):
    from tests.test_telegram_autoatendimento import entrar

    config_file(IS_CONFIGURED=True, TELEGRAM_ENABLED=True, XP_ENABLED=False)
    data_manager.set_user_profile('22', {'username': 'Ana', 'telegram_user': '987654321'})
    entrar(client, '22')
    html = client.get('/account').text
    arquivos = _ficheiros_servidos(None)
    pagina = navegador.new_page(viewport={'width': largura, 'height': 920}, service_workers='block')
    pagina.set_default_timeout(7000)
    erros = []
    pagina.on('pageerror', lambda erro: erros.append(str(erro)))
    removidos = []

    def responder(route):
        caminho = urlsplit(route.request.url).path
        if caminho == '/account':
            route.fulfill(content_type='text/html', body=html)
        elif caminho == '/api/users/account/details':
            route.fulfill(json=dict(success=True, username='Ana', profile_details={}, libraries=[],
                                    expiration_info={}, notification_settings={'telegram_enabled': True}))
        elif caminho.endswith('/telegram/desvincular'):
            removidos.append(True)
            route.fulfill(json=dict(success=True, estado='disponivel'))
        elif caminho.startswith('/api/'):
            route.fulfill(json=dict(success=True))
        elif arquivos.get(caminho):
            route.fulfill(path=arquivos[caminho])
        else:
            route.fulfill(status=204)

    pagina.route('**/*', responder)
    try:
        pagina.goto('http://127.0.0.1/account')
        card = pagina.locator('[data-telegram]')
        card.wait_for()
        pagina.evaluate("d=>document.documentElement.classList.toggle('dark', d)", largura in (390, 1024))
        capturar(pagina, card, 'conta', largura)
        assert '987654321' not in html
        assert 'Apenas notificações' in card.inner_text()
        botao = card.locator('[data-acao=remover]')
        pagina.once('dialog', lambda dialog: dialog.dismiss())
        botao.click()
        assert not removidos
        pagina.once('dialog', lambda dialog: dialog.accept())
        botao.click()
        pagina.wait_for_selector('[data-estado=disponivel]')
        assert len(removidos) == 1
        assert not erros
    finally:
        pagina.close()


@pytest.mark.parametrize('falha', ['rede', 'timeout', 429, 502, 503, 'invalida'])
def test_reconexao_sem_perder_qr(navegador, client, config_file, servidor, db_session, falha):
    from app.blueprints.telegram import _qr
    servidor(cria_contas=True)
    config_file(IS_CONFIGURED=True)
    html = client.get('/invite/ABC').text
    arquivos = _ficheiros_servidos(None)
    pagina = navegador.new_page(service_workers='block')
    pagina.set_default_timeout(8000)
    link = 'https://t.me/Exemplo?start=vincular_' + 'a' * 32
    qr = _qr(link)
    chamadas = []

    def responder(route):
        caminho = urlsplit(route.request.url).path
        if caminho == '/invite/ABC':
            route.fulfill(content_type='text/html', body=html)
        elif caminho.startswith('/api/invites/details/'):
            route.fulfill(json=dict(success=True, details={}))
        elif caminho == '/api/invites/claim':
            route.fulfill(json=dict(success=True, user_data=dict(username='Ana', contact_channels=['telegram'])))
        elif caminho == '/api/invites/claim/telegram':
            route.fulfill(json=dict(estado='pendente', segundos=900, versao='teste', link=link, qr=qr))
        elif caminho.endswith('/telegram/status'):
            chamadas.append(route.request.post_data_json)
            if len(chamadas) > 1:
                route.fulfill(json=dict(estado='vinculado'))
            elif falha == 'rede':
                route.abort()
            elif falha == 'timeout':
                return
            elif falha == 'invalida':
                route.fulfill(body='invalida')
            else:
                route.fulfill(status=falha, headers={'Retry-After': '4'}, json={})
        elif arquivos.get(caminho):
            route.fulfill(path=arquivos[caminho])
        else:
            route.fulfill(status=204)

    pagina.route('**/*', responder)
    try:
        pagina.goto('http://127.0.0.1/invite/ABC')
        pagina.fill('#register-username', 'Ana')
        pagina.fill('#register-password', 'SenhaDeTeste')
        pagina.click('#register-submit')
        card = pagina.locator('[data-telegram]')
        card.wait_for()
        pagina.clock.install()
        card.locator('[data-acao=gerar]').click()
        card.locator('img').wait_for()
        with pagina.expect_request('**/telegram/status'):
            card.locator('[data-acao=verificar]').click()
        if falha == 'timeout':
            pagina.clock.fast_forward(21000)
        pagina.get_by_text('Tentando reconectar...').wait_for()
        if falha == 'rede' and (pasta := os.environ.get('CAPTURAS_TELEGRAM')):
            card.screenshot(path=f'{pasta}/reconectando.png', animations='disabled')
        assert card.locator('img').get_attribute('src') == qr
        assert card.locator('[data-tempo]').text_content()
        if falha == 429:
            pagina.clock.fast_forward(3000)
            assert len(chamadas) == 1
        pagina.clock.fast_forward(5000)
        pagina.wait_for_selector('[data-estado=vinculado]')
        assert len(chamadas) == 2 and chamadas[0]['codigo'] == chamadas[1]['codigo']
    finally:
        pagina.close()


@pytest.mark.parametrize('largura', LARGURAS)
def test_perfil_administrativo(pagina, largura):
    pagina.set_viewport_size({'width': largura, 'height': 920})
    pagina.evaluate("d=>document.documentElement.classList.toggle('dark', d)", largura in (390, 1024))
    pagina.route('**/api/users/profile/2', lambda r: r.fulfill(json=dict(
        success=True, profile=dict(telegram_user='123456'), notification_settings=dict(telegram_enabled=True))))
    pagina.locator('article[aria-label="Pessoa 2"] [data-action="manage-profile"]').click()
    pagina.wait_for_selector('#profileTelegram')
    capturar(pagina, pagina.locator('#telegram-field-container'), 'usuarios', largura)


@pytest.mark.parametrize('largura', LARGURAS)
def test_configuracoes_telegram(tela, largura):
    page, abrir, _ = tela
    page.set_viewport_size(dict(width=largura, height=920))
    page.route('**/api/telegram/diagnostico', lambda r: r.fulfill(json=dict(
        bot='Conectado', nome='@ExemploBot', metodo='Webhook', webhook='Conectado', auto='Ativado',
        pendentes=0, erro='—', verificado='2026-11-01T12:00:00Z', duplicados=0, divergentes=0, invalidos=0)))
    abrir()
    page.evaluate("d=>document.documentElement.classList.toggle('dark', d)", largura in (390, 1024))
    tab(page, 'notificacoes')
    page.click('#subtab-telegram [data-msg-tab="auto"]')
    page.click('#diagnostico-telegram')
    page.get_by_text('@ExemploBot').wait_for()
    capturar(page, page.locator('#resultado-telegram'), 'configuracoes', largura)


def test_retomada_e_estados_do_convite(navegador, client, config_file, data_manager, servidor, db_session):
    from datetime import datetime, timezone
    from hashlib import sha256
    from app.services import telegram_vinculo as tv
    servidor(cria_contas=True)
    config = config_file(IS_CONFIGURED=True, TELEGRAM_ENABLED=True, TELEGRAM_BOT_TOKEN='123:teste')
    data_manager.set_user_profile('22', dict(username='Ana'))
    tv.autorizar_resgate('22', 'segredo', {})
    tv.solicitar(config, '22', 'segredo', 'webhook')
    with client.session_transaction() as sessao:
        sessao['resgate_recente'] = dict(media_user_id='22', autorizacao_telegram='segredo',
                                          em=datetime.now(timezone.utc).isoformat(),
                                          convite_hash=sha256(b'ABC').hexdigest())
    html = client.get('/invite/ABC').text
    assert 'loading-spinner" role' not in html and 'loading-spinner" role' in client.get('/invite/XYZ').text
    arquivos = _ficheiros_servidos(None)
    page = navegador.new_page(viewport=dict(width=390, height=920), service_workers='block', reduced_motion='reduce')
    page.set_default_timeout(6000)
    erros, chamadas = [], []
    page.on('pageerror', lambda e: erros.append(str(e)))
    page.on('console', lambda msg: erros.append(msg.text) if msg.type == 'error' else None)
    estado, fila = 'aprovar', False

    def responder(route):
        caminho = urlsplit(route.request.url).path
        if caminho == '/invite/ABC':
            route.fulfill(content_type='text/html', body=html)
        elif caminho.endswith('/telegram/status'):
            chamadas.append(route.request.post_data_json)
            if estado != 'aguardar':
                route.fulfill(json=dict(estado=estado, verificar_fila=fila, versao='nova',
                                        segundos=412 if estado == 'aprovar' else 0))
        elif arquivos.get(caminho):
            route.fulfill(path=arquivos[caminho])
        else:
            route.fulfill(status=204)

    page.route('**/*', responder)
    try:
        page.goto('http://127.0.0.1/invite/ABC')
        card = page.locator('[data-telegram]')
        page.wait_for_selector('[data-estado=aprovar]')
        assert '06:52' in card.inner_text() and chamadas == [{'acao': 'retomar'}]
        assert not card.evaluate('el=>el.getAnimations().length')
        capturar(page, card, 'aprovar', 390)
        estado = 'recusado'
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_selector('[data-estado=recusado]')
        assert card.locator('[data-acao=verificar]').is_hidden()
        assert card.locator('img').is_hidden()
        capturar(page, card, estado, 390)
        for estado in ['cancelado', 'expirado', 'conflito', 'indisponivel']:
            page.reload()
            page.wait_for_selector(f'[data-estado={estado}]')
            capturar(page, card, estado, 390)
        fila, estado = True, 'aprovar'
        page.reload()
        page.get_by_text('Para continuar sem webhook', exact=False).wait_for()
        assert 'Gerar novo link' in card.inner_text()
        assert not card.locator('[data-acao=reenviar]').is_visible()
        estado = 'aguardar'
        with page.expect_request('**/telegram/status'):
            card.locator('[data-acao=verificar]').click()
        antes = len(chamadas)
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        with page.expect_event('requestfailed', predicate=lambda r: r.url.endswith('/telegram/status')):
            card.evaluate('el=>el.remove()')
        assert len(chamadas) == antes and not erros
    finally:
        page.close()


def test_duas_abas_expiracao_e_resposta_atrasada(navegador, client, data_manager, config_file):
    from tests.test_telegram_autoatendimento import entrar
    config_file(IS_CONFIGURED=True, TELEGRAM_ENABLED=True, XP_ENABLED=False)
    data_manager.set_user_profile('22', {'username': 'Ana'})
    entrar(client, '22')
    html = client.get('/account').text
    arquivos = _ficheiros_servidos(None)
    contextos = [navegador.new_context(service_workers='block', reduced_motion='reduce') for _ in range(2)]
    versoes, pedidos = [], []

    def responder(route):
        caminho = urlsplit(route.request.url).path
        if caminho == '/account':
            route.fulfill(content_type='text/html', body=html)
        elif caminho == '/api/users/account/details':
            route.fulfill(json=dict(success=True, username='Ana', profile_details={}, libraries=[],
                                    expiration_info={}, notification_settings={'telegram_enabled': True}))
        elif caminho.startswith('/api/telegram/'):
            dados = route.request.post_data_json
            pedidos.append(dados)
            if dados['acao'] == 'gerar':
                versoes.append(str(len(versoes)+1))
            elif dados['acao'] == 'cancelar':
                assert dados['versao'] == versoes[-1]
                return route.fulfill(json=dict(estado='cancelado'))
            elif dados['acao'] != 'retomar' and dados.get('versao') != versoes[-1]:
                return route.fulfill(json=dict(estado='substituido'), status=409)
            route.fulfill(json=dict(estado='pendente', versao=versoes[-1], segundos=8 if len(versoes)==1 else 800))
        elif arquivos.get(caminho):
            route.fulfill(path=arquivos[caminho])
        else:
            route.fulfill(json=dict(success=True, notifications=[]))

    for contexto in contextos:
        contexto.route('**/*', responder)
    try:
        a, b = [ctx.new_page() for ctx in contextos]
        for p in (a, b):
            p.set_default_timeout(5000)
            p.clock.install()
            p.goto('http://127.0.0.1/account')
            p.click('[data-acao=gerar]')
            p.wait_for_selector('[data-estado=pendente]')
        a.clock.fast_forward(9000)
        a.wait_for_selector('[data-estado=substituido]')
        assert pedidos[-1] == dict(acao='acompanhar', versao='1')
        assert a.is_hidden('[data-acao=cancelar]') and a.is_hidden('[data-acao=gerar]')
        a.click('[data-acao=retomar]')
        a.wait_for_selector('[data-estado=pendente]')
        assert pedidos[-1] == dict(acao='retomar')
        # Mesmo se um transporte ignorar o AbortSignal, a resposta antiga não ganha.
        a.evaluate("""() => {
            const fetchOriginal = window.fetch;
            window.fetch = (url,opts) => url.endsWith('/telegram/status')
                ? new Promise(resolve => { window.atrasada = () => resolve(Response.json({estado:'cancelado'})); })
                : fetchOriginal(url,opts);
        }""")
        a.click('[data-acao=verificar]')
        a.click('[data-acao=gerar]')
        a.wait_for_selector('[data-telegram][aria-busy=false]')
        a.evaluate('window.atrasada()')
        a.click('[data-acao=cancelar]')
        a.wait_for_selector('[data-estado=cancelado]')
        assert pedidos[-1]['versao'] == '3'
    finally:
        for contexto in contextos:
            contexto.close()
