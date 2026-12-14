"""Páginas reais com respostas controladas, sem salvar configurações ou fazer cobranças."""
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_users_api_authorization import _autenticar
from tests.test_usuarios_no_navegador import navegador  # noqa: F401


@pytest.fixture()
def pagina(client, config_file, db_session, navegador):
    config_file(IS_CONFIGURED=True, ADMIN_USER='dono', ADMIN_USER_ID='1')
    _autenticar(client, '1', 'admin')
    arquivos = _ficheiros_servidos(None)
    p = navegador.new_page(viewport={'width': 360, 'height': 800}, service_workers='block')
    p.set_default_timeout(5000)
    erros = []
    p.on('pageerror', lambda e: erros.append(str(e)))

    def servir(route):
        caminho = urlsplit(route.request.url).path
        if caminho in ('/financial', '/setup'):
            html = client.get(caminho + ('?force=true' if caminho == '/setup' else ''))
            assert html.status_code == 200
            return route.fulfill(body=html.data, content_type='text/html',
                                 headers={'Content-Security-Policy': html.headers['Content-Security-Policy']})
        if caminho in arquivos and arquivos[caminho]:
            return route.fulfill(path=arquivos[caminho])
        if caminho.startswith('/api/'):
            return route.fulfill(json=dict(success=True, notifications=[], unread_count=0, coupons=[]))
        route.abort()

    p.route('**/*', servir)
    try:
        yield p
        assert not erros
    finally:
        p.close()


def resumo(route):
    consulta = parse_qs(urlsplit(route.request.url).query)
    mes = int(consulta['month'][0])
    ano = int(consulta['year'][0])
    route.fulfill(json=dict(success=True, query_date=dict(month=mes, year=ano), summary=dict(
        total_revenue=mes * 100, sales_count=2, daily_revenue={'1': mes * 100},
        weekly_revenue={'Semana 1': mes * 100, 'Semana 2': 0},
        recent_transactions=[dict(username='Marina', created_at='2026-02-01T12:00:00Z', screens=2,
                                  txid='teste', value=mes * 100)],
        upcoming_expirations=[dict(username='Pedro', days_left=0, expiration_date='01/01/2026', screen_limit=2)])))


def sem_transbordamento(p):
    assert p.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_financeiro_fim_de_mes_respostas_fora_de_ordem_e_relatorio(pagina):
    p = pagina
    p.clock.set_fixed_time('2026-03-31T12:00:00Z')
    pendentes = []
    p.route('**/financial/summary?*', lambda r: pendentes.append(r) if 'month=2&' in r.request.url else resumo(r))
    p.goto('http://127.0.0.1/financial')
    p.wait_for_selector('#financialDashboard')
    assert 'Hoje' in p.inner_text('#renewalsList')
    sem_transbordamento(p)
    p.click('#prevMonthBtn')
    assert 'Fevereiro' in p.inner_text('#currentMonthLabel')
    p.click('#prevMonthBtn')
    p.wait_for_selector('#financialDashboard')
    pendentes[0].fulfill(json=dict(success=False, message='Resposta antiga'))
    p.wait_for_load_state('networkidle')
    assert 'Janeiro' in p.inner_text('#currentMonthLabel') and '100,00' in p.inner_text('#totalRevenue')
    assert not p.is_visible('#errorContainer')
    p.click('[data-chart-view="weekly"]')
    assert p.evaluate("Chart.getChart('revenueChart').data.labels") == ['Semana 1', 'Semana 2']
    p.click('[data-tab="reports"]')
    assert p.input_value('#startDate') == '2026-01-01' and p.input_value('#endDate') == '2026-01-31'
    p.fill('#startDate', '2025-12-12')
    p.click('[data-tab="summary"]')
    p.click('#currentMonthBtn')
    p.click('[data-tab="reports"]')
    assert p.input_value('#startDate') == '2025-12-12'
    p.click('#reportMonth')
    assert p.input_value('#startDate') == '2026-03-01'
    sem_transbordamento(p)


def test_financeiro_erro_e_recuperacao(pagina):
    p = pagina
    p.route('**/financial/summary?*', resumo)
    p.route('**/financial/summary?*', lambda r: r.fulfill(status=503, json=dict(message='Indisponível')), times=1)
    p.goto('http://127.0.0.1/financial')
    p.click('#retryFinancial')
    p.wait_for_selector('#financialDashboard')
    p.click('[data-tab="coupons"]')
    p.wait_for_selector('#couponsListContainer')
    sem_transbordamento(p)


def test_assistente_jellyfin_troca_de_servidor_e_falha_ao_salvar(pagina):
    p = pagina
    pendentes, gravacoes = [], []
    p.route('**/setup/jellyfin-users', lambda r: pendentes.append(r))

    def salvar(route):
        gravacoes.append(route.request.post_data_json)
        route.fulfill(status=400, json=dict(success=False, message='Confira os dados'))

    p.route('**/setup/save', salvar)
    p.goto('http://127.0.0.1/setup')
    p.click('#setup-theme')
    p.click('#start-setup')
    p.click('[data-server-type=jellyfin]')
    p.click('#connect-jellyfin')
    assert p.locator('#jellyfin_url').evaluate('el => el === document.activeElement')
    p.fill('#jellyfin_url', 'https://servidor.test')
    p.fill('#jellyfin_api_key', 'simulada')
    with p.expect_request('**/setup/jellyfin-users'):
        p.press('#jellyfin_api_key', 'Enter')
    p.click('[data-server-type=plex]')
    dados = dict(success=True, users=[dict(id='1', name='a' * 95, is_admin=True)])
    pendentes[0].fulfill(json=dados)
    p.wait_for_load_state('networkidle')
    assert p.is_visible('#login-with-plex') and not p.is_visible('#server-list')
    p.click('[data-server-type=jellyfin]')
    with p.expect_request('**/setup/jellyfin-users'):
        p.press('#jellyfin_api_key', 'Enter')
    pendentes[1].fulfill(json=dados)
    p.check('#admin-0')
    sem_transbordamento(p)
    p.click('#next-2')
    assert not p.is_visible('#setup-card-tautulli')
    assert p.get_attribute('[role=progressbar]', 'aria-valuenow') == '4'
    sem_transbordamento(p)
    p.click('#finish-setup')
    p.wait_for_selector('#finish-setup:enabled')
    assert len(gravacoes) == 1 and gravacoes[0]['admin_user_id'] == '1'
    assert 'TAUTULLI_API_KEY' not in gravacoes[0]


def test_assistente_descarta_backup_invalido_e_permite_voltar(pagina):
    p = pagina
    p.goto('http://127.0.0.1/setup')
    p.click('#go-to-restore')
    assert not p.is_visible('[role=progressbar]')
    arquivo = dict(name='arquivo.zip', mimeType='application/zip', buffer=b'simulado')
    p.set_input_files('#restore-file-input', arquivo)
    assert p.is_enabled('#restore-submit')
    p.set_input_files('#restore-file-input', dict(arquivo, name='outro.txt'))
    assert p.is_disabled('#restore-submit') and 'arquivo.zip' not in p.inner_text('#restore-file-label')
    p.click('[data-step="4"] .btn-prev')
    assert p.is_visible('#start-setup')
    assert p.get_attribute('[role=progressbar]', 'aria-valuenow') == '1'


def test_assistente_plex_conexao_e_selecao_de_servidor(pagina):
    p = pagina
    p.add_init_script("""
        window.open = () => ({
            closed: false, close() { this.closed = true; },
            location: { replace(url) { window.urlLogin = url; } }
        });
        const original = window.fetch;
        window.fetch = (url, options) => String(url).startsWith('https://plex.tv/api/v2/pins?')
            ? Promise.resolve(Response.json({id: 123, code: 'teste'}))
            : original(url, options);
    """)
    p.route('**/plex/auth-context', lambda r: r.fulfill(json=dict(success=True, product_name='Painel', client_id='abc')))
    p.route('**/plex/check-pin/abc/123', lambda r: r.fulfill(json=dict(success=True)))
    servidor = dict(name='<b>Casa</b>', connections=[dict(local=True, uri='https://plex.test:32400')])
    p.route('**/setup/servers', lambda r: r.fulfill(json=dict(
        success=True, token='simulado', username='admin', servers=[servidor])))
    p.goto('http://127.0.0.1/setup')
    p.click('#start-setup')
    p.click('#login-with-plex')
    p.wait_for_selector('#server-0-0', timeout=8000)
    assert p.evaluate('window.urlLogin').startswith('https://app.plex.tv/auth#')
    assert p.inner_text('#server-list h3') == servidor['name']
    assert p.is_disabled('#next-2')
    sem_transbordamento(p)
    p.check('#server-0-0')
    p.click('#next-2')
    assert p.is_visible('#setup-card-tautulli')
    sem_transbordamento(p)


def test_financeiro_editar_cancelar_e_falha_ao_desativar_cupom(pagina):
    p = pagina
    p.route('**/financial/summary?*', resumo)
    p.goto('http://127.0.0.1/financial')
    lista = p.get_attribute('#financial-script', 'data-coupons-list-url')
    alterar = p.get_attribute('#financial-script', 'data-coupons-toggle-base-url')[:-1] + '1'
    cupom = dict(code='PROMO' * 8, id=1, discount_type='percentage', value=10, max_uses=0, use_count=1, is_active=True)
    p.route('**' + lista, lambda r: r.fulfill(json=dict(success=True, coupons=[cupom])))
    p.route('**' + alterar, lambda r: r.fulfill(status=503, json=dict(success=False, message='Indisponível')))
    p.click('[data-tab="coupons"]')
    p.wait_for_selector('[data-action="edit-coupon"]')
    assert p.locator('#couponsListContainer').evaluate('el => el.scrollWidth <= el.clientWidth')
    assert not p.is_visible('#cancelCouponEdit')
    p.click('[data-action="edit-coupon"]')
    assert p.input_value('#couponCode') == cupom['code']
    p.click('#cancelCouponEdit')
    assert not p.input_value('#couponCode')
    toggle = p.locator('[data-action="toggle-coupon"]')
    with p.expect_response('**' + alterar):
        toggle.press('Space')
    p.wait_for_selector('[data-action="toggle-coupon"]:enabled:checked', state='attached')
    sem_transbordamento(p)


def test_financeiro_mes_sem_pagamentos_e_retorno_ao_atual(pagina):
    p = pagina
    p.set_viewport_size(dict(width=1280, height=850))
    p.emulate_media(color_scheme='dark', reduced_motion='reduce')
    p.clock.set_fixed_time('2026-03-31T12:00:00Z')
    p.route('**/financial/summary?*', resumo)
    p.goto('http://127.0.0.1/financial')
    p.wait_for_selector('#revenueChart')
    p.route('**/financial/summary?*', lambda r: r.fulfill(json=dict(
        success=True, query_date=dict(month=2, year=2026), summary=dict(sales_count=0))), times=1)
    p.click('#prevMonthBtn')
    p.wait_for_selector('#chartNotice')
    assert not p.is_visible('#revenueChart')
    assert 'Nenhum pagamento' in p.inner_text('#chartNotice')
    p.click('[data-tab="reports"]')
    assert p.input_value('#endDate') == '2026-02-28'
    p.click('[data-tab="summary"]')
    p.click('#currentMonthBtn')
    p.wait_for_selector('#revenueChart')
    assert not p.is_visible('#chartNotice') and p.is_disabled('#nextMonthBtn')
    sem_transbordamento(p)
