// Uma campanha por painel em foco. O histórico permite alternar entre elas.
import { dom, state } from './config.js';
import { fetchAPI, createModal, showToast } from '../utils.js';
import { escapeHtml } from './formatters.js';
import { sendBulkNotification } from './api.js';

const el = id => document.getElementById(id);
const api = (path, data) => fetchAPI(state.urls.bulkNotifyUrl + path, data ? 'POST' : 'GET', data);
const ativo = status => ['pending', 'running'].includes(status);
const dataLocal = valor => valor ? new Date(valor).toLocaleString() : '—';
const canais = {};
let t, pagina = 1, pesquisa = 0, enviando = false;
let socket, atual, timer, consulta, falhas = 0, versao = 0;
const chave = 'painel.bulk.task';
const pedido = 'painel.bulk.request';

function elemento(tag, texto, classe = '') {
    const no = document.createElement(tag);
    no.className = classe;
    no.textContent = texto;
    return no;
}

function botao(texto, acao, classe = 'bg-gray-200 dark:bg-gray-700') {
    const b = elemento('button', texto, 'btn text-sm disabled:opacity-50 ' + classe);
    b.type = 'button';
    b.onclick = acao;
    return b;
}

export function focarDialogo(modal, fechar) {
    const origem = document.activeElement;
    const focaveis = () => [...modal.querySelectorAll('button:not(:disabled), input, summary')];
    modal.onkeydown = evento => {
        if (evento.key === 'Escape') fechar();
        if (evento.key !== 'Tab') return;
        const lista = focaveis();
        const primeiro = lista[0], ultimo = lista.at(-1);
        if (document.activeElement === (evento.shiftKey ? primeiro : ultimo) ||
                (evento.shiftKey && document.activeElement.classList.contains('modal-body'))) {
            evento.preventDefault();
            (evento.shiftKey ? ultimo : primeiro).focus();
        }
    };
    const observador = new MutationObserver(() => {
        if (modal.classList.contains('hidden')) {
            observador.disconnect();
            origem?.focus();
        }
    });
    observador.observe(modal, { attributes: true, attributeFilter: ['class'] });
    (modal.querySelector('input') || modal.querySelector('.modal-body'))?.focus();
}

function dialogo(titulo, renderizar, acoes = []) {
    const modal = createModal('bulk-dialog', escapeHtml(titulo), '', '');
    modal.querySelector('h3').id = 'bulk-dialog-title';
    const corpo = modal.querySelector('.modal-body');
    corpo.classList.add('space-y-3', 'text-sm');
    corpo.tabIndex = -1;
    renderizar(corpo);
    const fechar = () => modal.classList.add('hidden');
    const rodape = corpo.nextElementSibling;
    rodape.append(botao(t.close, fechar));
    for (const [nome, acao, cor] of acoes) {
        rodape.append(botao(nome, e => {
            e.currentTarget.disabled = true;
            fechar();
            acao();
        }, cor || 'bg-blue-600 text-white'));
    }
    modal.querySelector('.modal-content').scrollTop = 0;
    focarDialogo(modal, fechar);
}

const contadores = n => [
    [t.accepted, n.accepted], [t.partialCount, n.partial], [t.failedCount, n.failed], [t.unknown, n.unknown]
].filter(([, v]) => v != null).map(([k, v]) => k + ' ' + v).join(' · ');

function exemplo(item, canal, valor) {
    if (canal === 'push' && typeof valor === 'object') {
        item.append(elemento('h4', valor.title, 'mt-2 font-bold'), elemento('p', valor.body));
    } else if (canal === 'telegram') {
        // Exibir somente a formatação gerada pelo painel. Nenhuma tag da
        // mensagem ou do perfil é interpretada pelo navegador.
        const texto = elemento('div', '', 'mt-2 whitespace-pre-wrap');
        const entidades = { '&amp;': '&', '&lt;': '<', '&gt;': '>', '&quot;': '"', '&#x27;': "'" };
        let pai = texto;
        for (const parte of valor.split(/(<\/?(?:b|i|code)>)/)) {
            if (/^<(b|i|code)>$/.test(parte)) {
                const filho = elemento(parte.slice(1, -1), '');
                pai.append(filho);
                pai = filho;
            } else if (parte === '</' + pai.localName + '>' && pai !== texto) {
                pai = pai.parentElement;
            } else {
                pai.append(parte.replace(/&(?:amp|lt|gt|quot|#x27);/g, e => entidades[e]));
            }
        }
        item.append(texto);
    } else {
        item.append(elemento('pre', typeof valor === 'string' ? valor : JSON.stringify(valor, null, 2),
            'mt-2 text-xs'));
    }
}

function totais(corpo, dados) {
    const n = dados.totals;
    if (!n?.channels) return corpo.append(elemento('p', t.legacy));
    corpo.append(elemento('p', [t[dados.audience], t.selected + ' ' + n.selected,
        t.eligible + ' ' + n.eligible, t.ignored + ' ' + n.ignored].join(' · '), 'font-semibold'));
    const previa = Boolean(dados.samples);
    if (!previa) corpo.append(elemento('p', t.processed + ' ' + n.processed + ' · ' + contadores(n)));
    for (const [canal, valor] of Object.entries(n.channels)) {
        const item = elemento('div', '', 'rounded-xl p-3 bg-gray-100 dark:bg-gray-900');
        item.append(elemento('strong', canais[canal] + ' · ' + valor.total));
        if (previa) exemplo(item, canal, dados.samples[canal]);
        else item.append(elemento('p', contadores(valor), 'text-xs'));
        corpo.append(item);
    }
    corpo.append(elemento('p', t.note, 'text-xs'));
}

async function revisar(dados) {
    if (enviando) return;
    enviando = dom.sendBulkNotificationBtn.disabled = true;
    dom.sendBulkBtnText.textContent = t.loading;
    try {
        const previa = await api('/preview', dados);
        const acoes = previa.totals.eligible ? [[state.i18n.confirmSendButton, () => enviar(dados, previa)]] : [];
        dialogo(t.preview, corpo => {
            if (dados.parent_id) {
                const n = Object.values(previa.totals.channels).reduce((s, c) => s + c.total, 0);
                corpo.append(elemento('strong', t.attempts + ' ' + n), elemento('p', t.uncertain));
            }
            if (previa.warnings.length) corpo.append(elemento('p',
                t.unavailable + ' ' + previa.warnings.map(v => '{' + v + '}').join(', '),
                'text-amber-800 dark:text-amber-300'));
            if (!previa.totals.eligible) corpo.append(elemento('p', t.noContacts, 'font-bold text-rose-600 dark:text-rose-300'));
            corpo.append(elemento('p', t.example));
            totais(corpo, previa);
        }, acoes);
    } catch (erro) {
        showToast(erro.message || t.error, 'error');
    } finally {
        enviando = dom.sendBulkNotificationBtn.disabled = false;
        dom.sendBulkBtnText.textContent = t.review;
    }
}

export function handleSendBulkNotification() {
    const alvo = document.querySelector('[name=notification_target]:checked').value;
    const dados = { message: el('bulk_message').value, target_audience: alvo, channels: selecionados() };
    if (alvo === 'specific') dados.user_ids = [...state.selectedUserIds];
    return revisar(dados);
}

async function enviar(dados, previa) {
    if (enviando) return;
    enviando = dom.sendBulkNotificationBtn.disabled = true;
    dom.sendBulkBtnText.textContent = state.i18n.sendingBulkNotification;
    try {
        // Se a resposta se perder, repetir a mesma confirmação conserva a chave.
        const anterior = JSON.parse(sessionStorage.getItem(pedido) || 'null');
        const registro = anterior?.confirmation === previa.confirmation ? anterior : {
            confirmation: previa.confirmation,
            idempotency_key: [...crypto.getRandomValues(new Uint32Array(4))].join('-')
        };
        sessionStorage.setItem(pedido, JSON.stringify(registro));
        const resposta = await sendBulkNotification({ ...dados, ...registro });
        if (!resposta?.task_id) throw new Error(t.error);
        sessionStorage.removeItem(pedido);
        if (dados.message === el('bulk_message').value) el('bulk_message').value = '';
        acompanhar(resposta.task_id);
        historico(1);
    } catch (erro) {
        showToast(erro.message || t.error, 'error');
    } finally {
        enviando = dom.sendBulkNotificationBtn.disabled = false;
        dom.sendBulkBtnText.textContent = t.review;
    }
}

function cancelar(id) {
    dialogo(t.cancel, corpo => corpo.append(elemento('p', t.question)), [[t.cancel, async () => {
        try {
            await api('/' + id + '/cancel', { confirm: true });
            if (atual === id) consultar();
            historico(pagina);
        } catch (erro) { showToast(erro.message || t.error, 'error'); }
    }, 'bg-rose-600 text-white']]);
}

function acompanhar(id) {
    clearTimeout(timer);
    atual = id;
    falhas = 0;
    sessionStorage.setItem(chave, id);
    dom.progressContainer.classList.remove('hidden');
    dom.progressText.textContent = t.loading;
    el('bulk-counts').textContent = '';
    dom.progressPercent.textContent = '';
    dom.progressBar.style.width = '0%';
    el('bulk-stop').hidden = false;
    el('bulk-stop').onclick = () => cancelar(id);
    if (socket?.connected) socket.emit('bulk_watch', { task_id: id });
    consultar();
}

function progresso(dados) {
    if (!atual || dados.task_id !== atual) return;
    const fim = !ativo(dados.status);
    const percentual = dados.total ? Math.floor(100 * dados.current / dados.total) : 0;
    dom.progressBar.style.width = percentual + '%';
    dom.progressBar.setAttribute('aria-valuenow', percentual);
    dom.progressBar.className = 'h-2 rounded-full motion-safe:transition-all duration-300 ' +
        (fim ? (dados.status === 'completed' ? 'bg-emerald-600' : 'bg-amber-500') : 'bg-blue-600');
    dom.progressPercent.textContent = percentual + '%';
    dom.progressText.textContent = [dados.cancelling ? t.cancelling : t[dados.status],
        dados.task_id.slice(0, 8), dados.current + '/' + dados.total].join(' · ');
    el('bulk-counts').textContent = contadores(dados.totals);
    el('bulk-stop').hidden = fim || Boolean(dados.cancelling);
    el('bulk-connection').textContent = fim || socket?.connected ? '' : t.offline;
    if (fim) {
        atual = null;
        versao++;
        clearTimeout(timer);
        sessionStorage.removeItem(chave);
        if (socket?.connected) socket.emit('bulk_watch', {});
        showToast(t[dados.status], dados.status === 'completed' ? 'success' :
            (dados.status === 'failed' ? 'error' : 'info'));
        historico(pagina);
    }
}

async function consultar() {
    if (!atual) return;
    clearTimeout(timer);
    const id = atual, numero = ++versao;
    consulta?.abort();
    const controle = consulta = new AbortController();
    const limite = setTimeout(() => controle.abort(), 15000);
    try {
        const dados = await fetchAPI(state.urls.bulkNotifyUrl + '/' + encodeURIComponent(id),
            'GET', null, controle.signal);
        if (numero !== versao) return;
        falhas = 0;
        progresso(dados);
    } catch {
        if (numero !== versao) return;
        falhas++;
        el('bulk-connection').textContent = t.lost;
    } finally {
        clearTimeout(limite);
        if (consulta === controle) consulta = null;
    }
    if (atual === id && numero === versao) {
        const intervalo = falhas ? Math.min(30000, 2000 * 2 ** falhas) : socket?.connected ? 12000 : 3000;
        timer = setTimeout(consultar, intervalo);
    }
}

function reconectar() {
    if (atual) {
        socket.emit('bulk_watch', { task_id: atual });
        consultar();
    }
}

function desconectar() {
    if (!atual) return;
    el('bulk-connection').textContent = t.offline;
    consultar();
}

function evento(dados) {
    if (atual !== dados?.task_id || !atual) return;
    if (ativo(dados.status)) {
        // Uma consulta iniciada antes deste evento pode retornar dados mais antigos.
        versao++;
        clearTimeout(timer);
        progresso(dados);
        timer = setTimeout(consultar, 12000);
    }
    else consultar();
}

const ouvintes = { connect: reconectar, disconnect: desconectar, bulk_notification_start: evento,
    bulk_notification_progress: evento, bulk_notification_error: evento, bulk_notification_end: evento };

export function vincularSocket(conexao) {
    for (const [nome, fn] of Object.entries(ouvintes)) {
        socket?.off?.(nome, fn);
        conexao?.on(nome, fn);
    }
    socket = conexao;
    if (socket?.connected) reconectar();
}

async function detalhes(id) {
    try {
        const dados = await api('/' + id);
        const acoes = [];
        if (ativo(dados.status)) {
            acoes.push([t.watch, () => {
                acompanhar(id);
                dom.progressContainer.scrollIntoView({ block: 'center' });
            }], [t.cancel, () => cancelar(id), 'bg-rose-600 text-white']);
        } else if (dados.retry_count) {
            acoes.push([t.retry + ' (' + dados.retry_count + ')', () => revisar({ parent_id: id })]);
        }
        dialogo(t.details, corpo => {
            corpo.append(elemento('p', t[dados.status] + ' · ' + id, 'font-semibold'),
                elemento('p', t.admin + ' ' + (dados.admin || '—') + ' · ' + dataLocal(dados.created)),
                elemento('p', [t.start + ' ' + dataLocal(dados.started), t.end + ' ' + dataLocal(dados.ended),
                    t.duration + ' ' + (dados.duration == null ? '—' : dados.duration + ' s')].join(' · ')),
                elemento('pre', dados.message || t.retention, 'text-sm'));
            if (dados.parent_id) corpo.append(elemento('p', t.parent + ' ' + dados.parent_id));
            totais(corpo, dados);
            corpo.append(elemento('p', t.uncertain, 'text-xs'));
        }, acoes);
    } catch (erro) { showToast(erro.message || t.error, 'error'); }
}

async function historico(p) {
    const lista = el('bulk-results');
    const busca = ++pesquisa;
    lista.setAttribute('aria-busy', 'true');
    const filtros = new URLSearchParams(new FormData(el('bulk-filter')));
    filtros.set('page', p);
    try {
        const resultado = await api('?' + filtros);
        if (busca !== pesquisa) return;
        pagina = resultado.page;
        lista.replaceChildren();
        for (const item of resultado.items) {
            const linha = botao('', () => detalhes(item.task_id),
                'w-full !grid grid-cols-1 md:grid-cols-[auto_1fr_auto] gap-2 text-left bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700');
            const cor = item.status === 'completed' ? 'bg-emerald-100 text-emerald-900' :
                ativo(item.status) ? 'bg-blue-100 text-blue-900' : 'bg-amber-100 text-amber-900';
            linha.append(elemento('span', t[item.status], 'xp-badge justify-self-start ' + cor),
                elemento('span', item.message || t.retention, 'truncate w-full'),
                elemento('span', dataLocal(item.created), 'text-xs font-normal'),
                elemento('span', [item.task_id.slice(0, 8), ...item.channels.map(c => canais[c]),
                    contadores(item.totals)].filter(Boolean).join(' · '), 'text-xs font-normal md:col-span-3'));
            lista.append(linha);
        }
        if (!resultado.items.length) lista.textContent = t.empty;
        el('bulk-pages').classList.toggle('hidden', !resultado.more && pagina === 1);
        el('bulk-prev').disabled = pagina === 1;
        el('bulk-next').disabled = !resultado.more;
        el('bulk-page').textContent = pagina;
    } catch {
        if (busca === pesquisa) lista.textContent = t.error;
    } finally {
        if (busca === pesquisa) lista.setAttribute('aria-busy', 'false');
    }
}

export function selecionados() {
    return [...el('bulk-channels').querySelectorAll(':checked')].map(c => c.value);
}

async function carregar() {
    el('bulk-reload').classList.add('hidden');
    try {
        const catalogo = await api('/contacts');
        state.allUsersForSelection = catalogo.users.map(u => ({ ...u, id: String(u.id) }));
        for (const campo of el('bulk-channels').querySelectorAll('input')) {
            const motivo = catalogo.channels[campo.value];
            campo.disabled = Boolean(motivo);
            campo.checked = !campo.disabled;
            campo.parentElement.querySelector('small').textContent = motivo || '';
        }
        el('bulk-variables').replaceChildren(...catalogo.variables.map(v => botao('{' + v + '}', () => {
            const campo = el('bulk_message');
            campo.setRangeText('{' + v + '}', campo.selectionStart, campo.selectionEnd, 'end');
            campo.focus();
        }, 'font-mono !text-xs !py-1 !px-2 bg-indigo-50 dark:bg-indigo-950')));
        dom.sendBulkNotificationBtn.disabled = false;
    } catch {
        el('bulk-reload').classList.remove('hidden');
        showToast(state.i18n.errorLoadingUsers, 'error');
    }
}

export function iniciarCampanhas() {
    t = JSON.parse(el('bulk-history').dataset.texts);
    for (const campo of el('bulk-channels').querySelectorAll('input')) {
        canais[campo.value] = campo.parentElement.querySelector('strong').textContent;
    }
    el('bulk-reload').onclick = carregar;
    el('bulk-filter').onsubmit = e => { e.preventDefault(); historico(1); };
    el('bulk-prev').onclick = () => historico(pagina - 1);
    el('bulk-next').onclick = () => historico(pagina + 1);
    carregar();
    historico(1);
    const id = sessionStorage.getItem(chave);
    if (id) acompanhar(id);
    window.addEventListener('pageshow', e => {
        if (e.persisted && atual) consultar();
    });
    window.addEventListener('pagehide', e => {
        clearTimeout(timer);
        versao++;
        consulta?.abort();
        if (!e.persisted) vincularSocket(null);
    });
}
