// Um único relógio controla o prazo, a próxima consulta e as retentativas.
export function acompanharTelegram(card, consultar, atualizarTempo) {
    const eventos = new AbortController();
    const { signal } = eventos;
    let limite = 0;
    let intervalo = 3000;
    let proxima = Infinity;
    let timer;
    let fila = false;
    let falhas = 0;
    let aguardar = 0;
    let requisicao;

    function parar() {
        clearTimeout(timer);
        limite = falhas = aguardar = 0;
        proxima = Infinity;
    }

    function tick() {
        clearTimeout(timer);
        if (!card.isConnected || signal.aborted) return destruir();
        if (document.hidden) return;
        const agora = Date.now();
        if (limite) {
            const restante = Math.max(0, Math.ceil((limite - agora) / 1000));
            atualizarTempo(restante);
            if (!restante) {
                parar();
                // Pode ter confirmado no aplicativo enquanto a aba estava oculta.
                if (!requisicao) consultar('acompanhar');
                return;
            }
        }
        if (agora >= proxima && !requisicao) {
            proxima = Infinity;
            consultar(fila ? 'verificar' : 'acompanhar');
        }
        if (limite || Number.isFinite(proxima)) timer = setTimeout(tick, 1000);
    }

    function verificar() {
        if (signal.aborted || requisicao || Date.now() < aguardar) return;
        falhas = 0;
        proxima = 0;
        tick();
    }

    function iniciar(segundos, usarFila, novo, manual) {
        limite = Date.now() + segundos * 1000;
        fila = usarFila;
        intervalo = novo || falhas ? (fila ? 8000 : 3000) : Math.min(30000, intervalo * 1.5);
        aguardar = falhas = 0;
        proxima = manual ? Infinity : Date.now() + intervalo;
        tick();
    }

    function falhar(retryAfter) {
        const atraso = Number(retryAfter) * 1000 || Date.parse(retryAfter) - Date.now() || 0;
        aguardar = Date.now() + Math.max(0, atraso);
        falhas++;
        proxima = falhas > 3 ? Infinity : Math.max(aguardar, Date.now() + 2000 * 2 ** (falhas - 1));
        tick();
        return falhas <= 3;
    }

    async function solicitar(url, dados) {
        requisicao?.abort();
        const controle = new AbortController();
        requisicao = controle;
        const timeout = setTimeout(() => controle.abort(), 20000);
        try {
            const resposta = await fetch(url, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(dados), signal: controle.signal, cache: 'no-store'
            });
            if (resposta.redirected || [401, 403].includes(resposta.status)) return { estado: 'sessao' };
            if (resposta.status === 429) return { retryAfter: resposta.headers.get('Retry-After') };
            const r = await resposta.json();
            if (resposta.status >= 500 && !['ocupado', 'fila', 'conflito'].includes(r?.estado)) return {};
            return r || {};
        } finally {
            clearTimeout(timeout);
            if (requisicao === controle) requisicao = null;
        }
    }

    function destruir() {
        parar();
        requisicao?.abort();
        eventos.abort();
        observador.disconnect();
    }

    const observador = new MutationObserver(() => { if (!card.isConnected) destruir(); });
    observador.observe(document.body, { childList: true, subtree: true });
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden && Number.isFinite(proxima)) proxima = Math.max(aguardar, Date.now());
        tick();
    }, { signal });
    window.addEventListener('pagehide', e => {
        if (e.persisted) {
            clearTimeout(timer);
            requisicao?.abort();
        } else destruir();
    }, { signal });
    window.addEventListener('pageshow', e => {
        if (e.persisted && limite) verificar();
    }, { signal });
    return { iniciar, parar, verificar, falhar, solicitar, signal };
}
