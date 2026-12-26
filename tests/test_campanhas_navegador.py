"""Dashboard renderizado pelo Flask com relógio e rede controlados."""
import os
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from flask import render_template

from app.models import User
from tests.test_campanhas import API, GUID
from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_usuarios_no_navegador import navegador  # noqa: F401


def test_selecao_previa_progresso_e_reconexao(app, navegador):
    with app.test_request_context('/'), patch('flask_login.utils._get_user',
                                               lambda: User(id='1', username='admin', role='admin')):
        pagina = render_template('index.html')
    arquivos = _ficheiros_servidos(None)
    p = navegador.new_page(locale='pt-BR', reduced_motion='reduce', service_workers='block')
    p.set_default_timeout(5000)
    p.clock.install()
    erros, envios, consultas = [], [], []
    p.on('pageerror', lambda e: erros.append(str(e)))
    totais = dict(selected=2, eligible=2, ignored=0, processed=1, accepted=1, failed=0, partial=0, unknown=0,
                  channels=dict(telegram=dict(total=2, accepted=1, failed=0, unknown=0)))
    andamento = dict(success=True, task_id='campanha-01', status='running', totals=totais, current=1, total=2,
                     message='Olá {name}', audience='specific', created='2026-01-01T12:00:00Z', channels=['telegram'])

    diarios = []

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
            return route.fulfill(json=dict(success=True, channels=dict(telegram=None, push=None, whatsapp=None,
                discord='Desativado nas configurações', webhook='Endereço do webhook inválido'),
                variables=['name', 'price'], users=[dict(id=2, username='Ana', channels=['telegram']),
                    dict(id=GUID, username='Bruno <img>', channels=['telegram'])]))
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
                        telegram='<b>Aviso</b> Olá Ana, a manutenção de hoje começa às 22h. Faltam 7 dias para renovar.',
                        push=dict(title='Aviso do servidor', body='Acesse sua conta para consultar seus dados.'),
                        whatsapp='Olá Ana, a manutenção de hoje começa às 22h.')))
            if route.request.post_data_json.get('test'):
                return route.fulfill(json=dict(success=True, audience='test', confirmation='teste',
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
            return route.fulfill(json=dict(page=1, more=False, items=[andamento]))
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
            return route.fulfill(json=dict(success=True, summary={}, sessions=[], logs=[], health={}, notifications=[]))
        route.abort()

    p.context.route('**/*', responder)
    p.goto('http://127.0.0.1/', wait_until='domcontentloaded')
    p.wait_for_selector('#send-bulk-notification-btn:enabled')
    p.fill('#bulk_message', 'Olá {name}, a manutenção de hoje começa às 22h.')
    p.wait_for_selector('#bulk-results button')
    for largura in [360, 390, 768, 1024, 1440]:
        p.set_viewport_size(dict(width=largura, height=1260))
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", largura in (390, 1024))
        for seletor in ('#bulk-card', '#bulk-history'):
            area = p.locator(seletor)
            assert area.evaluate('e => e.scrollWidth <= e.clientWidth + 1 && e.getBoundingClientRect().right <= innerWidth')
            if os.getenv('BULK_CAPTURES'):
                area.evaluate("e => e.scrollIntoView({block:'center',behavior:'instant'})")
                area.screenshot(path=Path(os.environ['BULK_CAPTURES']) / f'{seletor[1:]}-{largura}.png')
    p.click('#send-bulk-notification-btn')
    p.wait_for_selector('#bulk-dialog button:has-text("Confirmar apenas")')
    assert 'days_left' in p.inner_text('#bulk-dialog')
    assert 'tela bloqueada' in p.inner_text('#bulk-dialog')
    assert p.locator('#bulk-dialog .bulk-metrics dd').all_text_contents() == ['2', '2', '0', '1', '5']
    for largura in [360, 390, 768, 1024, 1440]:
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", largura in (390, 1024))
        p.set_viewport_size(dict(width=largura, height=1400))
        modal = p.locator('#bulk-dialog .modal-content')
        assert modal.evaluate('e => e.scrollWidth <= e.clientWidth + 1')
        if os.getenv('BULK_CAPTURES'):
            modal.screenshot(path=Path(os.environ['BULK_CAPTURES']) / f'privacidade-{largura}.png')
    p.set_viewport_size(dict(width=360, height=360))
    assert p.locator('#bulk-dialog .modal-body').evaluate('e => e.clientHeight > 0 && e.scrollHeight > e.clientHeight')
    assert p.locator('#bulk-dialog button.bg-blue-600').evaluate('e => e.getBoundingClientRect().bottom <= innerHeight')
    p.keyboard.press('Escape')
    p.set_viewport_size(dict(width=360, height=800))
    assert p.inner_text('#bulk-length').endswith('/ 8000')
    p.click('#bulk-test')
    p.wait_for_selector('#bulk-dialog button:text("Confirmar teste privado")')
    p.keyboard.press('Escape')
    assert not envios
    p.uncheck('#bulk-channels [value="push"]')
    p.uncheck('#bulk-channels [value="whatsapp"]')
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
    andamento.update(status='completed', current=2)
    p.evaluate('painel.bulk_notification_end({task_id:"campanha-01",status:"completed"})')
    p.wait_for_selector('#bulk-progress-text:text("2/2")')
    antes = len(consultas)
    p.clock.fast_forward(61000)
    assert len(consultas) == antes
    andamento.update(status='running', current=1)
    p.click('#bulk-results button')
    assert not diarios
    p.click('#bulk-dialog details summary')
    p.wait_for_selector('#bulk-dialog details strong')
    assert len(diarios) == 1 and not p.locator('#bulk-dialog img').count()
    for largura in (360, 390, 768, 1024, 1440):
        p.set_viewport_size(dict(width=largura, height=980))
        p.evaluate("dark => document.documentElement.classList.toggle('dark', dark)", largura in (390, 1024))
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
    assert len(envios) == 2
    assert not erros
    p.close()
