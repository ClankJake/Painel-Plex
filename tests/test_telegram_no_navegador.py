"""Fluxo real da página de convite com respostas locais, sem abrir o Telegram."""
import os
from urllib.parse import urlsplit

import pytest

from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_pagina_de_convite import servidor
from tests.test_usuarios_no_navegador import navegador


@pytest.mark.parametrize('largura', [360, 768, 1024, 1440])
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
            route.fulfill(json=dict(success=True, estado='pendente', segundos=900, link=link, qr=_qr(link)))
        elif caminho.endswith('/telegram/status'):
            consultas.append(route.request.post_data_json)
            route.fulfill(json=dict(success=True, estado=estado, segundos=899 if estado == 'pendente' else 0))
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
        if largura == 360:
            if pasta:
                pagina.screenshot(path=f'{pasta}/convite-{largura}.png')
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
                pagina.screenshot(path=f'{pasta}/convite-{largura}.png')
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
                pagina.screenshot(path=f'{pasta}/sucesso.png')
        assert not erros
    finally:
        pagina.close()


def test_minha_conta_desvincula_com_confirmacao(navegador, client, data_manager, config_file):
    from tests.test_telegram_autoatendimento import entrar

    config_file(IS_CONFIGURED=True, TELEGRAM_ENABLED=True, XP_ENABLED=False)
    data_manager.set_user_profile('22', {'username': 'Ana', 'telegram_user': '987654321'})
    entrar(client, '22')
    html = client.get('/account').text
    arquivos = _ficheiros_servidos(None)
    pagina = navegador.new_page(viewport={'width': 1024, 'height': 920}, service_workers='block')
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
            route.fulfill(json=dict(estado='pendente', segundos=900, link=link, qr=qr))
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
