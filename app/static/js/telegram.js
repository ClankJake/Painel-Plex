import { confirmarTelegram } from './confirmacao_telegram.js';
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
    const reduzir = window.matchMedia('(prefers-reduced-motion: reduce)');
    let animacao, entrada;
    let codigo;
    let versao;
    let revisao = dados.revisao;
    let sequencia = 0;
    let consultando = false;
    let reenvio = 0;
    let ocupado = false;
    const controle = acompanharTelegram(card, executar, segundos => {
        const valor = [Math.floor(segundos / 60), segundos % 60].map(n => String(n).padStart(2, '0')).join(':');
        if (tempo.textContent !== valor) tempo.textContent = valor;
        mostrar(botao('reenviar'), dados.estado === 'aprovar' && Date.now() >= reenvio);
        if (!segundos) {
            // A última consulta ainda pertence ao desafio desta aba.
            const altura = card.offsetHeight;
            limparLink();
            if (altura !== card.offsetHeight) transicao(altura);
        }
    });

    function transicao(antes, elemento = mensagem) {
        if (reduzir.matches || !card.animate) return;
        animacao?.cancel();
        const depois = card.offsetHeight;
        if (antes && depois && antes !== depois) {
            animacao = card.animate([
                { height: antes + 'px', overflow: 'clip' },
                { height: depois + 'px', overflow: 'clip' }
            ], { duration: depois > antes ? 280 : 220, easing: 'cubic-bezier(.2,0,0,1)' });
        }
        entrada?.cancel();
        entrada = elemento.animate([{ opacity: 0, transform: 'translateY(4px)' },
            { opacity: 1, transform: 'translateY(0)' }], { duration: 240, easing: 'ease-out' });
    }

    function limparLink() {
        mostrar(qr, false);
        imagem.removeAttribute('src');
        abrir.removeAttribute('href');
        mostrar(abrir, false);
    }

    function renderizar(estado) {
        const pendente = ['pendente', 'aprovar'].includes(estado);
        const erro = ['conflito', 'incompativel', 'substituido', 'ocupado', 'fila', 'indisponivel', 'falhou', 'sessao'].includes(estado);
        const sucesso = estado === 'vinculado';
        dados.estado = estado;
        if (!pendente) {
            controle.parar();
            limparLink();
            tempo.textContent = '';
            codigo = versao = undefined;
        }
        const texto = dados[estado] || dados.indisponivel;
        if (mensagem.textContent !== texto) mensagem.textContent = texto;
        mensagem.className = 'text-sm font-medium ' + (erro ? 'text-rose-700 dark:text-rose-300' :
            sucesso ? 'text-emerald-700 dark:text-emerald-300' : 'text-gray-700 dark:text-gray-200');
        mostrar(buscar('[data-progresso]'), pendente);
        mostrar(botao('verificar'), pendente);
        mostrar(botao('reenviar'), estado === 'aprovar' && Date.now() >= reenvio);
        mostrar(botao('cancelar'), pendente && !!versao);
        mostrar(botao('retomar'), estado === 'substituido' || estado === 'desatualizado');
        mostrar(botao('remover'), sucesso || estado === 'notificacoes' || estado === 'conflito');
        gerar.classList.toggle('tg-primaria', !pendente);
        gerar.classList.toggle('tg-secundaria', pendente);
        mostrar(gerar, !sucesso && !['sessao', 'substituido', 'desatualizado'].includes(estado));
        const rotulo = erro ? gerar.dataset.erro :
            pendente || ['expirado', 'recusado', 'cancelado'].includes(estado) ? gerar.dataset.novo : gerar.dataset.inicial;
        if (gerar.textContent !== rotulo) gerar.textContent = rotulo;
        if ((sucesso || erro) && card.contains(document.activeElement)) mensagem.focus({ preventScroll: true });
    }

    function falha(retryAfter) {
        if (controle.signal.aborted) return;
        if (dados.estado === 'expirado') return;
        if (!['pendente', 'aprovar'].includes(dados.estado)) return renderizar('indisponivel');
        const repetir = controle.falhar(retryAfter);
        mensagem.textContent = repetir ? dados.reconectar : dados.manual;
        mostrar(botao('verificar'), !repetir);
        mostrar(buscar('[data-progresso]'), repetir);
    }

    function mensagemAtual() {
        return { altura: card.offsetHeight, texto: mensagem.textContent };
    }

    async function executar(acao) {
        if (controle.signal.aborted || (ocupado && !(acao === 'gerar' && consultando))) return;
        if (['cancelar', 'reenviar'].includes(acao) && !versao) return;
        if (acao === 'remover' && !await confirmarTelegram(botao(acao), dados.confirmar, dados)) return;
        ocupado = true;
        if (['acompanhar', 'verificar'].includes(acao) && !versao) acao = 'retomar';
        const numero = ++sequencia;
        const consulta = ['retomar', 'acompanhar', 'verificar'].includes(acao);
        consultando = consulta;
        const origem = versao;
        const retomar = acao === 'retomar';
        const url = consulta ? dados.status : acao === 'remover' ? dados.remover : dados.url;
        card.setAttribute('aria-busy', 'true');
        card.querySelectorAll('button').forEach(b => { b.disabled = !(consulta && b === gerar && origem); });
        let anterior;
        try {
            const r = await controle.solicitar(url, {
                acao, codigo: retomar || acao === 'gerar' ? undefined : codigo,
                versao: retomar ? undefined : origem,
                telegram_revisao: acao === 'remover' ? revisao : undefined,
                telegram_versao: acao === 'remover' ? origem : undefined
            });
            if (controle.signal.aborted || numero !== sequencia) return;
            const pendente = ['pendente', 'aprovar'].includes(r.estado);
            if (!pendente || r.estado !== dados.estado || r.link || mensagem.textContent !== dados[r.estado]) {
                anterior = mensagemAtual();
            }
            if (r.desatualizado && pendente) return renderizar('substituido');
            if (pendente && !r.versao) return falha(r.retryAfter);
            if (pendente && origem && !retomar && acao !== 'gerar' && r.versao !== origem) {
                return renderizar('substituido');
            }
            if (!r.estado || !Object.hasOwn(dados, r.estado) || (pendente && !(r.segundos > 0))) {
                return falha(r.retryAfter);
            }
            if (r.estado === 'fila' && codigo) {
                mensagem.textContent = dados.fila;
                mostrar(botao('verificar'), true);
                mostrar(buscar('[data-progresso]'), false);
                return;
            }
            versao = r.versao;
            revisao = r.telegram_revisao || revisao;
            reenvio = Date.now() + (r.reenviar_em || 0) * 1000;
            renderizar(r.estado);
            if (r.desatualizado) mensagem.textContent = dados.desatualizado + ' ' + mensagem.textContent;
            if (r.link && r.segundos && /^https:\/\/t\.me\/\w+\?start=vincular_[\w-]{32}$/.test(r.link)) {
                codigo = new URL(r.link).searchParams.get('start').slice('vincular_'.length);
                abrir.href = r.link;
                mostrar(abrir, true);
                imagem.src = r.qr;
                mostrar(qr, true);
                abrir.focus({ preventScroll: true });
                if (window.matchMedia('(max-width: 767px)').matches) window.location.assign(r.link);
            }
            if (pendente) {
                const semCodigo = r.verificar_fila && !codigo;
                if (semCodigo) {
                    mensagem.textContent = dados.novo;
                    mostrar(buscar('[data-progresso]'), false);
                    reenvio = Infinity;
                } else if (r.falha_envio) mensagem.textContent = dados.envio;
                controle.iniciar(r.segundos, !!r.verificar_fila, !!r.link, semCodigo);
            }
        } catch {
            if (numero !== sequencia) return;
            anterior = mensagemAtual();
            falha();
        } finally {
            if (numero === sequencia) finalizar(anterior, acao);
        }
    }

    function finalizar(anterior, acao) {
        if (anterior && !controle.signal.aborted && (anterior.texto !== mensagem.textContent || anterior.altura !== card.offsetHeight)) {
            transicao(anterior.altura, acao === 'gerar' && codigo ? qr : mensagem);
        }
        ocupado = false;
        card.setAttribute('aria-busy', 'false');
        card.querySelectorAll('button').forEach(b => { b.disabled = false; });
    }

    card.addEventListener('click', e => {
        const acao = e.target.closest('[data-acao]')?.dataset.acao;
        if (acao === 'verificar') controle.verificar();
        else if (acao) executar(acao);
    }, { signal: controle.signal });
    renderizar(inicial || dados.estado);
    transicao(0, card);
    if (['pendente', 'aprovar'].includes(dados.estado)) executar('retomar');
}
