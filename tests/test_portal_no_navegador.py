"""Fluxos reais com o mesmo servidor simulado da Minha Conta e do portal."""
import base64
import io
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import qrcode

from tests.test_login_e_pagamento_publico import portal
from tests.test_minha_conta import conta
from tests.test_usuarios_no_navegador import navegador, pagina

TELAS = [(320, 568), (360, 800), (375, 812), (390, 844), (412, 915), (768, 1024),
         (1024, 768), (1366, 768), (1920, 1080)]


def cabe(page):
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    fora = page.evaluate("""() => [...document.querySelectorAll('button, input, dialog[open], #pix-qr-code')].filter(el => {
        const r = el.getBoundingClientRect();
        return r.width && !el.closest('#account-tabs, .xp-hub, .sr-only, [hidden]') &&
            (r.left < -1 || r.right > innerWidth + 1);
    }).map(el=>el.id || el.outerHTML.slice(0,100))""")
    assert not fora, (page.viewport_size, fora)


def capturar(page, nome):
    pasta = os.getenv('PORTAL_SCREENSHOTS')
    if pasta:
        caminho = Path(pasta) / (nome + '.png')
        caminho.parent.mkdir(parents=True, exist_ok=True)
        page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
        page.screenshot(path=caminho, full_page=True, animations='disabled')


def conectar(socket):
    def responder(mensagem):
        if mensagem in ('40', '40/dashboard,'):
            socket.send(mensagem + '{"sid":"teste"}')
    socket.on_message(responder)
    socket.send('0{"sid":"teste","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')


def simular_pix(page):
    png = io.BytesIO()
    qrcode.make('APENAS PARA TESTES DE INTERFACE').save(png, format='PNG')
    code = 'data:image/png;base64,' + base64.b64encode(png.getvalue()).decode()
    fim = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    page.route('**/create-charge', lambda r: r.fulfill(json=dict(success=True, status='ATIVA',
        txid='teste', pix_copy_paste='APENAS PARA TESTES DE INTERFACE', qr_code_image=code, expires_at=fim)))
    page.route('**/status/teste', lambda r: r.fulfill(json=dict(success=True, status='ATIVA', financial_confirmed=False)))


@pytest.mark.parametrize('publico', [True, False])
def test_telas_e_pix(request, publico):
    abrir, page, *_ = request.getfixturevalue('portal' if publico else 'conta')
    erros = []
    page.route_web_socket('**/socket.io/**', conectar)
    page.route('**/api/notifications**', lambda r: r.fulfill(json=dict(
        success=True, notifications=[], unread_count=0)))
    page.on('console', lambda mensagem: erros.append(mensagem.text)
            if mensagem.type == 'error' and not mensagem.text.startswith('Failed to load resource:') else None)
    page.emulate_media(reduced_motion='reduce')
    nome = 'portal' if publico else 'conta'
    simular_pix(page)
    if publico:
        page.route('**/public-profile-by-token/**', lambda r: r.fulfill(json=dict(success=True,
            profile=dict(username='Marina', screens=2, expiration_date_formatted='18/10/2030',
                         expiration_date_iso='2030-10-18T18:00:00Z', expiration_info=dict(days_left=3)))))
        abrir(nome='Marina')
        page.wait_for_selector('#paymentContainer')
    else:
        page.route('**/payments/42?*', lambda r: r.fulfill(json=dict(success=True, payments=[
            dict(value=35, status='CONCLUIDA', created_at='2030-09-18T14:00:00Z',
                 provider='PIX', screens=2, original_cents=4000, referral_credit_used=5)])))
        abrir(username='Júlia', libraries=['Filmes e séries', 'Documentários', 'Animações'],
              profile_details=dict(name='Júlia', overseerr_access=True), email='julia@example.test', effective_screens=3,
              expiration_info=dict(date='18 de outubro de 2030', status='expiring', days_left=3),
              watch_stats=dict(level_info=dict(level_icon='🎬', level_number=3, level_name='Cinéfilo')))
    for estado in ('resumo', 'pix'):
        if estado == 'pix':
            if not publico:
                page.click('#account-renew')
                page.check('[name=payment-plan][value="2"]')
            page.click('#initiatePixButton')
            page.wait_for_selector('#pix-qr-code')
            page.wait_for_selector('#pix-countdown')
        for largura, altura in TELAS:
            page.set_viewport_size(dict(width=largura, height=altura))
            for escuro in (False, True):
                page.evaluate('dark=>document.documentElement.classList.toggle("dark",dark)', escuro)
                cabe(page)
                if estado == 'pix':
                    qr = page.locator('#pix-qr-code').bounding_box()
                    assert qr['width'] == pytest.approx(qr['height'], abs=1) and qr['height'] < altura
                if largura in (390, 1366):
                    capturar(page, f"{nome}-{estado}-{largura}-{'escuro' if escuro else 'claro'}")
        page.set_viewport_size(dict(width=1366, height=768))
        page.evaluate("document.body.style.zoom='200%'")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.evaluate("document.body.style.zoom=''")

    page.route('**/status/teste', lambda r: r.fulfill(json=dict(success=True, status='EXPIRADA',
               financial_confirmed=True, applied=False, requires_review=True, can_retry=True)))
    page.click('#check-payment')
    page.wait_for_selector('#polling-status >> text=análise')
    assert not page.is_visible('#pix-tools') and not page.is_visible('#pix-retry')
    assert not erros


@pytest.mark.parametrize('estado', ['EXPIRADA', 'CANCELADA', 'FALHOU'])
def test_encerramento_exige_validacao(portal, estado):
    abrir, page, chamadas, _ = portal
    abrir()
    page.click('#initiatePixButton')
    page.route('**/status/exemplo', lambda r: r.fulfill(json=dict(success=True, status=estado,
               financial_confirmed=False, applied=False, requires_review=False, can_retry=True)))
    page.click('#check-payment')
    page.click('#pix-retry')
    page.wait_for_selector('#initiatePixButton:enabled')
    assert sum(url.endswith('create-charge') for url, _ in chamadas) == 1


def test_preco_atualizado_e_xp_sem_perder_rascunho(conta):
    abrir, page, chamadas = conta
    abrir(username='A' * 80, email='m' * 115 + '@teste.local', libraries=['Biblioteca' * 25])
    cabe(page)
    page.fill('#profileName', 'Não salvo')
    page.click('[aria-controls=contacts-panel]')
    page.wait_for_selector('#profileName', state='hidden')
    page.click('#account-renew')
    page.check('[name=payment-plan][value="2"]')
    page.route('**/create-charge', lambda r: r.fulfill(status=409, json=dict(success=False, price_changed=True)), times=1)
    page.route('**/payments/options', lambda r: r.fulfill(json=dict(success=True, prices={'2': 57},
               providers={'efi': True}, available_credit=2)))
    page.click('#initiatePixButton')
    page.wait_for_selector('#payment-notice >> text=total mudou')
    page.check('[name=payment-plan][value="2"]')
    assert '55,00' in page.inner_text('#payment-total')
    page.click('[data-tab=overview]')
    page.evaluate("document.dispatchEvent(new CustomEvent('xp:account'))")
    page.wait_for_function("document.querySelector('#account-overview-tab').ariaSelected==='true'")
    page.click('[aria-controls=contacts-panel]')
    assert page.input_value('#profileName') == 'Não salvo'
    page.wait_for_timeout(200)
    with page.expect_request('**/payments/options'):
        page.click('[data-tab=payment]')
    page.click('#payment-history-container button')
    page.wait_for_selector('#payment-details[open]')
    page.keyboard.press('Escape')
    assert page.locator('#payment-history-container button').evaluate('el => document.activeElement === el')
    assert not any(url.endswith('create-charge') for url, _ in chamadas)
    cabe(page)


def test_recuperar_apos_retorno_e_falha_temporaria(portal):
    abrir, page, chamadas, planos = portal
    planos['pending'] = dict(status='ATIVA', txid='pendente', value=35, screens=2)
    page.route('**/status/pendente', lambda r: r.fulfill(json=dict(success=True, status='ATIVA', pix_copy_paste='exemplo')))
    abrir()
    page.click('#continue-payment')
    page.wait_for_selector('#pix-tools')
    page.route('**/status/pendente', lambda r: r.fulfill(json=dict(success=True, status='PROCESSANDO',
        financial_confirmed=True, applied=False)), times=1)
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', {configurable:true, value:true});
        document.dispatchEvent(new Event('visibilitychange'));
        Object.defineProperty(document, 'hidden', {configurable:true, value:false});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_selector('#polling-status >> text=Pagamento recebido')
    assert not page.is_visible('#pix-tools')
    page.click('#check-payment')
    page.wait_for_selector('#check-payment:enabled')
    assert not page.is_visible('#pix-tools')
    assert not any(url.endswith('create-charge') for url, _ in chamadas)


def test_rede_backoff_retorno_e_confirmacao_do_acesso(portal):
    abrir, page, criacoes, _ = portal
    page.clock.install()
    consultas = []

    def responder(r):
        consultas.append(r.request.url)
        if len(consultas) == 1:
            return r.abort()
        if len(consultas) == 2:
            return r.fulfill(status=404, json=dict(success=False, status='NOT_FOUND'))
        return r.fulfill(json=dict(success=True, status='CONCLUIDA', financial_confirmed=True,
            applied=True, requires_review=False, access_pending=len(consultas) == 3,
            user_status='active', effective_screens=3, expiration_date_formatted='12/04/2030'))

    page.route('**/status/exemplo', responder)
    abrir()
    page.wait_for_selector('#initiatePixButton:enabled')
    page.evaluate("() => { const b=document.querySelector('#initiatePixButton'); b.click(); b.click(); }")
    page.wait_for_selector('#pix-tools')
    assert sum(path.endswith('/create-charge') for path, _ in criacoes) == 1
    page.clock.fast_forward(5100)
    page.wait_for_selector('#polling-status >> text=Não foi possível')
    page.clock.fast_forward(6000)
    assert len(consultas) == 1
    page.clock.fast_forward(5000)
    page.wait_for_selector('#check-payment:enabled')
    assert len(consultas) == 2
    page.clock.fast_forward(12000)
    assert len(consultas) == 2
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.wait_for_selector('#access-wait')
    assert not page.is_visible('#access-ready')
    page.clock.fast_forward(61000)
    assert len(consultas) == 3
    page.click('#check-access')
    page.wait_for_selector('#access-ready')
    assert '12/04/2030' in page.inner_text('#access-end')
    assert '3' in page.inner_text('#access-screens')
    assert not page.is_visible('#check-access')


def test_expiracao_com_consulta_pendente_e_revisao(portal):
    abrir, page, chamadas, _ = portal
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    page.clock.install(time=now)
    pendentes = []
    page.route('**/create-charge', lambda r: r.fulfill(json=dict(success=True, status='ATIVA',
        txid='teste', pix_copy_paste='PIX', expires_at=(now + timedelta(seconds=10)).isoformat())))
    page.route('**/status/teste', lambda r: pendentes.append(r))
    abrir()
    page.click('#initiatePixButton')
    page.wait_for_selector('#pix-countdown')
    assert page.is_visible('#pix-image-error')
    with page.expect_request('**/status/teste'):
        page.click('#check-payment')
    assert page.is_disabled('#check-payment')
    page.clock.fast_forward(11000)
    page.wait_for_selector('#pix-tools', state='hidden')
    assert len(pendentes) == 1
    pendentes[0].fulfill(json=dict(success=True, status='FALHOU', financial_confirmed=True,
                                  applied=False, requires_review=False, can_retry=True))
    page.wait_for_selector('#polling-status >> text=análise')
    assert not page.is_visible('#pix-retry')
    with page.expect_request('**/status/teste'):
        page.click('#check-payment')
    pendentes[-1].fulfill(json=dict(success=True, status='ATIVA', financial_confirmed=False))
    page.wait_for_selector('#check-payment:enabled')
    assert not page.is_visible('#pix-tools')
    assert not any(path.endswith('create-charge') for path, _ in chamadas)


def test_cupom_invalido_remocao_e_gratuidade_sem_gateway(portal):
    abrir, page, chamadas, planos = portal
    planos.update(providers={})
    abrir(nome='Assinante' * 20)
    page.wait_for_selector('#paymentContainer')
    assert page.is_disabled('#initiatePixButton')
    page.press('#coupon-disclosure summary', 'Enter')
    page.route('**/validate-coupon', lambda r: r.fulfill(status=400, json=dict(
        success=False, message='Cupom expirado. ' + 'x' * 250)), times=1)
    page.fill('#couponCodeInput', 'expirado')
    page.click('#applyCouponBtn')
    page.wait_for_selector('#coupon-status >> text=Cupom expirado')
    cabe(page)
    page.fill('#couponCodeInput', 'parcial')
    page.click('#applyCouponBtn')
    page.click('#remove-coupon')
    assert page.input_value('#couponCodeInput') == '' and '35,00' in page.inner_text('#payment-total')
    page.route('**/validate-coupon', lambda r: r.fulfill(json=dict(success=True,
        coupon_applied=True, message='Gratuito', discounted_price=0, referral_credit_applied=0)))
    page.route('**/create-charge', lambda r: r.fulfill(json=dict(success=True, free_renewal=True, user_status='active')))
    page.fill('#couponCodeInput', 'total')
    page.click('#applyCouponBtn')
    with page.expect_request('**/create-charge') as req:
        page.click('#initiatePixButton')
    assert 'provider' not in req.value.post_data_json
    page.wait_for_selector('#success-display')
    assert not page.is_visible('#pix-tools') and not page.is_visible('#access-paid')


def test_secoes_independentes_historico_e_conflito_sem_reenvio(conta):
    abrir, page, chamadas = conta
    page.route('**/account/details?part=libraries', lambda r: r.fulfill(status=503, json=dict(success=False)), times=1)
    page.route('**/payments/42?*', lambda r: r.fulfill(json=dict(success=True, payments=[
        dict(value=22, status='CONCLUIDA', original_cents=4000, referral_credit_used=8, coupon_code='APLICADO',
             description='Pagamento ' + r.request.url[-1])], pagination=dict(has_more=r.request.url.endswith('1')))))
    abrir(deferred=True, profile_details=dict(name='Conta', overseerr_access=False))
    assert not page.is_visible('[data-tab=requests]')
    page.click('#library-list button')
    page.wait_for_selector('#library-list >> text=Filmes')
    page.press('[data-tab=overview]', 'ArrowRight')
    page.click('#payment-history-container >> text=Ver mais')
    page.wait_for_selector('#payment-history-container >> text=Pagamento 2')
    page.locator('#payment-history-container button').last.click()
    detalhes = page.inner_text('#transaction-info')
    assert all(valor in detalhes for valor in ['8,00', '10,00', '22,00'])
    page.keyboard.press('Escape')
    page.check('[name=payment-plan][value="2"]')
    page.route('**/create-charge', lambda r: r.fulfill(status=409, json=dict(
        success=False, message='Outra operação em andamento.', pending=dict(
            txid='outra', status='ATIVA', value=60, screens=3))))
    page.click('#initiatePixButton')
    page.wait_for_selector('#payment-pending')
    assert '60,00' in page.inner_text('#pending-plan')
    assert not page.is_visible('#pix-display')
    assert sum(path.endswith('payments/options') for path, _ in chamadas) == 1


@pytest.mark.parametrize('dados,texto', [
    (dict(expiration_info=dict(status='expiring', days_left=0, date='Hoje')), 'Renovar hoje'),
    (dict(is_on_trial=True, trial_formatted='01/01/2030 às 15:30'), 'Assinar plano'),
    (dict(is_blocked=True, block_reason='trial_expired', trial_ended=True), 'Ativar assinatura'),
    (dict(inactive=True, expiration_info=dict(status='expired')), 'Reativar assinatura'),
    (dict(reactivation_pending=True), 'Processando reativação'),
])
def test_acao_de_acordo_com_a_assinatura(conta, dados, texto):
    abrir, page, _ = conta
    page.set_viewport_size(dict(width=320, height=568))
    abrir(**dados)
    assert page.inner_text('#renew-label') == texto
    assert page.is_disabled('#account-renew') == bool(dados.get('reactivation_pending'))
    cabe(page)


def test_troca_de_cupom_valores_grandes_e_foco_do_provedor(conta):
    abrir, page, chamadas = conta
    page.set_viewport_size(dict(width=320, height=568))
    page.route('**/payments/options', lambda r: r.fulfill(json=dict(success=True, prices={'2': 987654321.33},
        quote_revision='versao', providers={'efi': True, 'mercadopago': True, 'gates2b': True}, available_credit=300)))
    abrir(aba='#payment')
    page.check('[name=payment-plan][value="2"]')
    page.fill('#couponCodeInput', 'cupom')
    page.click('#applyCouponBtn')
    page.wait_for_selector('#applyCouponBtn >> text=Remover')
    page.click('#applyCouponBtn')
    assert page.input_value('#couponCodeInput') == ''
    assert '987.654.021,33' in page.inner_text('#payment-total')
    cabe(page)
    page.click('#initiatePixButton')
    page.wait_for_selector('#providerChoiceModal[open]')
    assert page.evaluate("document.activeElement.closest('dialog').id") == 'providerChoiceModal'
    cabe(page)
    page.keyboard.press('Escape')
    assert page.evaluate("document.activeElement.id") == 'initiatePixButton'
    assert not any(url.endswith('create-charge') for url, _ in chamadas)


def test_administracao_usa_calendario_do_painel_mesmo_em_outro_fuso(pagina, app):
    from unittest.mock import patch
    from flask import render_template
    from app.models import User

    page = pagina
    admin = User(id='1', username='admin', role='admin')
    with app.test_request_context('/users'), patch('flask_login.utils._get_user', lambda: admin):
        html = render_template('users.html', app_base_url='', panel_timezone='America/Manaus')
    page.route('**/users', lambda r: r.fulfill(content_type='text/html', body=html))
    page.route('**/api/users/status**', lambda r: r.fulfill(json=dict(users=[
        dict(id='77', username='Bia', status='active', expiration_date='2030-08-02T04:03:00')])))
    page.clock.install(time=datetime(2030, 8, 2, 3, 58, tzinfo=timezone.utc))
    page.reload(wait_until='domcontentloaded')
    page.wait_for_selector('#userGrid article')
    assert 'amanhã' in page.inner_text('#userGrid')
    assert '00:03' in page.inner_text('#userGrid')
    page.clock.fast_forward(130000)
    assert 'hoje' in page.inner_text('#userGrid')


def test_monitor_nao_libera_sem_aplicacao_nem_exibe_qr_antigo(portal):
    abrir, page, _, _ = portal
    abrir()
    page.click('#initiatePixButton')
    estados = [
        dict(status='PROCESSANDO', financial_confirmed=False, applied=False),
        dict(status='ATIVA', financial_confirmed=False, applied=False),
        dict(status='CONCLUIDA', financial_confirmed=True, applied=False),
        dict(status='CONCLUIDA', financial_confirmed=True, applied=None),
    ]
    for estado in estados:
        page.route('**/status/exemplo', lambda r: r.fulfill(json=dict(success=True, **estado)), times=1)
        with page.expect_response('**/status/exemplo'):
            page.click('#check-payment')
        page.wait_for_selector('#check-payment:enabled')
        assert not page.is_visible('#pix-tools') and not page.is_visible('#success-display')
    page.click('#check-payment')
    page.wait_for_selector('#success-display')
