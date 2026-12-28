// A sala pertence à campanha em foco. Eventos são avisos para reler o
// estado persistido, inclusive quando um provedor devolve a tarefa à fila.
import { dom, state } from './config.js';
import { fetchAPI, showToast } from '../utils.js';

const el = id => document.getElementById(id);
const chave = 'painel.bulk.task';
export const ativo = status => ['pending', 'running'].includes(status);
const finais = ['completed', 'partial', 'failed', 'interrupted', 'cancelled'];
let socket, atual, t, canais, acoes, recolher, limpar, geracao = 0;

function permitirCancelar(permitir) {
    const botao = el('bulk-stop');
    botao.disabled = botao.hidden = !permitir;
    botao.onclick = permitir ? () => acoes.cancelar(atual.id) : null;
    const cancelar = el('bulk-dialog').querySelector('[data-cancelar]');
    if (!permitir && cancelar && cancelar.dataset.cancelar === atual?.id) {
        cancelar.disabled = true;
        cancelar.classList.add('hidden');
    }
}

function resetar() {
    permitirCancelar(false);
    el('bulk-actions').hidden = true;
    el('bulk-details').onclick = null;
    for (const id of ['bulk-counts', 'bulk-connection', 'bulk-wait', 'bulk-test-results']) el(id).replaceChildren();
    dom.progressBar.style.width = '0%';
    dom.progressBar.setAttribute('aria-valuenow', '0');
    dom.progressBar.className = 'h-2 rounded-full bg-blue-600';
    dom.progressPercent.textContent = '0%';
    dom.progressText.textContent = '';
    dom.progressText.className = 'text-xs font-bold text-blue-600 dark:text-blue-400';
}

function dispensar() {
    const numero = geracao;
    const painel = dom.progressContainer;
    painel.inert = true;
    permitirCancelar(false);
    const fechar = () => {
        if (numero !== geracao) return;
        painel.classList.add('hidden');
        resetar();
    };
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) fechar();
    else limpar = setTimeout(fechar, 250);
}

function parar() {
    if (!atual) return;
    clearInterval(atual.relogio);
    clearTimeout(atual.timer);
    clearTimeout(atual.limite);
    atual.consulta?.abort();
    if (socket?.connected) socket.emit('bulk_watch', {});
    if (sessionStorage.getItem(chave) === atual.id) sessionStorage.removeItem(chave);
    atual = null;
}

export function acompanhar(id) {
    geracao++;
    clearTimeout(recolher);
    clearTimeout(limpar);
    parar();
    resetar();
    atual = { id, falhas: 0 };
    sessionStorage.setItem(chave, id);
    dom.progressContainer.classList.remove('hidden');
    dom.progressContainer.inert = false;
    dom.progressText.textContent = t.loading;
    if (socket?.connected) socket.emit('bulk_watch', { task_id: id });
    consultar();
}

function finalizar(dados) {
    permitirCancelar(false);
    parar();
    el('bulk-connection').textContent = el('bulk-wait').textContent = '';
    const sucesso = dados.status === 'completed';
    if (!sucesso || dados.audience === 'test') {
        el('bulk-actions').hidden = false;
        el('bulk-details').onclick = () => acoes.detalhes(dados.task_id);
    }
    if (dados.audience === 'test') {
        for (const [canal, nome] of Object.entries(canais)) {
            const n = dados.totals.channels[canal];
            const resultado = !n ? t.notSelected : n.accepted ? t.providerAccepted :
                n.unknown ? t.unknownReason : n.failed ? t.failed : t.notAttempted;
            const linha = document.createElement('li');
            linha.textContent = nome + ' — ' + resultado;
            el('bulk-test-results').append(linha);
        }
    }
    showToast(t[dados.status], sucesso ? 'success' : dados.status === 'failed' ? 'error' : 'info');
    acoes.atualizar();
    if (sucesso) {
        const numero = geracao;
        recolher = setTimeout(() => { if (numero === geracao) dispensar(); }, 5000);
    }
}

function progresso(dados) {
    if (dados.task_id !== atual.id || !(ativo(dados.status) || finais.includes(dados.status))) return;
    const fim = !ativo(dados.status);
    const cancelando = !fim && (atual.cancelando || dados.cancelling);
    permitirCancelar(!fim && !cancelando);
    clearInterval(atual.relogio);
    const espera = Object.entries(dados.totals?.waiting || {});
    const atualizar = () => {
        el('bulk-wait').textContent = espera.map(([canal, info]) => {
            const segundos = Math.ceil((Date.parse(info.until) - Date.now()) / 1000);
            return [canais[canal], t.delayed + ' ' + info.count,
                segundos > 0 ? t.waiting + ' · ' + segundos + ' s' : t.ready].join(' · ');
        }).join(' / ');
    };
    atualizar();
    if (espera.length) atual.relogio = setInterval(atualizar, 1000);
    const percentual = dados.total ? Math.floor(100 * dados.current / dados.total) : 0;
    const cor = {
        completed: 'bg-emerald-600', cancelled: 'bg-gray-500', partial: 'bg-amber-500',
        failed: 'bg-rose-600', interrupted: 'bg-rose-600'
    };
    dom.progressBar.style.width = percentual + '%';
    dom.progressBar.setAttribute('aria-valuenow', percentual);
    dom.progressBar.className = 'h-2 rounded-full motion-safe:transition-all duration-300 ' + (cor[dados.status] || 'bg-blue-600');
    dom.progressPercent.textContent = percentual + '%';
    dom.progressText.className = 'text-xs font-bold ' + (!fim ? 'text-blue-600 dark:text-blue-400' :
        dados.status === 'completed' ? 'text-emerald-700 dark:text-emerald-300' :
        ['failed', 'interrupted'].includes(dados.status) ? 'text-rose-700 dark:text-rose-300' :
        'text-amber-800 dark:text-amber-300');
    dom.progressText.textContent = [cancelando ? t.cancelling : t[dados.status],
        dados.task_id.slice(0, 8), dados.current + '/' + dados.total].join(' · ');
    el('bulk-counts').textContent = [acoes.contadores(dados.totals), dados.totals.review_required && t.stoppedNote].filter(Boolean).join(' · ');
    el('bulk-connection').textContent = socket?.connected ? '' : t.offline;
    if (fim) finalizar(dados);
}

async function consultar() {
    if (!atual) return;
    const tarefa = atual;
    clearTimeout(tarefa.timer);
    clearTimeout(tarefa.limite);
    tarefa.consulta?.abort();
    const controle = tarefa.consulta = new AbortController();
    tarefa.limite = setTimeout(() => controle.abort(), 15000);
    try {
        const dados = await fetchAPI(state.urls.bulkNotifyUrl + '/' + encodeURIComponent(tarefa.id),
            'GET', null, controle.signal);
        if (atual !== tarefa || tarefa.consulta !== controle) return;
        tarefa.falhas = 0;
        progresso(dados);
    } catch {
        if (atual !== tarefa || tarefa.consulta !== controle) return;
        tarefa.falhas++;
        el('bulk-connection').textContent = t.lost;
    } finally {
        if (atual === tarefa && tarefa.consulta === controle) {
            clearTimeout(tarefa.limite);
            tarefa.consulta = null;
            tarefa.verificandoFim = false;
            const intervalo = tarefa.falhas ? Math.min(30000, 2000 * 2 ** tarefa.falhas) : socket?.connected ? 12000 : 3000;
            tarefa.timer = setTimeout(consultar, intervalo);
        }
    }
}

export function solicitarCancelamento(id) {
    const tarefa = atual;
    if (tarefa?.id !== id) return () => {};
    tarefa.cancelando = true;
    permitirCancelar(false);
    dom.progressText.textContent = t.cancelling;
    return () => {
        if (atual !== tarefa) return;
        tarefa.cancelando = false;
        consultar();
    };
}

function reconectar() {
    if (!atual) return;
    if (socket.connected) socket.emit('bulk_watch', { task_id: atual.id });
    else el('bulk-connection').textContent = t.offline;
    consultar();
}

function evento(dados) {
    if (!atual || atual.id !== dados?.task_id || atual.verificandoFim) return;
    if (finais.includes(dados.status)) {
        permitirCancelar(false);
        atual.verificandoFim = true;
        consultar();
    } else if (ativo(dados.status) && !atual.consulta && Date.now() >= (atual.proximo || 0)) {
        atual.proximo = Date.now() + 1500;
        consultar();
    }
}

const ouvintes = { connect: reconectar, disconnect: reconectar, bulk_notification_start: evento,
    bulk_notification_progress: evento, bulk_notification_error: evento, bulk_notification_end: evento };

export function vincularSocket(conexao) {
    for (const [nome, fn] of Object.entries(ouvintes)) {
        socket?.off?.(nome, fn);
        conexao?.on(nome, fn);
    }
    socket = conexao;
    if (socket?.connected) reconectar();
}

export function iniciarProgresso(textos, nomes, funcoes) {
    t = textos;
    canais = nomes;
    acoes = funcoes;
    el('bulk-dismiss').onclick = () => {
        clearTimeout(recolher);
        dispensar();
        dom.sendBulkNotificationBtn.focus();
    };
    const id = sessionStorage.getItem(chave);
    if (id) acompanhar(id);
    window.addEventListener('pageshow', e => {
        if (e.persisted && sessionStorage.getItem(chave)) acompanhar(sessionStorage.getItem(chave));
    });
    window.addEventListener('pagehide', e => {
        const id = atual?.id;
        parar();
        if (id) sessionStorage.setItem(chave, id);
        if (!e.persisted) vincularSocket(null);
    });
}
