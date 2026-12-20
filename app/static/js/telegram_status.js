// Um único relógio por card. Nenhuma requisição em segundo plano.
export function acompanharTelegram(card, consultar, atualizarTempo) {
    const eventos = new AbortController();
    let limite = 0;
    let intervalo = 3000;
    let proxima = 0;
    let timer;
    let ocupado = false;
    let fila = false;

    function parar() {
        clearTimeout(timer);
        limite = 0;
    }

    function tick() {
        clearTimeout(timer);
        if (!card.isConnected || eventos.signal.aborted) return destruir();
        if (!limite || document.hidden || ocupado) return;
        const agora = Date.now();
        const restante = Math.max(0, Math.ceil((limite - agora) / 1000));
        atualizarTempo(restante);
        if (!restante) parar();
        if (!restante || agora >= proxima) {
            intervalo = Math.min(30000, intervalo * 1.5);
            verificar();
        } else {
            timer = setTimeout(tick, 1000);
        }
    }

    async function verificar() {
        if (ocupado || eventos.signal.aborted) return;
        ocupado = true;
        try {
            await consultar(fila ? 'verificar' : 'status');
        } finally {
            ocupado = false;
            proxima = Date.now() + intervalo;
            tick();
        }
    }

    function iniciar(segundos, usarFila) {
        limite = Date.now() + segundos * 1000;
        if (usarFila !== undefined) {
            fila = usarFila;
            intervalo = fila ? 8000 : 3000;
        }
        proxima = Date.now() + intervalo;
        tick();
    }

    function destruir() {
        parar();
        eventos.abort();
    }

    document.addEventListener('visibilitychange', () => {
        proxima = 0;
        tick();
    }, { signal: eventos.signal });
    window.addEventListener('pagehide', e => {
        if (e.persisted) clearTimeout(timer);
        else destruir();
    }, { signal: eventos.signal });
    window.addEventListener('pageshow', e => {
        if (e.persisted && limite) verificar();
    }, { signal: eventos.signal });
    return { iniciar, parar, verificar, signal: eventos.signal };
}
