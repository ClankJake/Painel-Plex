import { acompanharTelegram } from './telegram_status.js';

export function iniciarTelegram(card, inicial) {
    if (!card || card.dataset.iniciado) return;
    const dados = card.dataset;
    dados.iniciado = '1';
    const buscar = seletor => card.querySelector(seletor);
    const botao = acao => buscar(`[data-acao="${acao}"]`);
    const gerar = botao('gerar');
    const abrir = buscar('[data-abrir]');
    const qr = buscar('[data-qr]');
    const imagem = buscar('img');
    const mensagem = buscar('[data-mensagem]');
    const tempo = buscar('[data-tempo]');
    const mostrar = (el, sim) => el?.classList.toggle('hidden', !sim);
    let codigo;
    let ocupado = false;
    const controle = acompanharTelegram(card, executar, segundos => {
        tempo.textContent = [Math.floor(segundos / 60), segundos % 60].map(n => String(n).padStart(2, '0')).join(':');
        if (!segundos) limparLink();
    });

    function limparLink() {
        mostrar(qr, false);
        imagem.removeAttribute('src');
        abrir.removeAttribute('href');
        mostrar(abrir, false);
    }

    function renderizar(estado) {
        const pendente = ['pendente', 'aprovar'].includes(estado);
        const erro = ['conflito', 'ocupado', 'fila', 'indisponivel', 'falhou', 'sessao'].includes(estado);
        const sucesso = estado === 'vinculado';
        dados.estado = estado;
        if (!pendente) {
            controle.parar();
            limparLink();
            tempo.textContent = '';
            codigo = null;
        }
        const texto = dados[estado] || dados.indisponivel;
        if (mensagem.textContent !== texto) mensagem.textContent = texto;
        mensagem.className = 'text-sm font-medium ' + (erro ? 'text-rose-700 dark:text-rose-300' :
            sucesso ? 'text-emerald-700 dark:text-emerald-300' : 'text-gray-700 dark:text-gray-200');
        mostrar(buscar('[data-progresso]'), pendente);
        mostrar(botao('verificar'), pendente);
        mostrar(botao('cancelar'), pendente);
        mostrar(botao('remover'), sucesso || estado === 'notificacoes' || estado === 'conflito');
        gerar.classList.toggle('bg-blue-600', !pendente);
        gerar.classList.toggle('bg-gray-600', pendente);
        mostrar(gerar, !sucesso && estado !== 'sessao');
        gerar.textContent = erro ? gerar.dataset.erro :
            pendente || estado === 'expirado' ? gerar.dataset.novo : gerar.dataset.inicial;
        if ((sucesso || erro) && card.contains(document.activeElement)) mensagem.focus({ preventScroll: true });
    }

    async function executar(acao) {
        if (ocupado || controle.signal.aborted) return;
        if (acao === 'gerar' || acao === 'cancelar') {
            controle.parar();
            limparLink();
        }
        if (acao === 'remover' && !window.confirm(dados.confirmar)) return;
        ocupado = true;
        const consulta = ['status', 'verificar'].includes(acao);
        const url = consulta ? dados.status : acao === 'remover' ? dados.remover : dados.url;
        card.setAttribute('aria-busy', 'true');
        card.querySelectorAll('button').forEach(b => { b.disabled = true; });
        try {
            const resposta = await fetch(url, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ acao, codigo: consulta || acao === 'cancelar' ? codigo : undefined }),
                signal: window.AbortSignal?.timeout?.(20000), cache: 'no-store'
            });
            const r = await resposta.json();
            if (controle.signal.aborted) return;
            renderizar(r.estado || 'indisponivel');
            if (r.link && r.segundos && /^https:\/\/t\.me\/\w+\?start=vincular_[\w-]{32}$/.test(r.link)) {
                codigo = new URL(r.link).searchParams.get('start').slice('vincular_'.length);
                abrir.href = r.link;
                mostrar(abrir, true);
                imagem.src = r.qr;
                mostrar(qr, true);
                abrir.focus({ preventScroll: true });
                if (window.matchMedia('(max-width: 767px)').matches) window.location.assign(r.link);
            }
            if (r.segundos > 0) controle.iniciar(r.segundos, r.link ? r.verificar_fila : undefined);
        } catch {
            renderizar('indisponivel');
        } finally {
            ocupado = false;
            card.setAttribute('aria-busy', 'false');
            card.querySelectorAll('button').forEach(b => { b.disabled = false; });
        }
    }

    card.addEventListener('click', e => {
        const acao = e.target.closest('[data-acao]')?.dataset.acao;
        if (acao === 'verificar') controle.verificar();
        else if (acao) executar(acao);
    }, { signal: controle.signal });
    renderizar(inicial || dados.estado);
    if (dados.estado === 'pendente') controle.verificar();
}
