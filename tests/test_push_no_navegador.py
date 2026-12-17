"""Sino real com APIs de permissão e entrega controladas pelo teste."""
import os
from urllib.parse import urlsplit

import pytest

from tests.test_estatisticas_no_navegador import DIST, _chromium, _ficheiros_servidos, _saltar_ou_falhar
from tests.test_rotas_de_push import _autenticar, push_ligado  # noqa: F401


@pytest.fixture(scope="module")
def browser_push():
    api = pytest.importorskip('playwright.sync_api')
    nome = os.getenv('PAINEL_PUSH_BROWSER', 'chromium')
    executavel = _chromium() if nome == 'chromium' else None
    if not DIST.is_dir() or (nome == 'chromium' and not executavel):
        _saltar_ou_falhar('O teste de push precisa do navegador e do build do frontend.')
    with api.sync_playwright() as pw:
        browser = getattr(pw, nome).launch(executable_path=executavel)
        yield browser
        browser.close()


# O objeto de registro oferece pushManager mesmo sem construtor global.
SIMULACAO = """
const cenario = window.cenario;
const ios = cenario === 'ipad';
if (ios) {
    Object.defineProperty(navigator, 'platform', {value:'MacIntel'});
    Object.defineProperty(navigator, 'maxTouchPoints', {value:5});
}
let inscricao = null;
window.pedidos = 0;
window.cancelamentos = 0;
const dispositivo = {
    endpoint: 'https://web.push.apple.com/aparelho',
    getKey: nome => new Uint8Array(nome === 'auth' ? 16 : 65).buffer,
    unsubscribe: async () => { cancelamentos++; inscricao = null; return true; }
};
if (['troca', 'endpoint', 'keys'].includes(cenario)) inscricao = dispositivo;
const manager = {
    getSubscription: async () => inscricao,
    subscribe: async options => {
        if (!options.userVisibleOnly || options.applicationServerKey.length !== 65) throw new Error('chave');
        inscricao = dispositivo;
        return inscricao;
    }
};
const serviceWorker = Object.assign(new EventTarget(), {
    ready: Promise.resolve({pushManager:manager}),
    register: async () => ({}),
    getRegistrations: async () => [],
});
Object.defineProperty(navigator, 'serviceWorker', {value:serviceWorker});
Object.defineProperty(window, 'PushManager', {value:undefined});
Object.defineProperty(window, 'Notification', {value:{
    permission: cenario === 'bloqueio' ? 'denied' : inscricao ? 'granted' : 'default',
    requestPermission: function(callback) {
        pedidos++;
        this.permission = cenario === 'adiar' ? 'default' : 'granted';
        if (cenario === 'callback') callback(this.permission);
        else return Promise.resolve(this.permission);
    }
}});
"""


@pytest.fixture()
def abrir(client, push_ligado, browser_push, monkeypatch):
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    _autenticar(client, '1', 'admin')
    resposta = client.get('/wrapped')
    arquivos = _ficheiros_servidos(None)
    pagina = browser_push.new_page(viewport={'width': 320, 'height': 568}, service_workers='block')
    pagina.set_default_timeout(5000)
    erros, chamadas = [], []
    pagina.on('pageerror', lambda erro: erros.append(str(erro)))

    def iniciar(cenario):
        def responder(route):
            caminho = urlsplit(route.request.url).path
            if caminho == '/wrapped':
                return route.fulfill(body=resposta.data, content_type='text/html',
                                     headers={'Content-Security-Policy': resposta.headers['Content-Security-Policy']})
            if arquivos.get(caminho):
                return route.fulfill(path=arquivos[caminho])
            if caminho.startswith('/api/notifications/push/'):
                chamadas.append((caminho.split('/')[-1], route.request.post_data_json))
                if cenario == 'troca':
                    return route.fulfill(status=409, json={'success': False, 'code': 'account_changed'})
                if cenario in ('endpoint', 'keys') and len(chamadas) == 1:
                    return route.fulfill(status=400, json={'success': False, 'errors': {cenario: 'dado sensível'}})
                if cenario == 'falha' and len(chamadas) == 1:
                    return route.fulfill(status=503, json={'success': False})
                return route.fulfill(json={'success': True, 'message': 'Teste aceito'})
            if caminho.startswith('/api/'):
                return route.fulfill(json={'success': True, 'notifications': [], 'unread_count': 0})
            return route.abort()

        pagina.add_init_script("window.cenario = " + repr(cenario) + ";\n" + SIMULACAO)
        pagina.route('**/*', responder)
        origem = 'http' if cenario == 'http' else 'https'
        pagina.goto(origem + '://painel.test/wrapped')
        pagina.locator('#notification-button').click()
        pagina.locator('#push-row').wait_for()
        assert pagina.evaluate('pedidos') == 0
        return pagina, chamadas

    yield iniciar
    pagina.close()
    assert not erros


@pytest.mark.parametrize('cenario', ['callback', 'promise', 'falha'])
def test_ativar_testar_e_desligar(abrir, cenario):
    pagina, chamadas = abrir(cenario)
    botao = pagina.locator('#push-toggle')
    botao.click()
    if cenario == 'falha':
        pagina.get_by_text('Sincronizar aparelho', exact=True).click()
    pagina.locator('#push-test').click()
    pagina.get_by_text('Teste aceito', exact=True).wait_for()
    assert pagina.locator('#push-status').inner_text() == 'Ativas'
    assert pagina.evaluate('pedidos') == 1
    assert 'web.push.apple.com' not in pagina.evaluate("localStorage.getItem('push:ultima-sincronia') || ''")
    assert pagina.locator('#notification-panel').evaluate('el => el.scrollWidth <= el.clientWidth')
    botao.click()
    pagina.get_by_text('Desativadas', exact=True).wait_for()
    assert pagina.evaluate('cancelamentos') == 1
    assert [rota for rota, _ in chamadas[-3:]] == ['subscribe', 'test', 'unsubscribe']
    assert chamadas[-3][1]['keys']['auth']
    assert chamadas[-2][1] == chamadas[-1][1] == {'endpoint': chamadas[-3][1]['endpoint']}


@pytest.mark.parametrize(('cenario', 'texto'), [
    ('http', 'HTTPS'), ('ipad', 'Tela de Início'), ('bloqueio', 'configurações deste site'),
    ('adiar', 'Permissão adiada'), ('troca', 'conta ou a chave'),
])
def test_orientacao_sem_pedido_automatico(abrir, cenario, texto):
    pagina, chamadas = abrir(cenario)
    if cenario == 'adiar':
        pagina.locator('#push-toggle').click()
    pagina.locator('#push-hint').filter(has_text=texto).wait_for()
    if cenario == 'troca':
        assert pagina.evaluate('cancelamentos') == 1
        assert chamadas[0][1]['sync'] is True
    else:
        assert not chamadas


@pytest.mark.parametrize(('campo', 'orientacao'), [
    ('endpoint', 'endereço do serviço de push'), ('keys', 'chaves de notificação'),
])
def test_inscricao_recusada_orienta_e_permite_sincronizar_sem_cancelar(abrir, campo, orientacao):
    pagina, chamadas = abrir(campo)
    pagina.locator('#push-hint').filter(has_text=orientacao).wait_for()
    assert 'dado sensível' not in pagina.locator('#push-hint').inner_text()
    assert pagina.locator('#push-status').inner_text() == 'Pendente'
    assert pagina.evaluate("localStorage.getItem('push:ultima-sincronia')") is None
    pagina.get_by_text('Sincronizar aparelho', exact=True).click()
    pagina.get_by_text('Ativas', exact=True).wait_for()
    assert [rota for rota, _ in chamadas] == ['subscribe', 'subscribe']
    assert all(dados['sync'] for _, dados in chamadas)
    assert pagina.evaluate('cancelamentos') == 0


def test_worker_renova_exibe_e_abre_destino_seguro(browser_push):
    worker = _ficheiros_servidos(None)['/service-worker.js'].read_text(encoding='utf-8')
    pagina = browser_push.new_page()
    try:
        resultado = pagina.evaluate("""async () => {
            const handlers = {}, abertos = [], exibidos = [], envios = [];
            const self = {
                location: {origin: 'https://painel.test'},
                addEventListener: (nome, fn) => handlers[nome] = fn,
                clients: {matchAll: async () => [], openWindow: url => abertos.push(url)},
                registration: {showNotification: async (titulo, opcoes) => {
                    if (opcoes.renotify) throw new TypeError();
                    exibidos.push({titulo, corpo:opcoes.body});
                }}
            };
            const fetch = async (url, options) => {
                envios.push(JSON.parse(options.body));
                return {status:200};
            };
            function disparar(nome, evento) {
                let promise;
                handlers[nome]({...evento, waitUntil: p => {promise = p;}});
                return promise;
            }
        """ + worker + """
            await disparar('push', {data:{json:() => ({title:'Aviso', body:'Pagamento', tag:'teste'})}});
            await disparar('push', {data:{json:() => null}});
            for (const url of ['/account', 'https://outro.test/']) {
                await disparar('notificationclick', {notification:{data:{url}, close() {}}});
            }
            await disparar('pushsubscriptionchange', {
                oldSubscription: {endpoint:'anterior'},
                newSubscription: {endpoint:'novo', toJSON: () => ({keys:{p256dh:'chave',auth:'segredo'}})}
            });
            return {exibidos, abertos, envios};
        }""")
        assert resultado['exibidos'] == [dict(titulo='Aviso', corpo='Pagamento'), dict(titulo='Painel', corpo='')]
        assert resultado['abertos'] == ['https://painel.test/account', 'https://painel.test/']
        assert resultado['envios'] == [dict(endpoint='novo', previous_endpoint='anterior', sync=True,
                                           keys=dict(p256dh='chave', auth='segredo'))]
    finally:
        pagina.close()
