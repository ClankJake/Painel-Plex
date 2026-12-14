// Web Push é habilitado pelas APIs do navegador. O nome do aparelho é apenas uma etiqueta.
const SYNC_KEY = 'push:ultima-sincronia';
const DAY = 86400000;
const iOS = /iPhone|iPad|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

function etiqueta() {
    const ua = navigator.userAgent;
    const navegadores = [
        [/Edg(?:A|iOS)?\//, 'Edge'], [/SamsungBrowser\//, 'Samsung Internet'],
        [/OPR\/|OPiOS\//, 'Opera'], [/Vivaldi\//, 'Vivaldi'],
        [/Firefox\/|FxiOS\//, 'Firefox'], [/Chrome\/|CriOS\//, 'Chrome'],
        [/Safari\//, 'Safari'],
    ];
    const navegador = navegadores.find(([regex]) => regex.test(ua))?.[1];
    const sistema = iOS ? 'iOS' : /Android/.test(ua) ? 'Android' : /Windows/.test(ua) ? 'Windows'
        : /Mac OS X/.test(ua) ? 'macOS' : /Linux/.test(ua) ? 'Linux' : '';
    return [navegador, sistema].filter(Boolean).join(' · ') || null;
}

function bytes(chave) {
    const base64 = chave.replace(/-/g, '+').replace(/_/g, '/');
    return Uint8Array.from(atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, '=')), c => c.charCodeAt(0));
}

function base64url(buffer) {
    return btoa(String.fromCharCode(...new Uint8Array(buffer)))
        .replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function dadosInscricao(inscricao) {
    const json = inscricao.toJSON?.() || {};
    const chave = nome => json.keys?.[nome] || base64url(inscricao.getKey(nome));
    return {
        endpoint: inscricao.endpoint,
        keys: { p256dh: chave('p256dh'), auth: chave('auth') },
        device_label: etiqueta(),
    };
}

function comPrazo(promise) {
    let timer;
    const limite = new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('timeout')), 10000);
    });
    return Promise.race([promise, limite]).finally(() => clearTimeout(timer));
}

async function enviar(url, dados) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 20000);
    try {
        const resposta = await fetch(url, {
            method: 'POST', credentials: 'same-origin', redirect: 'error',
            headers: { 'Content-Type': 'application/json' },
            signal: controller.signal, body: JSON.stringify(dados),
        });
        const json = await resposta.json();
        if (resposta.status === 409 && json.code === 'account_changed') return json;
        if (resposta.status === 400 && dados.keys && json.errors) {
            return { code: 'invalid_subscription', errors: json.errors };
        }
        if (!resposta.ok || !json.success) throw new Error('push');
        return json;
    } finally {
        clearTimeout(timer);
    }
}

// Navegadores com a assinatura antiga chamam o callback e não retornam uma Promise.
function permissao() {
    if (Notification.permission === 'granted') return Promise.resolve('granted');
    return new Promise((resolve, reject) => {
        const pedido = Notification.requestPermission(resolve);
        pedido?.then(resolve, reject);
    });
}

async function identificador(conta, inscricao) {
    // A sincronização diária vale para uma conta e inscrição específicas.
    // Nunca gravar o endereço de entrega ou as chaves em localStorage.
    if (!crypto.subtle) return null;
    const texto = JSON.stringify([conta, inscricao.endpoint, inscricao.keys.p256dh]);
    return base64url(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(texto)));
}

function sincronizada(id) {
    try {
        const salvo = JSON.parse(localStorage.getItem(SYNC_KEY));
        if (salvo?.endpoint) localStorage.removeItem(SYNC_KEY); // formato anterior
        const idade = Date.now() - salvo?.quando;
        return id && salvo?.id === id && idade >= 0 && idade < DAY;
    } catch { return false; }
}

function memorizar(id) {
    try {
        if (id) localStorage.setItem(SYNC_KEY, JSON.stringify({ id, quando: Date.now() }));
        else localStorage.removeItem(SYNC_KEY);
    } catch { /* Sem armazenamento, reconcilia no próximo carregamento. */ }
}

function iniciar() {
    const cfg = document.getElementById('push-script')?.dataset;
    const linha = document.getElementById('push-row');
    if (!linha || cfg?.ativo !== 'true' || !cfg.chavePublica) return;
    const botao = document.getElementById('push-toggle');
    const rotulo = document.getElementById('push-toggle-text');
    const dica = document.getElementById('push-hint');
    const teste = document.getElementById('push-test');
    const status = document.getElementById('push-status');
    let registo;
    let atual;
    let ocupado = false;
    let acao;

    function mostrar(estado, texto, proxima, mensagem = '') {
        status.textContent = estado;
        status.dataset.active = String(proxima === desativar);
        acao = proxima;
        rotulo.textContent = texto;
        botao.classList.toggle('hidden', !proxima);
        botao.disabled = !proxima || ocupado;
        teste.classList.toggle('hidden', proxima !== desativar);
        dica.textContent = mensagem;
    }

    const indisponivel = mensagem => mostrar(cfg.i18nUnavailable, '', null, mensagem);
    const desligado = mensagem => mostrar(cfg.i18nOff, cfg.i18nAtivar, ativar, mensagem);
    const ligado = mensagem => mostrar(cfg.i18nOn, cfg.i18nDesativar, desativar, mensagem || cfg.i18nAtivadas);
    const bloqueado = () => mostrar(cfg.i18nBlocked, '', null, cfg.i18nBloqueadas);
    const pendente = (mensagem = cfg.i18nFailedSync) =>
        mostrar(cfg.i18nPending, cfg.i18nResync, () => sincronizar(true), mensagem);

    async function executar(tarefa) {
        if (ocupado || !tarefa) return;
        ocupado = true;
        botao.disabled = teste.disabled = true;
        linha.setAttribute('aria-busy', 'true');
        try {
            await tarefa();
        } catch {
            if (Notification.permission === 'denied') bloqueado();
            else if (tarefa === testar) ligado(cfg.i18nTestFailed);
            else if (tarefa === desativar) ligado(cfg.i18nDisableFailed);
            else if (tarefa === verificar) mostrar(cfg.i18nPending, cfg.i18nRetry, verificar, cfg.i18nWorker);
            else if (atual) pendente();
            else desligado(cfg.i18nFalhou);
        } finally {
            ocupado = false;
            botao.disabled = !acao;
            teste.disabled = false;
            linha.setAttribute('aria-busy', 'false');
        }
    }

    async function desconectar() {
        memorizar(null);
        if (!await atual.unsubscribe() && await comPrazo(registo.pushManager.getSubscription())) {
            throw new Error('unsubscribe');
        }
        atual = null;
    }

    async function sincronizar(automatica = false) {
        const dados = dadosInscricao(atual);
        const id = await identificador(cfg.conta, dados);
        if (automatica && sincronizada(id)) return ligado();
        const resultado = await enviar(cfg.urlSubscribe, { ...dados, sync: automatica });
        if (resultado.code === 'invalid_subscription') {
            // Mostrar apenas orientações locais, sem reproduzir chaves ou o endereço de entrega.
            if (resultado.errors.endpoint) return pendente(cfg.i18nEndpoint);
            if (resultado.errors.keys) return pendente(cfg.i18nKeys);
            return pendente();
        }
        if (resultado.code === 'account_changed') {
            await desconectar();
            desligado(cfg.i18nChanged);
            return;
        }
        memorizar(id);
        ligado();
    }

    async function ativar() {
        rotulo.textContent = cfg.i18nAtivando;
        // O pedido precisa ocorrer no próprio clique, antes de qualquer consulta assíncrona.
        const resposta = await permissao();
        if (resposta === 'denied') return bloqueado();
        if (resposta !== 'granted') return desligado(cfg.i18nDismissed);
        atual = await registo.pushManager.subscribe({
            userVisibleOnly: true, applicationServerKey: bytes(cfg.chavePublica),
        });
        await sincronizar();
    }

    async function desativar() {
        await enviar(cfg.urlUnsubscribe, { endpoint: atual.endpoint });
        await desconectar();
        desligado();
    }

    async function testar() {
        dica.textContent = cfg.i18nSending;
        const resultado = await enviar(cfg.urlTest, { endpoint: atual.endpoint });
        ligado(resultado.message);
    }

    async function verificar() {
        if (Notification.permission === 'denied') return bloqueado();
        registo = await comPrazo(navigator.serviceWorker.ready);
        const manager = registo?.pushManager;
        if (!manager?.getSubscription || !manager.subscribe) return indisponivel(cfg.i18nUnsupported);
        atual = await comPrazo(manager.getSubscription());
        if (!atual) {
            memorizar(null);
            return desligado();
        }
        const chave = atual.options?.applicationServerKey;
        if ((chave && base64url(chave) !== base64url(bytes(cfg.chavePublica)))
                || (atual.expirationTime && atual.expirationTime <= Date.now())) {
            await enviar(cfg.urlUnsubscribe, { endpoint: atual.endpoint });
            await desconectar();
            return desligado(cfg.i18nChanged);
        }
        try { await sincronizar(true); } catch { pendente(); }
    }

    linha.classList.remove('hidden');
    if (!window.isSecureContext) return indisponivel(cfg.i18nInsecure);
    const instalado = navigator.standalone || matchMedia('(display-mode: standalone)').matches;
    if (iOS && !instalado) return indisponivel(cfg.i18nInstalar);
    if (!navigator.serviceWorker || !window.Notification?.requestPermission) return indisponivel(cfg.i18nUnsupported);

    mostrar(cfg.i18nChecking, '', null);
    botao.addEventListener('click', () => executar(acao));
    teste.addEventListener('click', () => executar(testar));
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) executar(verificar);
    });
    navigator.serviceWorker.addEventListener('message', event => {
        if (event.data?.type === 'push-subscription-changed') executar(verificar);
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) executar(verificar);
    });
    executar(verificar);
}

document.addEventListener('DOMContentLoaded', iniciar);
