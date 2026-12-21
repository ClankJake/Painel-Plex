"""Monitor administrativo real e relógio simulado no navegador."""
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from flask import url_for

from app import extensions
from app.models import Task, XPEvent, UnlockedAchievement
from app.services.achievements import service
from tests.test_conquistas import setup
from tests.test_conquistas_p3 import TOOLS, login
from tests.test_conquistas_producao import Tautulli, response
from tests.test_usuarios_no_navegador import navegador

pytestmark = pytest.mark.integration


@pytest.fixture
def admin_monitor(setup, client):
    extensions.limiter.reset()
    login(client, '1', 'admin')
    yield client
    extensions.limiter.reset()


def test_limites_reais_por_admin_e_progresso_leve(admin_monitor, monkeypatch):
    from app.blueprints.api import achievements
    client = admin_monitor
    now = time.time()
    monkeypatch.setattr(time, 'time', lambda: now)
    api = Tautulli()
    api.sessions = [dict(user_id=2)]
    service.run_batch(api, {})
    data = client.get(TOOLS).json
    assert 'Diagnóstico da última execução' in data['html']
    assert 'Concluído com pendências' in data['html'] and 'Sessões sem início válido' in data['html']
    assert 'html' not in client.get(TOOLS+'?view=users&search=ana').json
    monkeypatch.setattr(achievements.admin, 'accounts', lambda *_: pytest.fail('consulta desnecessária'))
    monkeypatch.setattr(achievements, 'render_template', lambda *_args, **_kw: pytest.fail('HTML desnecessário'))
    path = TOOLS+'?view=progress'
    # Trinta minutos de consultas, inclusive na maior frequência permitida pela interface.
    for _ in range(360):
        now += 5
        result = client.get(path)
        assert result.status_code == 200
        assert not {'users','html','reasons'} & result.json.keys()
    now += 61
    for _ in range(30):
        assert client.get(path).status_code == 200
    limited = client.get(path)
    assert limited.status_code == 429 and int(limited.headers['Retry-After']) >= 1
    login(client, '4', 'admin')
    assert client.get(path).status_code == 200
    login(client)
    for mode in ('progress','users','report','full'):
        assert client.get(TOOLS+'?view='+mode).status_code == 403
    assert client.post(TOOLS, json={}).status_code == 403


def test_diagnostico_leitura_minima_e_permissoes(admin_monitor, monkeypatch):
    from app.blueprints.api import system
    path = url_for('system_api.tautulli_diagnostics', _external=False)
    client = admin_monitor
    api = Mock(side_effect=[response(),response(data={'sessions':[dict(user_id=2, started=0)]}),
                            response(data=dict(recordsFiltered=270000, data=[dict(user_id=2, row_id=1,
                                date=1234, duration=20, rating_key='7', media_type='movie')]))])
    monkeypatch.setattr(requests, 'get', api)
    plex = Mock()
    plex._detalhes.return_value = {'7':{'duracao':20}}
    monkeypatch.setattr(system, 'stats_manager', SimpleNamespace(api_client=SimpleNamespace(servidor=plex)))
    payload = dict(url='https://exemplo.test', api_key='nao-vazar')
    result = client.post(path, json=payload)
    assert result.status_code == 200 and b'nao-vazar' not in result.data
    assert [check['result'] for check in result.json['results']] == [
        'Disponível','Disponível com dados incompletos','Disponível','Disponível']
    assert [call.kwargs['params']['cmd'] for call in api.call_args_list] == ['status','get_activity','get_history']
    assert api.call_args.kwargs['params']['length'] == 1
    plex._detalhes.assert_called_once_with(['7'], strict=True)
    assert Task.query.count() == XPEvent.query.count() == UnlockedAchievement.query.count() == 0
    api.side_effect = [requests.Timeout(),response(401),response(html=True)]
    assert [check['result'] for check in client.post(path, json=payload).json['results']] == [
        'Tempo limite excedido', 'Autenticação inválida', 'Resposta inesperada']
    login(client)
    assert client.post(path, json=payload).status_code == 403 and api.call_count == 6


def test_relogio_polling_cancelamento_e_retomada(navegador):
    page = navegador.new_page()
    module = Path('app/static/js/settings_modules/achievement_monitor.js')
    page.route('**/monitor.js', lambda route: route.fulfill(path=module))
    page.route('http://monitor.test/', lambda route: route.fulfill(content_type='text/html', body="""
        <details data-url="/admin" data-error="erro" id="panel"><summary>abrir</summary>
        <div data-jobs></div><div data-monitor-message></div><input data-search-user>
        <select data-account><option value="">Conta</option></select><button data-refresh>Atualizar</button>
        </details>
        <script type="module">
        import {monitor} from '/monitor.js';
        window.calls = [];
        window.busy = window.peak = 0;
        window.running = true;
        Object.defineProperty(document,'hidden',{get:()=>window.invisible});
        window.hide = value => { window.invisible=value; document.dispatchEvent(new Event('visibilitychange')); };
        window.fetch = async (url,{signal}) => {
            const view = new URL(url,location.href).searchParams.get('view');
            calls.push([view,Date.now(),url]);
            window.peak = Math.max(peak,++window.busy);
            if(window.hold) await new Promise(resolve => {
                signal.addEventListener('abort',()=>{window.busy--;});
                window.release=resolve;
            });
            if (!signal.aborted) window.busy--;
            if(window.limited) return new Response('',{status:429,headers:{'Retry-After':'80'}});
            if(window.broken) throw new Error('network');
            return {ok:true, status:200, json:async () => ({
                ...(view==='users'||view==='full'?{users:[{id:'2',name:'Ana'}]}:{}),
                ...(view==='report'||view==='full'?{html:'<details><summary>A</summary></details><progress></progress><span data-done></span>'}:{}),
                ...(view!=='users'?{version:1, running,done:5,total:10}:{})
            })};
        };
        monitor(panel,()=>{});
        window.togglePanel = open => {panel.open=open; panel.dispatchEvent(new Event('toggle'));};
        window.togglePanel(true);
        </script>"""))
    try:
        page.clock.install(time='2026-01-01T00:00:00Z')
        page.clock.pause_at('2026-01-01T00:00:02Z')
        page.goto('http://monitor.test/')
        page.wait_for_function('calls.length===1')
        page.evaluate("document.querySelector('select').value='2'; document.querySelector('details details').open=true")
        page.clock.run_for(1800000)
        calls = page.evaluate('calls')
        assert 120 < len(calls) < 150 and all(c[0]=='progress' for c in calls[1:])
        assert {b[1]-a[1] for a,b in zip(calls,calls[1:])} == {5000,10000,15000}
        assert page.locator('select').input_value() == '2'
        assert page.locator('details details[open]').count() == 1
        page.evaluate('hide(true)')
        page.clock.run_for(90000)
        assert page.evaluate('calls.length') == len(calls)
        page.evaluate('hide(false)')
        assert page.evaluate('calls.length') == len(calls)+1
        page.evaluate('for(let i=0;i<5;i++) { togglePanel(false); togglePanel(true); }')
        page.evaluate("document.querySelector('button').click()")
        assert page.locator('select').input_value() == '2'
        assert page.locator('details details[open]').count() == 1
        count = page.evaluate('calls.length')
        for text in ('a','an','ana'):
            page.fill('input', text)
        page.clock.run_for(350)
        assert page.evaluate('calls.length') == count+1 and 'search=ana' in page.evaluate('calls.at(-1)[2]')
        page.evaluate('window.hold=true')
        page.clock.run_for(15000)
        page.evaluate("window.hold=false; document.querySelector('button').click(); release()")
        assert page.evaluate('peak') == 1
        page.evaluate('window.limited=true')
        page.clock.run_for(15000)
        count = page.evaluate('calls.length')
        page.evaluate("window.limited=false; document.querySelector('button').click()")
        page.clock.run_for(79999)
        assert page.evaluate('calls.length') == count
        page.clock.run_for(1)
        assert page.evaluate('calls.length') == count+1
        page.evaluate('window.broken=true')
        page.clock.run_for(45000)
        times = page.evaluate('calls.slice(-3).map(c=>c[1])')
        assert times[1]-times[0] == 10000 and times[2]-times[1] == 20000
        page.evaluate('window.broken=false; window.running=false')
        page.clock.run_for(41000)
        count = page.evaluate('calls.length')
        page.clock.run_for(90000)
        assert page.evaluate('calls.length') == count
        page.evaluate('window.running=true; togglePanel(false);togglePanel(true);togglePanel(false)')
        count = page.evaluate('calls.length')
        page.clock.run_for(90000)
        assert page.evaluate('calls.length') == count
        page.evaluate('togglePanel(true); panel.remove()')
        count = page.evaluate('calls.length')
        page.clock.run_for(90000)
        assert page.evaluate('calls.length') == count
    finally:
        page.close()
