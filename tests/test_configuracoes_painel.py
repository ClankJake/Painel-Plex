"""Configurações reais do Flask em um navegador com serviços externos simulados."""
from itertools import count
from urllib.parse import urlsplit

import pytest

from app.config import load_or_create_config
from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_users_api_authorization import _autenticar
from tests.test_usuarios_no_navegador import navegador  # noqa: F401


API = '/api/system/settings'
_clientes_visuais = count(1)


@pytest.fixture()
def admin(client, config_file, db_session):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', ADMIN_USER='utilizador-1', APP_TITLE='Meu painel',
                WEBHOOK_AUTHORIZATION_HEADER='Bearer chave', DISCORD_WEBHOOK_URL='https://discord.test/token')
    _autenticar(client, 1, 'admin')
    return client


@pytest.mark.parametrize('dados', [
    {'SCREEN_PRICES': {'1': '19,909'}}, {'SCREEN_PRICES': {'duas': '25'}}, {'SCREEN_PRICES': []},
    {'RENEWAL_PRICE': 'dez'}, {'BACKUP_TIME': '25:00'}, {'CLEANUP_TIME': ''},
    {'STREAM_CHECK_INTERVAL_SECONDS': 4}, {'SHORT_LINK_MAX_AGE_DAYS': 1.5},
    {'RECOMMENDATIONS_TRENDING_LIMIT': 0}, {'RECOMMENDATIONS_TRENDING_LIMIT': 21},
    {'RECOMMENDATIONS_TRENDING_LIMIT': 1.5},
    {'RECOMMENDATIONS_MIN_PERCENT_WATCHED': 101}, {'XP_PER_MINUTE_WATCHED': 'NaN'},
])
def test_rejeita_alteracao_inteira_sem_gravar_parte(admin, dados):
    resposta = admin.post(API, json=dict(dados, APP_TITLE='Não deve ser salvo'))
    assert resposta.status_code == 400
    assert load_or_create_config()['APP_TITLE'] == 'Meu painel'


def test_precos_e_credenciais_apos_salvar(admin):
    dados = admin.get(API).get_json()
    assert dados['WEBHOOK_AUTHORIZATION_HEADER'] == dict(is_set=True, length=12)
    assert dados['DISCORD_WEBHOOK_URL']['is_set']
    assert admin.post(API, json=[]).status_code == 400
    assert admin.post(API, json=dict(SCREEN_PRICES={'2': '19,95'}, RENEWAL_PRICE='15,5',
                                     PRORATION_MIN_CHARGE='2,75', SHORT_LINK_MAX_AGE_DAYS='17')).status_code == 200
    gravado = load_or_create_config()
    assert gravado['RENEWAL_PRICE'] == '15.50'
    assert gravado['SCREEN_PRICES'] == {'2': '19.95'}
    assert gravado['SHORT_LINK_MAX_AGE_DAYS'] == 17
    assert gravado['PRORATION_MIN_CHARGE'] == 2.75
    assert gravado['WEBHOOK_AUTHORIZATION_HEADER'] == 'Bearer chave'


@pytest.fixture()
def tela(admin, navegador, monkeypatch):
    monkeypatch.setattr('app.estatisticas_disponiveis', lambda: True)
    # Cada cenário representa um navegador independente. Manter o mesmo IP
    # dentro dele, sem compartilhar a cota horária com os demais módulos.
    admin.environ_base['REMOTE_ADDR'] = f'2001:db8:104::{next(_clientes_visuais):x}'
    html = admin.get('/settings').get_data(as_text=True)
    config = admin.get(API).get_json()
    arquivos = _ficheiros_servidos(None)
    page = navegador.new_page(viewport=dict(width=390, height=820), service_workers='block')
    page.set_default_timeout(5000)
    page.set_default_navigation_timeout(15000)
    posts, erros = [], []
    page.on('pageerror', lambda e: erros.append(str(e)))

    def responder(route):
        path = urlsplit(route.request.url).path
        if path == '/settings':
            return route.fulfill(content_type='text/html', body=html)
        if arquivos.get(path):
            return route.fulfill(path=arquivos[path])
        if path == API:
            if route.request.method == 'GET':
                return route.fulfill(json=config)
            posts.append(route.request.post_data_json)
            return route.fulfill(json=dict(success=True, message='Salvo'))
        if path.startswith('/api/'):
            return route.fulfill(json=dict(success=True, libraries=['Filmes'], sources=[], backups=[], keys=[]))
        route.abort()

    page.context.route('**/*', responder)

    def abrir():
        page.goto('http://127.0.0.1/settings', wait_until='domcontentloaded')
        page.wait_for_selector('#settingsForm')

    try:
        yield page, abrir, posts
        assert not erros
    finally:
        page.close()


def test_falha_inicial_e_gravacao_parcial(tela):
    p, abrir, posts = tela
    p.route('**' + API, lambda route: route.abort(), times=1)
    p.goto('http://127.0.0.1/settings')
    p.wait_for_selector('#retry-settings')
    assert not p.is_visible('#settingsForm')
    p.click('#retry-settings')
    p.wait_for_selector('#settingsForm')
    assert p.is_disabled('#saveButton')
    p.fill('#APP_TITLE', 'Novo painel')
    p.select_option('#main-tabs-select', 'pagamentos')
    p.fill('#PRICE_SCREEN_2', '30reais')
    p.select_option('#main-tabs-select', 'geral')
    p.click('#saveButton')
    assert p.is_visible('#PRICE_SCREEN_2') and not posts
    p.fill('#PRICE_SCREEN_2', '31,50')
    p.click('#saveButton')
    p.wait_for_selector('#review-changes', state='hidden')
    assert set(posts[0]) == {'APP_TITLE', 'SCREEN_PRICES'}
    assert posts[0]['SCREEN_PRICES']['2'] == '31.50'
    assert p.locator('#saveButton svg').count() == 1


def test_altera_so_o_limite_de_titulos_em_alta(tela):
    p, abrir, posts = tela
    abrir()
    p.fill('#settings-search', 'recomendacoes em alta')
    p.press('#settings-search', 'Enter')
    p.fill('#RECOMMENDATIONS_TRENDING_LIMIT', '10')
    p.click('#saveButton')
    p.wait_for_selector('#review-changes', state='hidden')
    assert posts == [dict(RECOMMENDATIONS_TRENDING_LIMIT=10)]


def test_busca_subaba_e_preserva_edicao_durante_gravacao(tela):
    p, abrir, posts = tela
    abrir()
    p.fill('#settings-search', 'recomendacoes historico')
    p.press('#settings-search', 'Enter')
    p.fill('#RECOMMENDATIONS_HISTORY_DAYS', '45')
    p.fill('#settings-search', 'push bulk message')
    p.press('#settings-search', 'Enter')
    p.fill('#PUSH_BULK_MESSAGE_TEMPLATE', 'Aviso')
    pendentes = []
    p.route('**' + API, lambda r: pendentes.append(r), times=1)
    with p.expect_request('**' + API):
        p.click('#saveButton')
    assert pendentes[0].request.post_data_json == dict(RECOMMENDATIONS_HISTORY_DAYS=45,
                                                      PUSH_BULK_MESSAGE_TEMPLATE='Aviso')
    p.fill('#PUSH_BULK_MESSAGE_TEMPLATE', 'Outra versão')
    pendentes[0].fulfill(json=dict(success=True, message='Salvo'))
    p.wait_for_selector('#saveButton:enabled')
    p.click('#saveButton')
    p.wait_for_selector('#review-changes', state='hidden')
    assert posts == [dict(PUSH_BULK_MESSAGE_TEMPLATE='Outra versão')]


def test_abas_no_celular_e_no_computador(tela):
    p, abrir, _ = tela
    abrir()
    for width in (320, 390, 1250):
        p.set_viewport_size(dict(width=width, height=820))
        for tab in p.locator('#main-tabs button').evaluate_all('els => els.map(el => el.dataset.tab)'):
            if width < 768:
                p.select_option('#main-tabs-select', tab)
            else:
                p.click(f'#main-tabs [data-tab="{tab}"]')
            assert p.is_visible('#tab-' + tab)
            assert p.locator('#main-tab-content .tab-content:visible').count() == 1
            assert p.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert p.input_value('#main-tabs-select') == tab
            for nav in p.locator('#main-tab-content nav:visible').all():
                # Uma barra pode rolar, mas o texto não pode sair do próprio botão.
                assert nav.evaluate("""nav => {
                    const botoes = [...nav.querySelectorAll('button')];
                    return (nav.scrollWidth <= nav.clientWidth || getComputedStyle(nav).overflowX === 'auto') &&
                        botoes.every((b, i) => b.scrollWidth <= b.clientWidth && b.offsetHeight >= 44 &&
                            (!i || botoes[i - 1].getBoundingClientRect().right <= b.getBoundingClientRect().left));
                }"""), (tab, width)


def test_mensagens_salvas_separadamente_e_revisao(tela):
    p, abrir, posts = tela
    abrir()
    p.fill('#APP_TITLE', 'Meu servidor')
    p.select_option('#main-tabs-select', 'comunicacoes')
    p.fill('#WHATSAPP_BULK_MESSAGE_TEMPLATE', 'Comunicado')
    p.click('#saveBulkTemplatesButton')
    p.wait_for_selector('#saveBulkTemplatesButton:disabled')
    assert posts == [dict(WHATSAPP_BULK_MESSAGE_TEMPLATE='Comunicado')]
    p.click('#review-changes')
    p.click('#settings-results button')
    assert p.input_value('#APP_TITLE') == 'Meu servidor'
    assert p.is_visible('#APP_TITLE')
    p.fill('#APP_TITLE', 'Meu painel')
    assert not p.is_visible('#save-bar')


def test_servicos_aplicam_mudancas_sem_reiniciar(admin, monkeypatch):
    from unittest.mock import Mock
    from app.blueprints.api import system

    scheduler = Mock()
    recarregar = Mock()
    monkeypatch.setattr(system, 'scheduler', scheduler)
    monkeypatch.setattr(system.mercado_pago_manager, 'reload_credentials', recarregar)
    admin.post(API, json=dict(IMAGE_CACHE_CLEANUP_ENABLED=False))
    scheduler.reset_mock()
    resposta = admin.post(API, json=dict(IMAGE_CACHE_CLEANUP_ENABLED=True, IMAGE_CACHE_CLEANUP_TIME='03:15',
                                        MERCADOPAGO_MIN_AMOUNT='2,50'))
    assert resposta.status_code == 200
    recarregar.assert_called_once()
    assert scheduler.add_job.call_args.kwargs['id'] == 'cleanup_image_cache_job'
    assert 'minute=\'15\'' in str(scheduler.add_job.call_args.kwargs['trigger'])
    admin.post(API, json=dict(IMAGE_CACHE_CLEANUP_ENABLED=False))
    scheduler.remove_job.assert_called_once_with('cleanup_image_cache_job')


def test_falha_ao_salvar_mantem_mudancas_e_oculta_segredo_apos_sucesso(tela):
    p, abrir, posts = tela
    abrir()
    p.fill('#settings-search', 'webhook authorization')
    p.press('#settings-search', 'Enter')
    campo = '#WEBHOOK_AUTHORIZATION_HEADER'
    assert p.input_value(campo) == '*' * 12
    p.fill(campo, 'Bearer novo')
    p.route('**' + API, lambda r: r.fulfill(status=500, json=dict(success=False, message='Falha ao salvar')), times=1)
    with p.expect_response('**' + API):
        p.click('#saveButton')
    p.wait_for_selector('#saveButton:enabled')
    assert p.input_value(campo) == 'Bearer novo'
    p.click('#saveButton')
    p.wait_for_selector('#save-bar', state='hidden')
    assert posts == [dict(WEBHOOK_AUTHORIZATION_HEADER='Bearer novo')]
    assert p.input_value(campo) == '*' * 11


def test_editor_de_xp_nao_descarta_niveis_repetidos(tela):
    p, abrir, posts = tela
    abrir()
    p.select_option('#main-tabs-select', 'gamificacao')
    p.click('[data-subtab="xp"]')
    p.click('#xp-permanent > summary')
    p.click('#xp-level-add-btn')
    ultimo = p.locator('.xp-level-row [data-role="threshold"]').last
    sugerido = ultimo.input_value()
    ultimo.fill('0')
    p.click('#saveButton')
    assert not posts
    assert ultimo.evaluate('el => !el.validity.valid')
    ultimo.fill(sugerido)
    p.click('#saveButton')
    p.wait_for_selector('#save-bar', state='hidden')
    assert posts[0]['XP_LEVEL_TABLE'][-1]['threshold'] == int(sugerido)


def test_servidor_plex_so_muda_ao_confirmar(tela, admin):
    p, abrir, posts = tela
    assert 'from_settings=true' in admin.get('/auth/plex/redirect-to-auth?from_settings=true').get_data(as_text=True)
    p.context.route('**/redirect-to-auth?from_settings=true', lambda r: r.fulfill(content_type='text/html', body='Plex'))
    p.route('**/check-pin/cliente/123', lambda r: r.fulfill(json=dict(success=True, action='login')))
    p.route('**/setup/servers?*', lambda r: r.fulfill(json=dict(success=True, token='token-simulado', servers=[
        dict(name='Filmes', connections=[dict(local=True, uri='http://servidor.test')])])))
    abrir()
    p.fill('#APP_TITLE', 'Outro nome')
    p.select_option('#main-tabs-select', 'conexoes')
    with p.expect_popup() as popup:
        p.click('#reauth-plex-button')
    popup.value.evaluate("opener.postMessage({type:'plexAuthPin', client_id:'cliente', pin_id:123}, location.origin)")
    p.wait_for_selector('#confirm-server-selection')
    p.click('#saveButton')
    p.wait_for_selector('#save-bar', state='hidden')
    assert posts == [dict(APP_TITLE='Outro nome')]
    p.click('#confirm-server-selection')
    p.wait_for_selector('#server-selection-container', state='hidden')
    assert posts[-1] == dict(plex_url='http://servidor.test', plex_token='token-simulado')


def test_cabecalho_responsivo_e_busca_em_portugues(tela):
    p, abrir, _ = tela
    abrir()
    for width in (768, 1024, 1250, 1280):
        p.set_viewport_size(dict(width=width, height=820))
        assert p.evaluate("""() => {
            const header = document.querySelector('body > header');
            const logo = header.querySelector('a');
            const nav = header.querySelector('nav');
            const mobile = !!document.getElementById('mobile-menu-button').offsetWidth;
            return mobile !== !!nav.offsetWidth && (mobile ||
                logo.getBoundingClientRect().right <= nav.getBoundingClientRect().left);
        }""")
    p.fill('#settings-search', 'ativar seerr')
    p.press('#settings-search', 'Enter')
    assert p.evaluate('document.activeElement.id') == 'OVERSEERR_ENABLED'


def test_subabas_de_notificacoes_sem_sobreposicao(tela):
    p, abrir, _ = tela
    abrir()
    p.select_option('#main-tabs-select', 'notificacoes')
    canais = p.locator('#notification-tabs')
    mensagens = p.locator('#notification-tab-content nav:visible')
    cabe_na_linha = """nav => nav.scrollWidth <= nav.clientWidth &&
        [...nav.children].every(b => b.scrollWidth <= b.clientWidth &&
            b.offsetTop === nav.firstElementChild.offsetTop && b.offsetHeight >= 44)"""
    for largura in (320, 375, 390, 640, 768, 1280):
        p.set_viewport_size(dict(width=largura, height=820))
        assert mensagens.evaluate(cabe_na_linha)
        assert canais.locator('button').count() == 5
        assert canais.locator('button').evaluate_all("""botoes => botoes.every(b =>
            b.querySelector('svg').getBoundingClientRect().width >= 16 &&
            b.querySelector('span').offsetWidth > 1 && b.scrollWidth <= b.clientWidth)""")

    p.set_viewport_size(dict(width=320, height=820))
    for canal in ('telegram', 'discord', 'webhook', 'whatsapp', 'push'):
        botao = canais.locator(f'[data-subtab="{canal}"]')
        assert botao.get_attribute('title') == botao.inner_text().strip()
        botao.click()
        assert botao.get_attribute('aria-pressed') == 'true'
        assert botao.evaluate("""b => {
            const barra = b.parentElement.getBoundingClientRect();
            const area = b.getBoundingClientRect();
            return area.left >= barra.left - 1 && area.right <= barra.right + 1;
        }""")
        assert p.is_visible(f'#subtab-{canal}')
        if canal != 'webhook':
            assert mensagens.evaluate(cabe_na_linha)
            for opcao in mensagens.locator('button').all():
                opcao.click()
                assert opcao.get_attribute('aria-pressed') == 'true'
                painel = opcao.get_attribute('data-msg-tab')
                assert p.is_visible(f'#subtab-{canal} [data-msg-panel="{painel}"]')


def test_busca_abre_mensagem_no_fim_do_autoatendimento(tela):
    p, abrir, _ = tela
    abrir()
    p.select_option('#main-tabs-select', 'notificacoes')
    p.click('[data-subtab="whatsapp"]')
    p.click('nav[data-msg-group="whatsapp"] [data-msg-tab="auto"]')
    p.fill('#settings-search', 'Falha na consulta de pedidos WhatsApp')
    p.press('#settings-search', 'Enter')
    campo = p.locator('#whatsapp-msg-falha')
    assert campo.evaluate('el => el === document.activeElement && el.closest("details").open')
    assert campo.evaluate('el => el.getBoundingClientRect().top >= 0 && el.getBoundingClientRect().bottom <= innerHeight')


@pytest.mark.parametrize('largura', [390, 1440])
def test_busca_boletim_abre_tarefa_e_foca_o_campo_sem_alterar_opcoes(tela, largura):
    p, abrir, posts = tela
    p.set_viewport_size(dict(width=largura, height=820))
    abrir()
    for busca, campo in [
        ('boletim', 'WEEKLY_ENABLED'),
        ('Boletim semanal horario', 'WEEKLY_TIME'),
        ('boletim grupos whatsapp', 'WEEKLY_WHATSAPP_GROUPS'),
        ('boletim teste', 'boletim-telefone'),
        ('boletim telegram', 'WEEKLY_TELEGRAM_CHATS'),
    ]:
        p.fill('#settings-search', busca)
        assert 'Tarefas Agendadas › Boletim semanal' in p.inner_text('#settings-results')
        p.press('#settings-search', 'Enter')
        assert p.is_visible('#tab-tarefas')
        assert p.locator('#' + campo).evaluate('el => el === document.activeElement')
    assert not p.is_checked('#WEEKLY_ENABLED')
    assert p.is_disabled('#saveButton') and not posts


def test_boletim_semanal_na_aba_de_tarefas(tela):
    p, abrir, posts = tela
    opcoes = [dict(id='a' * 64, nome='Filmes'), dict(id='b' * 64, nome='Restrita <i>2</i>')]
    p.route('**/boletim/bibliotecas', lambda r: r.fulfill(json=dict(bibliotecas=opcoes)))
    abrir()
    p.select_option('#main-tabs-select', 'tarefas')
    assert not p.is_checked('#WEEKLY_ENABLED')
    assert p.input_value('#WEEKLY_TIME') == '18:00'
    assert p.locator('a[href="/api/system/settings/boletim.jpg"]').is_visible()
    p.wait_for_selector('#boletim-bibliotecas input')
    assert not p.locator('#boletim-bibliotecas input:checked, #boletim-bibliotecas i').count()
    p.locator('#boletim-bibliotecas input').first.check()
    assert p.input_value('#WEEKLY_MIN_VIEWERS') == '3'
    p.fill('#WEEKLY_MIN_VIEWERS', '5')
    p.check('#WEEKLY_ENABLED')
    p.check('#WEEKLY_DISCORD')
    p.fill('#WEEKLY_TIME', '17:45')
    p.fill('#WEEKLY_TELEGRAM_CHATS', '@canal')
    p.click('#saveButton')
    p.wait_for_selector('#review-changes', state='hidden')
    assert posts == [dict(WEEKLY_ENABLED=True, WEEKLY_DISCORD=True, WEEKLY_TIME='17:45',
                          WEEKLY_LIBRARIES='a' * 64, WEEKLY_MIN_VIEWERS=5, WEEKLY_TELEGRAM_CHATS='@canal')]


def test_destinos_whatsapp_do_boletim(tela, admin):
    p, abrir, posts = tela
    config = admin.get(API).get_json()
    config.update(WHATSAPP_ENABLED=True, WEEKLY_WHATSAPP_GROUPS='123@g.us, 654@newsletter')
    p.route('**' + API, lambda route: route.fulfill(json=config), times=1)
    grupos = [dict(id='123@g.us', nome='Assinantes'), dict(id='456@g.us', nome='VIP <b>2</b>')]
    p.route('**' + API + '/boletim/grupos', lambda route: route.fulfill(json=dict(grupos=grupos)))
    testes = []

    def testar(route):
        testes.append(route.request.post_data_json)
        route.fulfill(json=dict(success=True, message='Teste entregue'))

    p.route('**' + API + '/boletim/teste', testar)
    abrir()
    p.select_option('#main-tabs-select', 'tarefas')
    p.wait_for_selector('#boletim-grupos input[value="456@g.us"]')
    assert p.is_checked('#boletim-grupos input[value="123@g.us"]')
    assert not p.is_checked('#WEEKLY_WHATSAPP_PRIVATE')
    assert not p.locator('#boletim-grupos b').count()
    assert 'VIP <b>2</b>' in p.inner_text('#boletim-grupos')
    p.uncheck('#boletim-grupos input[value="123@g.us"]')
    p.check('#boletim-grupos input[value="456@g.us"]')
    p.check('#WEEKLY_WHATSAPP_PRIVATE')
    p.fill('#boletim-telefone', '11999999999')
    p.click('#boletim-teste')
    p.wait_for_selector('#boletim-teste:enabled')
    assert testes == [dict(telefone='11999999999')] and not posts
    p.route('**' + API + '/boletim/grupos', lambda route: route.fulfill(status=502, json=dict(message='Sem conexão')))
    p.click('#boletim-atualizar')
    p.wait_for_selector('#boletim-estado:text("Sem conexão")')
    assert p.is_checked('#boletim-grupos input[value="456@g.us"]')
    p.click('#saveButton')
    p.wait_for_selector('#review-changes', state='hidden')
    assert posts == [dict(WEEKLY_WHATSAPP_GROUPS='654@newsletter, 456@g.us', WEEKLY_WHATSAPP_PRIVATE=True)]
