"""Dashboard renderizado pelo Flask com relógio e rede controlados."""
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
from flask import render_template
from flask_babel import force_locale

from app.models import User
from tests.layout_dashboard import salvar_falha, validar_layout, verificar_larguras
from tests.test_campanhas import API, GUID
from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_campos_condicionais import navegador  # noqa: F401


# Somente os casos que avançam ou pausam o tempo substituem requestAnimationFrame.
com_relogio = pytest.mark.parametrize('painel', [dict(relogio=True)], indirect=True, ids=['relogio'])
EMAIL = 'usuario.' + 'x' * 52 + '@example.invalid'
MENSAGEM = 'Manutencao' * 40


@pytest.fixture
def painel(app, navegador, request):
    opcoes = getattr(request, 'param', {})
    idioma = opcoes.get('idioma', 'pt_BR')
    longos = opcoes.get('textos_longos', False)
    admin = User(id='1', username=EMAIL if longos else 'admin', role='admin')
    with app.test_request_context('/'), force_locale(idioma), patch('flask_login.utils._get_user', lambda: admin):
        pagina = render_template('index.html')
    arquivos = _ficheiros_servidos(None)
    p = navegador.new_page(locale=idioma.replace('_', '-'), service_workers='block',
                           viewport=opcoes.get('viewport'), color_scheme=opcoes.get('tema', 'light'),
                           reduced_motion=opcoes.get('movimento', 'reduce'))
    p.set_default_timeout(5000)
    if opcoes.get('relogio'):
        p.clock.install()
    erros, envios, consultas = [], [], []
    p.on('pageerror', lambda e: erros.append(str(e)))
    totais = dict(selected=2, eligible=2, ignored=0, processed=1, accepted=1, failed=0, partial=0, unknown=0,
                  channels=dict(telegram=dict(total=2, accepted=1, failed=0, unknown=0)))
    andamento = dict(success=True, task_id='campanha-01', status='running', totals=totais, current=1, total=2,
                     message='Olá {name}', audience='specific', created='2026-01-01T12:00:00Z', channels=['telegram'])

    diarios, historicos, testes, catalogos = [], [], [], []
    from app.services.campanhas.privacidade import catalogo_variaveis
    with app.test_request_context('/'):
        placeholders = catalogo_variaveis()

    usuarios = [dict(id=2, username='Ana', channels=['telegram']),
                dict(id=GUID, username='Bruno <img>', channels=['telegram'])]
    webhook = 'Endereço do webhook inválido'
    resumo, sessoes = {}, []
    if longos:
        usuarios.extend(dict(id=i, username='Pessoa' * 16 + str(i), email=EMAIL, channels=['telegram'])
                        for i in range(3, 15))
        webhook += ' ' + 'ERRO' * 35
        resumo = dict(active_users=26, blocked_users=8, total_users=34, upcoming_renewals=6,
                      monthly_revenue=249.50, daily_revenue={1: 40, 6: 100, 15: 50, 21: 59.50})
        sessoes = [dict(session_key='s1', state='paused', user=EMAIL, title='Filme' * 24,
                        player='TV', platform='Android', duration=120000, viewOffset=30000)]

    def responder(route):
        path = urlsplit(route.request.url).path
        if path == '/':
            return route.fulfill(content_type='text/html', body=pagina)
        if path.endswith('socket.io.min.js'):
            return route.fulfill(content_type='text/javascript', body="""
                window.io = function(ns) {
                    const socket = {connected:true, on(k,fn){this[k]=fn}, off(){}, emit(k,d){this.last=d}};
                    if (ns==='/dashboard') window.painel=socket;
                    return socket;
                };
            """)
        if arquivos.get(path):
            return route.fulfill(path=arquivos[path])
        if path == API + '/contacts':
            catalogos.append(1)
            return route.fulfill(json=dict(success=True, channels=dict(telegram=None, push=None, whatsapp=None,
                discord='Desativado nas configurações' if len(catalogos) == 1 else None, webhook=webhook),
                placeholders=placeholders, push=dict(users=2, devices=3), variables=['name', 'price'], users=usuarios))
        if path == API + '/test/channels':
            return route.fulfill(json=dict(success=True, channels=dict(telegram=None, discord=None,
                whatsapp=None, webhook='Indisponível', push=None), devices=[dict(id=7, label='Chrome')],
                destinations=dict(telegram='••••12', discord='Compartilhado')))
        if path == API + '/test':
            testes.append(route.request.post_data_json)
            return route.fulfill(json=dict(success=True, task_id='admin-02'))
        if path == API + '/admin-02':
            parcial = dict(totais, eligible=1, processed=1, partial=1, accepted=0,
                channels=dict(telegram=dict(total=1, accepted=1), discord=dict(total=1, failed=1)))
            return route.fulfill(json=dict(andamento, task_id='admin-02', audience='test', status='partial',
                                            current=1, total=1, totals=parcial))
        if path == API + '/preview':
            if route.request.post_data_json.get('parent_id'):
                plano = dict(selected=2, eligible=1, ignored=1, no_contact=0, changed=1,
                             changed_channels={'telegram':1}, channels={'telegram':{'total':1}})
                return route.fulfill(json=dict(success=True, audience='specific', confirmation='revisar',
                    totals=plano, warnings=[], review=True, samples=dict(telegram='Aviso')))
            if 'push' in route.request.post_data_json.get('channels', []):
                plano = dict(selected=2, eligible=2, ignored=0, no_contact=0, missing=1,
                             affected={'days_left':1}, incompatible={'telegram':1},
                             channels={'telegram':{'total':1}, 'push':{'total':2}, 'whatsapp':{'total':2}})
                return route.fulfill(json=dict(success=True, audience='active', confirmation='revisar',
                    totals=plano, warnings=['days_left'], review=True, push_summary=True,
                    characters=47, estimated_seconds=2, telegram_parts=1, samples=dict(
                        telegram=MENSAGEM if longos else '<b>Aviso</b> Olá Ana, a manutenção de hoje começa às 22h. Faltam 7 dias para renovar.',
                        push=dict(title='Aviso do servidor', body='Acesse sua conta para consultar seus dados.'),
                        whatsapp='Olá Ana, a manutenção de hoje começa às 22h.')))
            if route.request.post_data_json.get('test'):
                return route.fulfill(json=dict(success=True, audience='test', confirmation='teste', destinations=dict(telegram='••••12'),
                    totals=totais, warnings=[], samples=dict(telegram='Teste de exemplo')))
            return route.fulfill(json=dict(success=True, audience='specific', confirmation='assinatura',
                telegram_parts=1, characters=47, estimated_seconds=1,
                totals=totais, warnings=[], samples=dict(telegram='<b>Aviso</b> Olá Aline &lt;img src=x&gt;')))
        if path == API and route.request.method == 'POST':
            envios.append(route.request.post_data_json)
            if len(envios) == 1:
                return route.fulfill(status=503, json=dict(message='Erro de conexão'))
            return route.fulfill(json=dict(success=True, task_id='campanha-01'))
        if path == API:
            historicos.append(route.request.url)
            pagina_atual = 2 if 'page=2' in route.request.url else 1
            return route.fulfill(json=dict(page=pagina_atual, more=pagina_atual == 1, items=[andamento]))
        if path == API + '/campanha-01/deliveries':
            diarios.append(route.request.url)
            return route.fulfill(json=dict(success=True, counts={'accepted':1,'waiting':1}, more=False, page=1, total=2, pages=1,
                items=[dict(username='Ana',channel='telegram',status='accepted',attempts=1,attempted=andamento['created']),
                       dict(username='Bruno <img>',channel='telegram',status='waiting',attempts=1,
                            attempted=andamento['created'],reason='backoff')]))
        if path == API + '/campanha-01/cancel':
            assert route.request.post_data_json == dict(confirm=True)
            andamento.update(status='cancelled')
            return route.fulfill(json=dict(success=True))
        if path == API + '/campanha-01':
            consultas.append(1)
            return route.fulfill(json=andamento)
        if path.startswith('/api/'):
            return route.fulfill(json=dict(success=True, summary=resumo, sessions=sessoes, logs=[], health={}, notifications=[]))
        route.abort()

    p.context.route('**/*', responder)
    p.goto('http://127.0.0.1/', wait_until='domcontentloaded')
    p.wait_for_selector('#send-bulk-notification-btn:enabled')
    p.fill('#bulk_message', 'Olá {name}, a manutenção de hoje começa às 22h.')
    pasta = os.getenv('PAINEL_TRACES')
    if pasta:
        # Durante saltos do relógio, grave as ações e tire as capturas apenas na falha.
        p.context.tracing.start(screenshots=not opcoes.get('relogio'), snapshots=False, sources=False)
    dados = SimpleNamespace(p=p, etapa='campanha', opcoes=opcoes, andamento=andamento, totais=totais,
                            historicos=historicos, testes=testes, envios=envios, diarios=diarios, consultas=consultas)
    yield dados
    try:
        if pasta and not p.is_closed():
            if erros or getattr(request.node, 'teste_falhou', False):
                salvar_falha(dados, request.node.name, pasta)
            else:
                p.context.tracing.stop()
    finally:
        p.close()
    assert not erros


def test_card_historico_e_previa_responsivos(painel):
    p, historicos = painel.p, painel.historicos
    assert not historicos and not p.is_visible('#bulk-options')
    assert p.locator('#bulk-options').evaluate('e => e.inert')
    assert p.inner_text('#bulk-channel-count').startswith('3 ')
    assert p.evaluate("Array.from(document.querySelectorAll('[id]'), e=>e.id).every((id,i,a)=>a.indexOf(id)===i)")
    for largura in [360, 390, 768, 1024, 1440, 1920]:
        p.set_viewport_size(dict(width=largura, height=1260))
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", largura in (390, 1024))
        for seletor in ('#bulk-card', '#bulk-history'):
            painel.etapa = seletor[1:]
            if seletor == '#bulk-history':
                p.click('#bulk-open-history')
                p.wait_for_selector('#bulk-results button')
            validar_layout(painel, painel.etapa, seletor)
            assert p.locator('[role=dialog]:visible').count() <= 1
            area = p.locator(seletor)
            assert area.evaluate('e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth')
            if os.getenv('BULK_CAPTURES'):
                area.evaluate("e => e.scrollIntoView({block:'center',behavior:'instant'})")
                if seletor == '#bulk-history':
                    area = p.locator('#bulk-dialog .modal-content')
                area.screenshot(path=Path(os.environ['BULK_CAPTURES']) / f'{seletor[1:]}-{largura}.png')
        p.keyboard.press('Escape')
        assert p.evaluate('document.activeElement.id') == 'bulk-open-history'
        validar_layout(painel, 'fechado', '#bulk-card')
    p.click('#send-bulk-notification-btn')
    p.wait_for_selector('#bulk-dialog button:has-text("Confirmar apenas")')
    assert 'days_left' in p.inner_text('#bulk-dialog')
    assert 'tela bloqueada' in p.inner_text('#bulk-dialog')
    assert p.locator('#bulk-dialog .bulk-metrics dd').all_text_contents() == ['2', '2', '0', '1', '5']
    for largura in [360, 390, 768, 1024, 1440, 1920]:
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", largura in (390, 1024))
        p.set_viewport_size(dict(width=largura, height=1400))
        validar_layout(painel, 'previa', '#bulk-dialog .modal-content', '#bulk-dialog .modal-body')
        modal = p.locator('#bulk-dialog .modal-content')
        assert modal.evaluate('e => e.scrollWidth <= e.clientWidth + 1')
        if os.getenv('BULK_CAPTURES'):
            modal.screenshot(path=Path(os.environ['BULK_CAPTURES']) / f'privacidade-{largura}.png')
    p.set_viewport_size(dict(width=360, height=360))
    validar_layout(painel, 'previa-baixa', '#bulk-dialog .modal-content')
    assert p.locator('#bulk-dialog .modal-body').evaluate('e => e.clientHeight > 0 && e.scrollHeight > e.clientHeight')
    assert p.locator('#bulk-dialog button.bg-blue-600').evaluate('e => e.getBoundingClientRect().bottom <= innerHeight')
    p.keyboard.press('Escape')


@com_relogio
def test_placeholders_e_atualizacao_dos_canais(painel):
    p, envios = painel.p, painel.envios
    p.set_viewport_size(dict(width=360, height=800))
    assert p.inner_text('#bulk-length').endswith('/ 8000')
    p.click('#bulk-test')
    p.wait_for_selector('#bulk-dialog input[value=telegram]')
    assert p.is_disabled('#bulk-dialog button.bg-blue-600')
    p.check('#bulk-dialog input[value=telegram]')
    if os.getenv('BULK_CAPTURES'):
        p.locator('#bulk-dialog .modal-content').screenshot(path=Path(os.environ['BULK_CAPTURES']) / 'teste-360.png')
    p.click('#bulk-dialog button.bg-blue-600')
    p.wait_for_selector('#bulk-dialog button:text("Confirmar teste")')
    assert '••••12' in p.inner_text('#bulk-dialog')
    p.keyboard.press('Escape')
    assert not envios
    original = p.input_value('#bulk_message')
    p.set_viewport_size(dict(width=360, height=960))
    p.locator('#bulk_message').evaluate('e=>e.setSelectionRange(4,10)')
    p.click('#bulk-placeholders')
    if os.getenv('BULK_CAPTURES'):
        p.locator('#bulk-dialog .modal-content').screenshot(path=Path(os.environ['BULK_CAPTURES']) / 'placeholders-360.png')
    p.fill('#bulk-dialog input', 'username')
    assert p.locator('#bulk-dialog code').all_text_contents() == ['{username}']
    p.click('#bulk-dialog button:text("Inserir")')
    assert p.input_value('#bulk_message') == original[:4] + '{username}' + original[10:]
    assert p.evaluate('document.activeElement.selectionStart') == 14
    p.fill('#bulk_message', 'x' * 7999)
    p.click('#bulk-placeholders')
    p.locator('#bulk-dialog button:text("Inserir")').first.click()
    assert p.is_visible('#bulk-dialog') and len(p.input_value('#bulk_message')) == 7999
    p.keyboard.press('Escape')
    p.fill('#bulk_message', original)
    p.focus('#bulk-toggle')
    p.keyboard.press('Space')
    assert p.locator('#bulk-options').evaluate("e=>getComputedStyle(e).transitionDuration") == '0s'
    if os.getenv('BULK_CAPTURES'):
        p.clock.fast_forward(4500)
        p.set_viewport_size(dict(width=360, height=1500))
        p.locator('#bulk-card').evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
        p.locator('#bulk-card').screenshot(path=Path(os.environ['BULK_CAPTURES']) / 'canais-360.png')
    p.set_viewport_size(dict(width=360, height=800))
    p.uncheck('#bulk-channels [value="push"]')
    p.uncheck('#bulk-channels [value="whatsapp"]')
    p.click('#bulk-reload')
    p.wait_for_selector('#bulk-reload:enabled')
    assert p.input_value('#bulk_message') == original
    assert p.is_enabled('#bulk-channels [value=discord]') and not p.is_checked('#bulk-channels [value=discord]')
    p.click('#bulk-toggle')
    assert not p.is_visible('#bulk-options')
    assert p.inner_text('#bulk-summary') == 'Telegram'


@com_relogio
def test_selecao_previa_progresso_e_reconexao(painel):
    p, envios, totais = painel.p, painel.envios, painel.totais
    andamento, consultas = painel.andamento, painel.consultas
    p.set_viewport_size(dict(width=360, height=800))
    p.click('#bulk-toggle')
    p.uncheck('#bulk-channels [value=push]')
    p.uncheck('#bulk-channels [value=whatsapp]')
    p.check('#target_specific')
    p.click('#open-user-selection-modal-btn')
    assert p.evaluate("document.activeElement.id") == 'bulk-notify-search-input'
    p.keyboard.press('Escape')
    assert p.is_checked('#target_specific')
    p.click('#open-user-selection-modal-btn')
    p.click('#bulk-notify-select-all')
    p.fill('#bulk-notify-search-input', 'ana')
    p.click('#bulk-notify-deselect-all')
    assert p.inner_text('#bulk-notify-selected-count').startswith('1 ')
    p.fill('#bulk-notify-search-input', '')
    p.click('#bulk-notify-confirm')
    p.click('#open-user-selection-modal-btn')
    assert p.is_checked(f'#bulk-notify-selection-list input[value="{GUID}"]')
    assert not p.locator('#bulk-notify-selection-list img').count()
    p.check('#bulk-notify-selection-list input[value="2"]')
    p.click('#bulk-notify-confirm')
    for tentativa in range(2):
        p.click('#send-bulk-notification-btn')
        p.wait_for_selector('#bulk-dialog:not(.hidden)')
        assert not p.locator('#bulk-dialog img').count()
        assert p.inner_text('#bulk-dialog b') == 'Aviso'
        assert p.locator('#bulk-dialog .modal-content').evaluate('e => e.scrollWidth <= e.clientWidth')
        if os.getenv('BULK_CAPTURES') and not tentativa:
            p.locator('#bulk-dialog .modal-content').screenshot(
                path=Path(os.environ['BULK_CAPTURES']) / 'previa-360.png')
        p.click('#bulk-dialog button.bg-blue-600')
        if not tentativa:
            p.wait_for_selector('#send-bulk-notification-btn:enabled')
            assert p.input_value('#bulk_message').startswith('Olá')
    p.wait_for_selector('#bulk-progress-text:text("1/2")')
    validar_layout(painel, 'progresso', '#bulk-card', '#bulk-progress-container', '#bulk-progress-bar', '#bulk-stop')
    assert envios[0] == envios[1] and envios[1]['channels'] == ['telegram']
    assert set(envios[0]['user_ids']) == {GUID, '2'}
    p.evaluate("painel.bulk_notification_end({task_id:'outra', status:'completed'})")
    totais['waiting'] = dict(telegram=dict(count=1, until='2099-01-01T00:00:00Z'))
    p.evaluate("painel.connected=false; painel.disconnect()")
    p.wait_for_selector('#bulk-wait:has-text("Adiadas")')
    p.clock.fast_forward(65000)
    assert '1/2' in p.inner_text('#bulk-progress-text')
    p.evaluate('painel.connected=true; painel.connect()')
    assert p.evaluate('painel.last.task_id') == andamento['task_id']
    p.reload(wait_until='domcontentloaded')
    p.wait_for_selector('#bulk-progress-text:text("1/2")')
    # Congele o relógio após a recarga. Assim nem o tempo da rede simulada
    # nem o custo das asserções altera o instante em que o timer vence.
    p.clock.pause_at(datetime.fromtimestamp(p.evaluate('Date.now()') / 1000 + 1, timezone.utc))
    andamento.update(status='completed', current=2)
    p.evaluate('painel.bulk_notification_end({task_id:"campanha-01",status:"completed"})')
    p.wait_for_selector('#bulk-progress-text:text("2/2")')
    assert not p.is_visible('#bulk-stop') and p.is_disabled('#bulk-stop')
    assert p.locator('#bulk-stop').evaluate('e => getComputedStyle(e).display') == 'none'
    assert not p.evaluate("sessionStorage.getItem('painel.bulk.task')")
    antes = len(consultas)
    p.evaluate('painel.bulk_notification_end({task_id:"campanha-01",status:"completed"})')
    p.fill('#bulk_message', 'Próximo aviso')
    p.clock.run_for(4999)
    assert p.is_visible('#bulk-progress-container')
    p.clock.run_for(1)
    assert not p.is_visible('#bulk-progress-container')
    assert p.input_value('#bulk_message') == 'Próximo aviso'
    p.clock.fast_forward(61000)
    assert len(consultas) == antes
    assert len(envios) == 2


def test_historico_diario_cancelamento_e_reenvio(painel):
    p, andamento = painel.p, painel.andamento
    diarios, historicos = painel.diarios, painel.historicos
    p.set_viewport_size(dict(width=360, height=800))
    p.click('#bulk-open-history')
    p.fill('#bulk-filter input[name=q]', 'Ana')
    p.click('#bulk-filter button')
    p.click('#bulk-next')
    p.wait_for_selector('#bulk-page:text("2")')
    p.click('#bulk-results button')
    p.click('#bulk-dialog button:text("Histórico de envios")')
    p.wait_for_selector('#bulk-page:text("2")')
    assert p.input_value('#bulk-filter input[name=q]') == 'Ana'
    assert 'page=2' in historicos[-1] and 'q=Ana' in historicos[-1]
    p.click('#bulk-results button')
    assert not diarios
    p.click('#bulk-dialog details summary')
    p.wait_for_selector('#bulk-dialog details strong')
    assert len(diarios) == 1 and not p.locator('#bulk-dialog img').count()
    for largura in (360, 390, 768, 1024, 1440, 1920):
        p.set_viewport_size(dict(width=largura, height=980))
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", largura in (390, 1024))
        validar_layout(painel, 'diario', '#bulk-dialog .modal-content', '#bulk-dialog .modal-body')
        modal = p.locator('#bulk-dialog .modal-content')
        assert modal.evaluate('e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth')
        if os.getenv('BULK_CAPTURES'):
            p.locator('#bulk-dialog details').screenshot(
                path=Path(os.environ['BULK_CAPTURES']) / f'diario-{largura}.png')
    assert 'Página 1 / 1' in p.inner_text('#bulk-dialog')
    p.click('#bulk-dialog button:has-text("Aceitos")')
    p.wait_for_selector('#bulk-dialog [aria-pressed=true]')
    assert 'status=accepted' in diarios[-1]
    p.click('#bulk-dialog button:text("Limpar filtros")')
    p.wait_for_selector('#bulk-dialog details strong')
    assert p.input_value('#bulk-dialog select[name=status]') == ''
    assert p.evaluate("document.activeElement.name") == 'q'
    p.fill('#bulk-dialog input[name=q]', 'Ana')
    p.select_option('#bulk-dialog select[name=status]', 'accepted')
    p.click('#bulk-dialog button:text("Filtrar")')
    p.wait_for_selector('#bulk-dialog details strong')
    assert 'q=Ana' in diarios[-1] and 'status=accepted' in diarios[-1]
    p.click('#bulk-dialog button.bg-rose-600')
    assert andamento['status'] == 'running'
    p.click('#bulk-dialog button.bg-rose-600')
    p.wait_for_selector('#bulk-results .xp-badge:text("Cancelada")')
    andamento.update(retry_count=2)
    p.click('#bulk-results button')
    p.click('#bulk-dialog button:has-text("Reenviar falhas")')
    p.wait_for_selector('#bulk-dialog .bulk-metrics')
    assert 'Destinos alterados' in p.inner_text('#bulk-dialog')
    assert 'crie outra campanha' in p.inner_text('#bulk-dialog')
    assert p.locator('#bulk-dialog button:has-text("Confirmar apenas")').count() == 1
    p.keyboard.press('Escape')
    assert not painel.envios


@com_relogio
def test_estados_terminais_consulta_atrasada_e_novo_acompanhamento(painel):
    p, andamento = painel.p, painel.andamento
    # A resposta de uma consulta anterior chega depois de outro evento.
    p.evaluate("""() => {
        const original = window.fetch;
        window.fetch = (url, opts) => {
            if (window.atrasar && String(url).endsWith('/campanha-01')) {
                window.atrasar = false;
                return new Promise(resolve => window.liberar = () => resolve(new Response(JSON.stringify({
                    task_id:'campanha-01', status:'running', current:0, total:1, totals:{}
                }))));
            }
            return original(url, opts);
        };
        window.toasts = [];
        new MutationObserver(() => toasts.push(document.querySelector('#toast').textContent))
            .observe(document.querySelector('#toast'), {childList:true});
    }""")

    def acompanhar():
        andamento.update(status='pending', current=1, total=1, retry_count=0)
        p.click('#bulk-open-history')
        p.click('#bulk-results button')
        p.click('#bulk-dialog button:text("Acompanhar")')
        p.wait_for_selector('#bulk-progress-text:has-text("Na fila")')
        assert not p.is_visible('#bulk-dialog') and p.is_visible('#bulk-stop')
        assert p.inner_text('#bulk-progress-percent') == '100%'

    def encerrar(status, texto):
        andamento.update(status=status)
        p.evaluate("""estado => {
            const evento = {task_id:'campanha-01', status:estado};
            painel.bulk_notification_end(evento);
            painel.bulk_notification_end(evento);
        }""", status)
        p.wait_for_selector(f'#bulk-progress-text:has-text("{texto}")')
        assert p.is_disabled('#bulk-stop') and not p.is_visible('#bulk-stop')
        assert p.locator('#bulk-stop').evaluate('e => getComputedStyle(e).display') == 'none'

    acompanhar()
    p.evaluate('window.atrasar=true; painel.connect()')
    p.wait_for_function('!!window.liberar')
    encerrar('completed', 'Concluída')
    p.evaluate('liberar()')
    assert '1/1' in p.inner_text('#bulk-progress-text')
    assert p.evaluate("toasts.filter(t=>t==='Concluída').length") == 1
    if os.getenv('BULK_CAPTURES'):
        p.set_viewport_size(dict(width=1440, height=1300))
        p.locator('#bulk-card').evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
        p.locator('#bulk-card').screenshot(path=Path(os.environ['BULK_CAPTURES']) / 'concluida-1440.png')
    # Um novo acompanhamento invalida o timer de recolhimento.
    acompanhar()
    p.clock.fast_forward(6000)
    assert p.is_visible('#bulk-stop')
    for status, texto in [('failed', 'Falhou'), ('cancelled', 'Cancelada'),
                          ('interrupted', 'Interrompida'), ('partial', 'Parcial')]:
        if status != 'failed':
            acompanhar()
        encerrar(status, texto)
        p.clock.fast_forward(6000)
        assert p.is_visible('#bulk-details') and p.is_visible('#bulk-dismiss')
        p.click('#bulk-dismiss')
        assert not p.is_visible('#bulk-progress-container')


@com_relogio
def test_teste_multicanal_com_confirmacao_e_resultado_parcial(painel):
    p, testes = painel.p, painel.testes
    p.fill('#bulk_message', 'Mensagem de teste')
    p.click('#bulk-test')
    p.check('#bulk-dialog input[value=telegram]')
    p.check('#bulk-dialog input[value=discord]')
    p.click('#bulk-dialog button.bg-blue-600')
    p.wait_for_selector('#bulk-dialog button:text("Confirmar teste")')
    assert p.is_disabled('#bulk-dialog button.bg-blue-600')
    p.check('#bulk-dialog input[type=checkbox]')
    p.click('#bulk-dialog button.bg-blue-600')
    p.wait_for_selector('#bulk-test-results:has-text("Aceito pelo provedor")')
    validar_layout(painel, 'resultado-parcial', '#bulk-progress-container', '#bulk-test-results', '#bulk-actions')
    assert 'Discord — Falhou' in p.inner_text('#bulk-test-results')
    assert 'Parcial' in p.inner_text('#bulk-progress-text')
    assert len(testes) == 1 and testes[0]['channels'] == ['telegram', 'discord']
    assert testes[0]['confirm_shared'] is True
    assert 'user_ids' not in testes[0] and 'target_audience' not in testes[0]
    assert p.input_value('#bulk_message') == 'Mensagem de teste'
    if os.getenv('BULK_CAPTURES'):
        p.clock.fast_forward(5000)
        p.set_viewport_size(dict(width=390, height=1500))
        p.evaluate("document.documentElement.classList.add('dark')")
        p.locator('#bulk-card').evaluate("e=>e.scrollIntoView({block:'center',behavior:'instant'})")
        p.locator('#bulk-card').screenshot(path=Path(os.environ['BULK_CAPTURES']) / 'parcial-390.png')


def test_expansao_com_movimento_e_teclado(painel):
    p = painel.p
    p.emulate_media(reduced_motion='no-preference')
    p.click('#bulk-toggle')
    assert p.locator('#bulk-options').evaluate("""e => {
        const estilo = getComputedStyle(e);
        return estilo.transitionProperty.includes('grid-template-rows') &&
            parseFloat(estilo.transitionDuration) >= .2 && parseFloat(estilo.transitionDuration) <= .3
    }""")
    p.wait_for_function("document.querySelector('#bulk-options').getAnimations().length === 0")
    assert p.locator('#bulk-options').evaluate('e=>e.clientHeight >= e.firstElementChild.scrollHeight')
    p.click('#bulk-toggle')
    p.keyboard.press('Tab')
    assert p.evaluate('!document.activeElement.closest("#bulk-options")')
    p.click('#bulk-placeholders')
    p.keyboard.press('Shift+Tab')
    assert p.evaluate("document.activeElement === document.querySelector('#bulk-dialog .modal-body + div button')")
    p.keyboard.press('Escape')
    assert p.evaluate("document.activeElement.id") == 'bulk-placeholders'


def test_cancelamento_pendente_e_historico_aberto(painel):
    p = painel.p
    p.click('#bulk-open-history')
    p.click('#bulk-results button')
    p.click('#bulk-dialog button:text("Acompanhar")')
    p.wait_for_selector('#bulk-stop')
    p.evaluate("""() => {
        const original = window.fetch;
        window.fetch = (url, opts) => String(url).endsWith('/cancel')
            ? new Promise(resolve => window.cancelarAgora = () => resolve(original(url, opts)))
            : original(url, opts);
    }""")
    p.click('#bulk-stop')
    p.click('#bulk-dialog button.bg-rose-600')
    p.wait_for_function('!!window.cancelarAgora')
    assert p.is_disabled('#bulk-stop') and not p.is_visible('#bulk-stop')
    p.click('#bulk-open-history')
    p.wait_for_selector('#bulk-results .xp-badge:text("Em andamento")')
    p.evaluate('cancelarAgora()')
    p.wait_for_selector('#bulk-results .xp-badge:text("Cancelada")')
    p.keyboard.press('Escape')
    assert p.is_visible('#bulk-dismiss') and not p.is_visible('#bulk-stop')
    assert 'Aceitos 1' in p.inner_text('#bulk-counts')


@pytest.mark.parametrize('largura,altura,movimento', [
    (1366, 614, 'no-preference'), (390, 720, 'no-preference'), (768, 360, 'reduce'),
])
def test_historico_longo_com_dashboard_rolado(painel, largura, altura, movimento):
    p = painel.p
    p.set_viewport_size(dict(width=largura, height=altura))
    p.emulate_media(reduced_motion=movimento)
    itens = [dict(painel.andamento, task_id=f'aviso-{i:02d}', message=f'Comunicado de manutenção {i}',
                  status='completed', current=2, totals=dict(painel.totais, processed=2, accepted=2))
             for i in range(1, 11)]
    p.route('**/bulk-notify?*', lambda rota: rota.fulfill(json=dict(page=1, more=True, items=itens)))
    # Aguarde a animação de entrada, cujo transform persiste depois do último quadro.
    p.locator('#dashboardContainer').evaluate('e => Promise.all(e.getAnimations().map(a => a.finished))')
    p.locator('#bulk-open-history').evaluate("e => e.scrollIntoView({block:'center', behavior:'instant'})")
    inicio = p.evaluate('scrollY')
    assert inicio > 0
    p.locator('#bulk-open-history').press('Enter')
    p.wait_for_selector('#bulk-results button:nth-child(10)', state='attached')
    if os.getenv('BULK_CAPTURES'):
        p.screenshot(path=Path(os.environ['BULK_CAPTURES']) / f'historico-longo-{largura}.png')
    validar_layout(painel, 'historico-longo', '#bulk-history', '#bulk-results', '#bulk-pages')
    fundo = p.locator('#bulk-dialog')
    assert fundo.bounding_box() == dict(x=0, y=0, width=largura, height=altura)
    caixa = fundo.locator('.modal-content').bounding_box()
    assert abs(caixa['y'] + caixa['height'] / 2 - altura / 2) <= 1
    assert caixa['y'] >= 0 and caixa['x'] >= 0 and caixa['x'] + caixa['width'] <= largura + 1
    titulo = fundo.locator('h3')
    fechar = fundo.get_by_role('button', name='Fechar', exact=True)
    assert titulo.evaluate('e => e.clientHeight >= e.scrollHeight')
    assert fechar.bounding_box()['y'] + fechar.bounding_box()['height'] <= altura
    posicoes = titulo.bounding_box(), fechar.bounding_box()
    corpo = fundo.locator('.modal-body')
    assert corpo.evaluate('e => e.scrollHeight > e.clientHeight && e.scrollWidth <= e.clientWidth + 1')
    # A distância percorrida com a roda do mouse varia entre navegadores.
    corpo.hover()
    p.mouse.wheel(0, 240)
    p.wait_for_function("document.querySelector('#bulk-dialog .modal-body').scrollTop > 0")
    corpo.evaluate('e => e.scrollTop = e.scrollHeight')
    proxima = p.locator('#bulk-next').bounding_box()
    assert proxima['y'] + proxima['height'] <= fechar.bounding_box()['y']
    assert (titulo.bounding_box(), fechar.bounding_box()) == posicoes
    p.mouse.wheel(0, -240)
    p.wait_for_function("""() => {
        const e = document.querySelector('#bulk-dialog .modal-body');
        return e.scrollTop + e.clientHeight < e.scrollHeight - 1;
    }""")
    corpo.evaluate('e => e.scrollTop = 0')
    assert p.evaluate('scrollY') == inicio
    fechar.click()
    assert not fundo.is_visible()
    assert p.evaluate('document.activeElement.id') == 'bulk-open-history'


@com_relogio
def test_canvas_antes_do_proximo_quadro(painel):
    """Mesmo entre o resize e o redesenho, o bitmap antigo deve caber no novo card."""
    p = painel.p
    validar_layout(painel, 'desktop', '#dashboardContainer')
    p.clock.pause_at(datetime.fromtimestamp(p.evaluate('Date.now()') / 1000 + 1, timezone.utc))
    painel.etapa = 'resize-pendente'
    p.set_viewport_size(dict(width=360, height=1260))
    verificar_larguras(painel, '#dashboardContainer')
    p.clock.resume()
    validar_layout(painel, 'resize-concluido', '#dashboardContainer')


def _modal(painel, etapa, botao, pronto, *componentes, fundo='#bulk-dialog', texto=None):
    p = painel.p
    painel.etapa = etapa
    p.locator(botao).press('Enter')
    p.wait_for_selector(pronto)
    caixa = fundo + (' > div' if fundo == '#userSelectionModal' else ' .modal-content')
    validar_layout(painel, etapa, fundo, caixa, fundo + ' .modal-body', *componentes)
    assert p.locator(caixa).evaluate("""e => {
        const r = e.getBoundingClientRect();
        const corpo = e.querySelector('.modal-body');
        const topo = e.querySelector('h3').getBoundingClientRect();
        const acoes = corpo.nextElementSibling.getBoundingClientRect();
        return Math.abs(r.x + r.width / 2 - innerWidth / 2) <= 1 &&
               Math.abs(r.y + r.height / 2 - innerHeight / 2) <= 1 &&
               topo.top >= 0 && corpo.clientHeight > 0 && acoes.bottom <= innerHeight;
    }""")
    if texto:
        assert texto in p.text_content(fundo)
    if fundo == '#userSelectionModal':
        p.fill('#bulk-notify-search-input', EMAIL)
        assert p.locator('#bulk-notify-selection-list input').count() == 12
    p.keyboard.press('Escape')
    assert not p.is_visible(fundo)
    assert p.locator(botao).evaluate('e => document.activeElement === e')


@pytest.mark.parametrize('painel', [
    pytest.param(dict(viewport=dict(width=w, height=h), tema=tema, idioma=idioma, movimento=movimento,
                      textos_longos=True),
                 id=f'{w}x{h}-{tema}-{idioma}-{movimento}')
    for w, h, tema, idioma, movimento in [
        (320, 568, 'light', 'pt_BR', 'reduce'),
        (360, 800, 'dark', 'en', 'no-preference'),
        (375, 812, 'light', 'en', 'reduce'),
        (390, 844, 'dark', 'pt_BR', 'no-preference'),
        (412, 915, 'light', 'pt_BR', 'reduce'),
        (430, 932, 'dark', 'en', 'reduce'),
        (768, 360, 'dark', 'pt_BR', 'no-preference'),
        (768, 1024, 'light', 'en', 'reduce'),
        (1024, 768, 'dark', 'pt_BR', 'reduce'),
        (1280, 720, 'light', 'en', 'no-preference'),
        (1366, 614, 'dark', 'en', 'reduce'),
        (1440, 900, 'light', 'pt_BR', 'no-preference'),
        (1920, 1080, 'dark', 'pt_BR', 'reduce'),
    ]
], indirect=True)
def test_dashboard_responsivo_com_textos_longos(painel):
    p = painel.p
    assert p.evaluate("document.documentElement.classList.contains('dark')") == (painel.opcoes['tema'] == 'dark')
    assert p.inner_text('#bulk-open-history').strip() == (
        'Send history' if painel.opcoes['idioma'] == 'en' else 'Histórico de envios')
    p.wait_for_selector('.stream-card')
    validar_layout(painel, 'inicial', 'body > header', '#summaryCards', '#active-streams-section',
                   '#bulk-card', '#bulk-open-history', '#bulk-placeholders', '#send-bulk-notification-btn')
    p.fill('#bulk_message', MENSAGEM)
    assert p.inner_text('#bulk-length') == f'{len(MENSAGEM)} / 8000'
    p.click('#bulk-toggle')
    validar_layout(painel, 'canais', '#bulk-card', '#bulk_message', '#bulk-options', '#bulk-channels',
                   '#bulk-summary', '#target-options')
    assert p.locator('#bulk-channels :checked').count() == 3
    _modal(painel, 'previa', '#send-bulk-notification-btn', '#bulk-dialog .bulk-metrics', texto=MENSAGEM)
    if p.viewport_size['width'] in (320, 360, 768, 1280):
        _modal(painel, 'placeholders', '#bulk-placeholders', '#bulk-dialog code')
        _modal(painel, 'teste', '#bulk-test', '#bulk-dialog input[value=telegram]')
        p.check('#target_specific')
        _modal(painel, 'usuarios', '#open-user-selection-modal-btn', '#bulk-notify-selection-list input',
               '#bulk-notify-selection-list', '#bulk-notify-confirm', fundo='#userSelectionModal')
    painel.andamento['message'] = MENSAGEM
    _modal(painel, 'historico', '#bulk-open-history', '#bulk-results button',
           '#bulk-history', '#bulk-filter', '#bulk-results', '#bulk-pages')
    assert not painel.envios and not painel.testes
