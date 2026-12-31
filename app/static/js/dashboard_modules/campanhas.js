// Uma campanha por painel em foco. O histórico permite alternar entre elas.
import { acompanhar, ativo, iniciarProgresso, solicitarCancelamento } from './progresso_campanha.js';
export { vincularSocket } from './progresso_campanha.js';
import { dom, state } from './config.js';
import { fetchAPI, createModal, showToast } from '../utils.js';
import { escapeHtml } from './formatters.js';
import { sendBulkNotification } from './api.js';

const el = id => document.getElementById(id);
const api = (path, data) => fetchAPI(state.urls.bulkNotifyUrl + path, data ? 'POST' : 'GET', data);
let filtrosHistorico = [], versaoModal = 0;
const dataLocal = valor => valor ? new Date(valor).toLocaleString() : '—';
const canais = {};
let t, pagina = 1, pesquisa = 0, enviando = false;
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
    const focaveis = () => [...modal.querySelectorAll('button:not(:disabled), input, select, summary')]
        .filter(campo => campo.getClientRects().length);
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

function dialogo(titulo, renderizar, acoes = [], origem) {
    versaoModal++;
    const modal = createModal('bulk-dialog', escapeHtml(titulo), '', '', origem);
    modal.querySelector('.modal-content').classList.add('sm:!max-w-3xl');
    modal.querySelector('h3').id = 'bulk-dialog-title';
    const corpo = modal.querySelector('.modal-body');
    corpo.classList.add('space-y-3', 'text-sm');
    corpo.tabIndex = -1;
    renderizar(corpo);
    const fechar = () => modal.classList.add('hidden');
    const rodape = corpo.nextElementSibling;
    rodape.append(botao(t.close, fechar));
    for (const [nome, acao, cor] of acoes) {
        const controle = botao(nome, e => {
            e.currentTarget.disabled = true;
            fechar();
            queueMicrotask(acao);
        }, cor || 'bg-blue-600 text-white');
        if (nome === t.cancel) controle.dataset.cancelar = '';
        rodape.append(controle);
    }
    modal.querySelector('.modal-content').scrollTop = 0;
    (corpo.querySelector('input:enabled') || corpo).focus({ preventScroll: true });
    return modal;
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

// Pictogramas lineares no mesmo estilo dos controles do painel.
function icone(tipo) {
    const formas = {
        telegram: 'M3 11 21 3l-6 18-4-8-8-2Zm8 2L21 3',
        whatsapp: 'M4 16a9 9 0 1 1 4 4l-5 1 1-5ZM8 10h8m-8 4h5',
        discord: 'M3 4h14v11H9l-5 4V4Zm17 5v11l-4-2h-4',
        webhook: 'M9 15l6-6M8 10l-3 3a4 4 0 0 0 6 6l3-3m2-2 3-3a4 4 0 0 0-6-6l-3 3',
        push: 'M5 16h14l-1-4V9a6 6 0 0 0-12 0v3l-1 4Zm5 3q2 3 4 0',
        accepted: 'M4 12l5 5L20 6', failed: 'M6 6l12 12M6 18 18 6',
        unknown: 'M8 8a4 4 0 1 1 6 3q-2 1-2 4m0 4h.01',
        cancelled: 'M6 6h12v12H6z'
    };
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const path = document.createElementNS(ns, 'path');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('class', 'w-4 h-4 shrink-0');
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '2');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    path.setAttribute('d', formas[tipo] || 'M12 3a9 9 0 1 1-.01 0M12 7v5l3 2');
    svg.append(path);
    return svg;
}

function indicadores(corpo, dados) {
    const n = dados.totals;
    const grade = elemento('dl', '', 'bulk-metrics');
    const envios = Object.values(n.channels).reduce((s, c) => s + c.total, 0)
        + Math.max(0, (dados.telegram_parts || 1) - 1) * (n.channels.telegram?.total || 0);
    const campos = [[t.selected, n.selected], [t.eligible, n.eligible, 'text-emerald-700 dark:text-emerald-300'],
        [t.ignored, n.no_contact ?? n.ignored], [t.missing, n.missing || 0],
        ...(n.changed ? [[t.changed, n.changed, 'text-amber-800 dark:text-amber-300']] : []),
        [t.planned, envios, 'text-indigo-700 dark:text-indigo-300']];
    for (const [nome, valor, cor] of campos) {
        const item = elemento('div', '', 'rounded-xl bg-gray-100 dark:bg-gray-900 p-3 flex flex-col justify-between');
        item.append(elemento('dt', nome, 'text-xs font-medium'),
            elemento('dd', valor, 'text-xl font-bold tabular-nums ' + (cor || 'text-gray-900 dark:text-white')));
        grade.append(item);
    }
    corpo.append(grade);
    if (n.changed) {
        const porCanal = Object.entries(n.changed_channels).map(([c, v]) => canais[c] + ' ' + v);
        corpo.append(elemento('p', t.changedNote + ' ' + porCanal.join(' · '), 'bulk-warning'));
    }
}

function totais(corpo, dados) {
    const n = dados.totals;
    if (n?.review_required) corpo.append(elemento('p', t.stoppedNote, 'bulk-warning'));
    if (!n?.channels) return corpo.append(elemento('p', t.legacy));
    const previa = Boolean(dados.samples);
    corpo.append(elemento('p', t[dados.audience], 'font-semibold'));
    indicadores(corpo, dados);
    if (previa && dados.characters != null) {
        corpo.append(elemento('p', t.characters + ' ' + dados.characters + ' · ' + t.estimate + ' ' +
            dados.estimated_seconds + ' s', 'text-xs'));
        const afetadas = n.affected || n.variables || {};
        if (Object.keys(afetadas).length) corpo.append(elemento('p', t.affected + ' · ' +
            Object.entries(afetadas).map(([k, v]) => '{' + k + '} ' + v).join(' · ')));
    }
    if (!previa) corpo.append(elemento('p', t.processed + ' ' + n.processed + ' · ' + contadores(n)));
    if (previa) corpo.append(elemento('h4', t.example, 'font-semibold'));
    for (const [canal, valor] of Object.entries(n.channels)) {
        const item = elemento('div', '', 'rounded-xl p-3 bg-gray-100 dark:bg-gray-900');
        const cabecalho = elemento('div', '', 'flex flex-wrap items-center gap-2');
        cabecalho.append(icone(canal), elemento('strong', canais[canal], 'text-gray-900 dark:text-gray-100'),
            elemento('span', t.recipients + ' ' + valor.total, 'ml-auto text-xs font-semibold'));
        item.append(cabecalho);
        if (previa) {
            const aviso = 'mt-1 text-xs font-semibold text-amber-900 dark:text-amber-200';
            const privados = dados.privacy?.[canal];
            if (privados?.length || n.incompatible?.[canal]) {
                item.classList.add('border', 'border-amber-500');
                item.append(elemento('p', t.incompatible + ' ' + (n.incompatible?.[canal] || 0), aviso));
                if (privados?.length) item.append(elemento('p', t.privacy + ' · ' +
                    privados.map(v => '{' + v + '}').join(', '), aviso));
            }
            if (canal === 'push' && dados.push_summary) item.append(elemento('p', t.protectedPush, aviso));
            if (dados.truncated?.includes(canal)) item.append(elemento('p', t.truncated, aviso));
            if (!valor.total) item.append(elemento('p', t.noContacts, aviso));
            const partes = canal === 'telegram' && dados.telegram_parts ? ' · ' + t.parts + ' ' + dados.telegram_parts : '';
            item.append(elemento('p', t.limits[canal] + partes, 'text-xs mt-1'));
            exemplo(item, canal, dados.samples[canal]);
        }
        else item.append(elemento('p', contadores(valor), 'text-xs'));
        corpo.append(item);
    }
    corpo.append(elemento('p', t.note, 'text-xs'));
}

async function revisar(dados) {
    if (enviando) return;
    const token = versaoModal, edicao = versaoMensagem;
    enviando = dom.sendBulkNotificationBtn.disabled = el('bulk-test').disabled = true;
    dom.sendBulkBtnText.textContent = t.loading;
    try {
        const previa = await api('/preview', dados);
        if (token !== versaoModal || !el('userSelectionModal').classList.contains('hidden')) return;
        if (!previa.totals.eligible && !dados.test) expandir(true);
        const acao = dados.resume ? t.reviewResume : dados.parent_id ? t.reviewRetry : state.i18n.confirmSendButton;
        const confirmar = dados.test ? t.testConfirm : previa.review ? t.reduced : acao;
        const acoes = previa.totals.eligible ? [[confirmar, () => enviar(dados, previa, edicao)]] : [];
        const titulo = dados.test ? t.test : dados.resume ? t.resume : dados.parent_id ? t.retry : t.preview;
        // O botão perde o foco ao ser desabilitado durante a consulta da prévia.
        const origem = dados.test ? el('bulk-test') : dados.parent_id ? undefined : dom.sendBulkNotificationBtn;
        const modal = dialogo(titulo, corpo => {
            if (dados.test) {
                corpo.append(elemento('p', t.testNote, 'font-bold'));
                for (const [canal, destino] of Object.entries(previa.destinations)) {
                    corpo.append(elemento('p', canais[canal] + ' · ' + destino));
                }
            }
            if (previa.review) corpo.append(elemento('p', t.reviewNote, 'bulk-warning'));
            if (dados.parent_id) {
                const n = Object.values(previa.totals.channels).reduce((s, c) => s + c.total, 0);
                corpo.append(elemento('strong', (dados.resume ? t.resume : t.attempts) + ' ' + n), elemento('p', t.uncertain));
            }
            if (previa.warnings.length) corpo.append(elemento('p',
                t.unavailable + ' ' + previa.warnings.map(v => '{' + v + '}').join(', '),
                'text-amber-800 dark:text-amber-300'));
            if (!previa.totals.eligible && !Object.keys(previa.totals.channels).length) corpo.append(elemento('p', t.noContacts, 'font-bold text-rose-600 dark:text-rose-300'));
            totais(corpo, previa);
        }, acoes, origem);
        if (dados.test && dados.channels.some(c => ['discord', 'webhook'].includes(c))) {
            const confirmar = modal.querySelector('.modal-body + div button:last-child');
            confirmar.disabled = true;
            const rotulo = elemento('label', '', 'bulk-warning flex gap-2 items-center');
            const campo = elemento('input', '', 'shrink-0');
            campo.type = 'checkbox';
            campo.onchange = () => {
                dados.confirm_shared = campo.checked;
                confirmar.disabled = !campo.checked;
            };
            rotulo.append(campo, t.shared);
            modal.querySelector('.modal-body').prepend(rotulo);
        }
    } catch (erro) {
        if (!dados.test) expandir(true);
        showToast(erro.message || t.error, 'error');
    } finally {
        enviando = el('bulk-test').disabled = false;
        dom.sendBulkNotificationBtn.disabled = !carregado;
        dom.sendBulkBtnText.textContent = t.review;
    }
}

export function handleSendBulkNotification() {
    const alvo = document.querySelector('[name=notification_target]:checked').value;
    const dados = { message: el('bulk_message').value, target_audience: alvo, channels: selecionados() };
    if (!dados.channels.length) {
        expandir(true);
        el('bulk-toggle').focus();
        return showToast(t.choose, 'error');
    }
    if (alvo === 'specific') dados.user_ids = [...state.selectedUserIds];
    return revisar(dados);
}

async function enviar(dados, previa, edicao) {
    if (enviando) return;
    enviando = dom.sendBulkNotificationBtn.disabled = el('bulk-test').disabled = true;
    dom.sendBulkBtnText.textContent = state.i18n.sendingBulkNotification;
    try {
        // Se a resposta se perder, repetir a mesma confirmação conserva a chave.
        const anterior = JSON.parse(sessionStorage.getItem(pedido) || 'null');
        const registro = anterior?.confirmation === previa.confirmation ? anterior : {
            confirmation: previa.confirmation,
            idempotency_key: [...crypto.getRandomValues(new Uint32Array(4))].join('-')
        };
        sessionStorage.setItem(pedido, JSON.stringify(registro));
        const resposta = dados.test ? await api('/test', { ...dados, ...registro, confirm: true }) :
            await sendBulkNotification({ ...dados, ...registro, acknowledge: Boolean(previa.review) });
        if (!resposta?.task_id) throw new Error(t.error);
        sessionStorage.removeItem(pedido);
        if (!dados.test && dados.message === el('bulk_message').value && edicao === versaoMensagem) {
            el('bulk_message').value = '';
            contar();
        }
        acompanhar(resposta.task_id);
        historico(pagina);
    } catch (erro) {
        showToast(erro.message || t.error, 'error');
    } finally {
        enviando = el('bulk-test').disabled = false;
        dom.sendBulkNotificationBtn.disabled = !carregado;
        dom.sendBulkBtnText.textContent = t.review;
    }
}

function cancelar(id, voltar = false) {
    const modal = dialogo(t.cancel, corpo => corpo.append(elemento('p', t.question)), [[t.cancel, async () => {
        const atualizar = solicitarCancelamento(id);
        const token = versaoModal;
        try {
            await api('/' + id + '/cancel', { confirm: true });
            if (voltar && token === versaoModal && el('userSelectionModal').classList.contains('hidden')) abrirHistorico();
        } catch (erro) { showToast(erro.message || t.error, 'error'); }
        finally { atualizar(); }
    }, 'bg-rose-600 text-white']]);
    modal.querySelector('[data-cancelar]').dataset.cancelar = id;
}

async function detalhes(id, voltar = false) {
    const token = ++versaoModal;
    try {
        const dados = await api('/' + id);
        if (token !== versaoModal || !el('userSelectionModal').classList.contains('hidden')) return;
        const acoes = [];
        if (ativo(dados.status)) {
            acoes.push([t.watch, () => {
                acompanhar(id);
                dom.progressText.tabIndex = -1;
                dom.progressText.focus({ preventScroll: true });
                dom.progressContainer.scrollIntoView({ block: 'center' });
            }]);
            if (!dados.cancelling) acoes.push([t.cancel, () => cancelar(id, voltar), 'bg-rose-600 text-white']);
        }
        if (dados.resume_count) {
            acoes.push([t.resume + ' (' + dados.resume_count + ')', () => revisar({ parent_id: id, resume: true })]);
        }
        if (dados.retry_count) {
            acoes.push([t.retry + ' (' + dados.retry_count + ')', () => revisar({ parent_id: id })]);
        }
        if (voltar) acoes.push([t.history, abrirHistorico, 'bg-gray-200 dark:bg-gray-700']);
        const modal = dialogo(t.details, corpo => {
            corpo.append(elemento('p', t[dados.status] + ' · ' + id, 'font-semibold'),
                elemento('p', t.admin + ' ' + (dados.admin || '—') + ' · ' + dataLocal(dados.created)),
                elemento('p', [t.start + ' ' + dataLocal(dados.started), t.end + ' ' + dataLocal(dados.ended),
                    t.duration + ' ' + (dados.duration == null ? '—' : dados.duration + ' s')].join(' · ')),
                elemento('pre', dados.message || t.retention, 'text-sm'));
            if (dados.parent_id) corpo.append(botao(t.parent + ' · ' + dados.parent_id.slice(0, 8),
                () => detalhes(dados.parent_id, voltar)));
            totais(corpo, dados);
            if (dados.resume_count === 0) corpo.append(elemento('p', t.cannotResume, 'text-sm'));
            if (dados.expired) corpo.append(elemento('p', t.expired, 'bulk-warning'));
            else diario(corpo, id);
            corpo.append(elemento('p', t.uncertain, 'text-xs'));
        }, acoes);
        const controle = modal.querySelector('[data-cancelar]');
        if (controle) controle.dataset.cancelar = id;
    } catch (erro) { showToast(erro.message || t.error, 'error'); }
}

async function historico(p) {
    const lista = el('bulk-results');
    if (!lista || el('bulk-dialog').classList.contains('hidden')) return;
    const busca = ++pesquisa;
    lista.textContent = t.loading;
    el('bulk-pages').classList.add('hidden');
    lista.setAttribute('aria-busy', 'true');
    const filtros = new URLSearchParams(new FormData(el('bulk-filter')));
    filtrosHistorico = [...filtros];
    filtros.set('page', p);
    try {
        const resultado = await api('?' + filtros);
        if (busca !== pesquisa || !lista.isConnected) return;
        pagina = resultado.page;
        lista.replaceChildren();
        for (const item of resultado.items) {
            const linha = botao('', () => detalhes(item.task_id, true),
                'w-full !grid grid-cols-1 md:grid-cols-[auto_1fr_auto] gap-2 text-left bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700');
            const cor = corEstado(item.status);
            linha.append(elemento('span', t[item.status], 'xp-badge justify-self-start ' + cor),
                elemento('span', item.message || t.retention, 'truncate w-full'),
                elemento('span', dataLocal(item.created), 'text-xs font-normal'),
                elemento('span', [item.parent_id ? t.child : t.parent, item.task_id.slice(0, 8), ...item.channels.map(c => canais[c]),
                    contadores(item.totals)].filter(Boolean).join(' · '), 'text-xs font-normal md:col-span-3'));
            lista.append(linha);
        }
        if (!resultado.items.length) lista.textContent = t.empty;
        el('bulk-pages').classList.toggle('hidden', !resultado.more && pagina === 1);
        el('bulk-prev').disabled = pagina === 1;
        el('bulk-next').disabled = !resultado.more;
        el('bulk-page').textContent = pagina;
    } catch {
        if (busca === pesquisa) lista.replaceChildren(elemento('p', t.error), botao(t.tryAgain, () => historico(p)));
    } finally {
        if (busca === pesquisa) lista.setAttribute('aria-busy', 'false');
    }
}

export function selecionados() {
    return [...el('bulk-channels').querySelectorAll(':checked')].map(c => c.value);
}

function expandir(aberto) {
    el('bulk-toggle').setAttribute('aria-expanded', String(aberto));
    el('bulk-options').inert = !aberto;
}

function resumoCanais() {
    const lista = selecionados();
    el('bulk-channel-count').textContent = lista.length + ' ' + (lista.length === 1 ? t.oneChannel : t.selectedChannels);
    el('bulk-summary').textContent = lista.map(c => canais[c]).join(' · ') || t.choose;
}

let carregado = false;
async function carregar() {
    const atualizar = el('bulk-reload');
    atualizar.disabled = true;
    const rotulo = atualizar.textContent;
    atualizar.textContent = t.loading;
    try {
        const catalogo = await api(carregado ? '/contacts?refresh=1' : '/contacts');
        state.allUsersForSelection = catalogo.users.map(u => ({ ...u, id: String(u.id) }));
        const ids = new Set(state.allUsersForSelection.map(u => u.id));
        for (const id of state.selectedUserIds) if (!ids.has(id)) state.selectedUserIds.delete(id);
        const n = state.selectedUserIds.size;
        el('target-specific-count').textContent = n ? ' (' + n + ' ' + state.i18n.selected + ')' : '';
        for (const campo of el('bulk-channels').querySelectorAll('input')) {
            const motivo = catalogo.channels[campo.value];
            campo.disabled = Boolean(motivo);
            const push = campo.value === 'push' && catalogo.push;
            campo.checked = !campo.disabled && (carregado ? campo.checked : !push || push.users > 0);
            const info = push && (push.devices ? [t.available, push.users + ' ' + t.subscribers,
                push.devices + ' ' + t.devices].join(' · ') : t.noDevices);
            campo.parentElement.querySelector('small').textContent = motivo || info || t.available;
        }
        configurarPlaceholders(catalogo.placeholders);
        carregado = true;
        resumoCanais();
        dom.sendBulkNotificationBtn.disabled = enviando;
    } catch {
        expandir(true);
        showToast(state.i18n.errorLoadingUsers, 'error');
    } finally {
        atualizar.disabled = false;
        atualizar.textContent = rotulo;
    }
}

const classeCampo = 'w-full min-w-0 mt-1 p-2 rounded-lg border bg-white dark:bg-gray-900 border-gray-300 dark:border-gray-600';
const discreto = 'bg-indigo-50 text-indigo-800 dark:bg-indigo-900/50 dark:text-indigo-200';

function configurarPlaceholders(lista) {
    const abrir = el('bulk-placeholders');
    abrir.disabled = !lista?.length;
    abrir.onclick = () => {
        const campo = el('bulk_message');
        const inicio = campo.selectionStart, fim = campo.selectionEnd;
        dialogo(t.placeholderTitle, corpo => {
            const busca = elemento('input', '', classeCampo);
            busca.type = 'search';
            busca.placeholder = t.search;
            busca.setAttribute('aria-label', t.search);
            const resultados = elemento('div', '', 'space-y-3');
            corpo.append(busca, resultados);
            const normalizar = texto => texto.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
            function filtrar() {
                resultados.replaceChildren();
                let categoria;
                for (const v of lista) {
                    const texto = '{' + v.name + '}';
                    if (!normalizar([texto, v.description, v.category, v.example].join(' ')).includes(normalizar(busca.value))) continue;
                    if (categoria !== v.category) {
                        categoria = v.category;
                        resultados.append(elemento('h4', categoria, 'font-bold text-indigo-700 dark:text-indigo-300'));
                    }
                    const linha = elemento('div', '', 'rounded-xl p-3 bg-gray-100 dark:bg-gray-900 flex flex-wrap items-center gap-2');
                    const info = elemento('div', '', 'flex-1 min-w-[10rem]');
                    info.append(elemento('code', texto, 'font-bold'), elemento('p', v.description),
                        elemento('p', v.example, 'text-xs font-semibold'), elemento('small', v.restriction));
                    const inserir = botao(t.insert, () => {
                        if (campo.value.length - (fim - inicio) + texto.length > campo.maxLength) {
                            showToast(t.tooLong, 'error');
                            return;
                        }
                        campo.setRangeText(texto, inicio, fim, 'end');
                        contar();
                        el('bulk-dialog').classList.add('hidden');
                        queueMicrotask(() => campo.focus());
                    }, discreto);
                    const copiar = botao(t.copy, async () => {
                        try {
                            await navigator.clipboard.writeText(texto);
                            showToast(t.copied);
                        } catch { showToast(t.copyError, 'error'); }
                    });
                    const acoes = elemento('div', '', 'flex gap-2');
                    acoes.append(inserir, copiar);
                    linha.append(info, acoes);
                    resultados.append(linha);
                }
                if (!categoria) resultados.textContent = t.noItems;
            }
            busca.oninput = filtrar;
            filtrar();
        });
    };
}

function teste() {
    dialogo(t.testTitle, async corpo => {
        corpo.textContent = t.loading;
        let opcoes;
        try {
            opcoes = await api('/test/channels');
        } catch {
            corpo.replaceChildren(elemento('p', t.error), botao(t.tryAgain, teste));
            return;
        }
        if (!corpo.isConnected || el('bulk-dialog').classList.contains('hidden')) return;
        corpo.replaceChildren(elemento('p', t.testNote));
        const campos = {};
        const telefone = elemento('input', '', classeCampo);
        telefone.type = 'tel';
        telefone.autocomplete = 'off';
        telefone.maxLength = 32;
        const dispositivo = elemento('select', '', classeCampo);
        for (const a of opcoes.devices) dispositivo.add(new window.Option(a.label, a.id));
        for (const [canal, nome] of Object.entries(canais)) {
            const motivo = opcoes.channels[canal];
            const linha = elemento('div', '', 'rounded-xl bg-gray-100 dark:bg-gray-900 p-3');
            const rotulo = elemento('label', '', 'flex items-center gap-2');
            const campo = campos[canal] = elemento('input', '', 'w-4 h-4 accent-indigo-600');
            campo.type = 'checkbox';
            campo.value = canal;
            campo.disabled = Boolean(motivo);
            rotulo.append(campo, icone(canal), elemento('strong', nome));
            linha.append(rotulo, elemento('small', motivo || opcoes.destinations[canal] || t.available));
            if (!motivo && ['whatsapp', 'push'].includes(canal)) {
                const detalhe = elemento('label', canal === 'push' ? t.device : t.phone, 'mt-2');
                detalhe.hidden = true;
                detalhe.append(canal === 'push' ? dispositivo : telefone);
                linha.append(detalhe);
                campo.onchange = () => { detalhe.hidden = !campo.checked; };
            }
            corpo.append(linha);
        }
        if (Object.values(campos).every(c => c.disabled)) {
            corpo.append(elemento('p', t.noChannels, 'bulk-warning'));
            return;
        }
        const avancar = botao(t.testPreview, () => {
            const channels = Object.keys(campos).filter(c => campos[c].checked);
            const dados = { message: el('bulk_message').value, test: true, channels };
            if (campos.whatsapp.checked) dados.phone = telefone.value;
            if (campos.push.checked) dados.device_id = Number(dispositivo.value);
            revisar(dados);
        }, 'bg-blue-600 text-white');
        avancar.disabled = true;
        corpo.onchange = () => {
            avancar.disabled = !Object.values(campos).some(c => c.checked) ||
                (campos.whatsapp.checked && !telefone.value.trim());
        };
        telefone.oninput = corpo.onchange;
        corpo.nextElementSibling.append(avancar);
    });
}

function abrirHistorico() {
    dialogo(t.history, corpo => {
        corpo.append(el('bulk-history-template').content.cloneNode(true));
        const form = el('bulk-filter');
        for (const [nome, valor] of filtrosHistorico) form.elements[nome].value = valor;
        form.onsubmit = e => { e.preventDefault(); historico(1); };
        el('bulk-prev').onclick = () => historico(pagina - 1);
        el('bulk-next').onclick = () => historico(pagina + 1);
        corpo.nextElementSibling.append(botao(t.refresh, () => historico(pagina), discreto));
    });
    el('bulk-dialog').querySelector('.modal-content').classList.replace('sm:!max-w-3xl', 'sm:!max-w-5xl');
    historico(pagina);
}

let versaoMensagem = 0;
function contar() {
    versaoMensagem++;
    el('bulk-length').textContent = el('bulk_message').value.length + ' / 8000';
}

export function iniciarCampanhas() {
    t = JSON.parse(el('bulk-history-template').dataset.texts);
    el('bulk_message').oninput = contar;
    el('bulk-test').onclick = teste;
    el('bulk-open-history').onclick = abrirHistorico;
    el('bulk-toggle').onclick = () => expandir(el('bulk-options').inert);
    el('bulk-channels').onchange = resumoCanais;
    for (const campo of el('bulk-channels').querySelectorAll('input')) {
        canais[campo.value] = campo.parentElement.querySelector('strong').textContent;
    }
    el('bulk-reload').onclick = carregar;
    const modal = el('bulk-dialog');
    new MutationObserver(() => {
        if (!modal.classList.contains('hidden')) return;
        versaoModal++;
        pesquisa++;
        modal.replaceChildren();
    }).observe(modal, { attributes: true, attributeFilter: ['class'] });
    carregar();
    iniciarProgresso(t, canais, { cancelar, detalhes, contadores, atualizar: () => historico(pagina) });
}

function corEstado(estado) {
    if (['completed', 'accepted'].includes(estado)) return 'bg-emerald-100 text-emerald-900';
    if (['failed', 'interrupted', 'unknown'].includes(estado)) return 'bg-rose-100 text-rose-900';
    if (['running', 'processing'].includes(estado)) return 'bg-blue-100 text-blue-900';
    if (estado === 'cancelled') return 'bg-gray-200 text-gray-900';
    return 'bg-amber-100 text-amber-900';
}

function diario(corpo, id) {
    const painel = elemento('details', '', 'border-t border-gray-200 dark:border-gray-600 pt-3');
    painel.append(elemento('summary', t.deliveries, 'cursor-pointer font-bold text-indigo-700 dark:text-indigo-300'));
    corpo.append(painel);
    painel.ontoggle = () => {
        if (!painel.open) return;
        painel.ontoggle = null;
        const form = elemento('form', '', 'grid grid-cols-1 sm:grid-cols-2 gap-2 mt-3');
        const campo = 'border px-2 py-2 bg-white rounded-lg border-gray-300 dark:border-gray-600 dark:bg-gray-900 min-w-0 w-full text-sm';
        const busca = elemento('input', '', campo + ' sm:col-span-2');
        busca.name = 'q';
        busca.placeholder = t.query;
        busca.setAttribute('aria-label', t.query);
        form.append(busca);
        function filtro(nome, rotulo, opcoes) {
            const select = elemento('select', '', campo);
            select.name = nome;
            select.setAttribute('aria-label', rotulo);
            select.add(new window.Option(rotulo, ''));
            for (const [k, v] of Object.entries(opcoes)) select.add(new window.Option(v, k));
            form.append(select);
        }
        filtro('channel', t.allChannels, canais);
        const estados = ['pending', 'processing', 'waiting', 'accepted', 'failed', 'unknown', 'cancelled'];
        filtro('status', t.allStates, Object.fromEntries(estados.map(k => [k, t[k]])));
        const aplicar = botao(t.filter);
        aplicar.type = 'submit';
        form.append(aplicar, botao(t.clear, () => {
            form.reset();
            buscar(1);
            busca.focus();
        }));
        const lista = elemento('div', '', 'mt-3 space-y-2');
        lista.setAttribute('role', 'status');
        const nav = elemento('div', '', 'flex items-center flex-wrap justify-center gap-2 mt-3');
        painel.append(form, lista, nav);
        let versaoBusca = 0;
        async function buscar(paginaDiario) {
            const n = ++versaoBusca;
            const params = new URLSearchParams(new FormData(form));
            params.set('page', paginaDiario);
            lista.textContent = t.loading;
            lista.setAttribute('aria-busy', 'true');
            nav.replaceChildren();
            try {
                const dados = await api('/' + encodeURIComponent(id) + '/deliveries?' + params);
                if (versaoBusca !== n || !lista.isConnected) return;
                const filtros = elemento('div', '', 'flex gap-2 flex-wrap');
                for (const [k, v] of Object.entries(dados.counts)) {
                    const ativo = form.elements.status.value === k;
                    const controle = botao(t[k] + ' ' + v, () => {
                        form.elements.status.value = ativo ? '' : k;
                        buscar(1);
                        form.elements.status.focus();
                    }, 'xp-badge !py-2 ' + corEstado(k));
                    controle.setAttribute('aria-pressed', String(ativo));
                    controle.prepend(icone(k));
                    filtros.append(controle);
                }
                lista.replaceChildren(filtros);
                if (!dados.items.length) {
                    lista.append(elemento('p', dados.expired ? t.expired : t.noItems, 'rounded-lg p-3 text-center'));
                    return;
                }
                for (const item of dados.items) {
                    const linha = elemento('div', '', 'bg-gray-100 dark:bg-gray-900 rounded-lg p-3 space-y-1');
                    const motivo = item.reason === 'uncertain' ? t.unknownReason : t[item.reason];
                    const topo = elemento('div', '', 'flex flex-wrap items-center justify-between gap-2');
                    const badge = elemento('span', t[item.status], 'xp-badge ' + corEstado(item.status));
                    badge.prepend(icone(item.status));
                    topo.append(elemento('strong', item.username + ' · ' + canais[item.channel]), badge);
                    linha.append(topo,
                        elemento('p', [dataLocal(item.attempted), t.attempt + ' ' + (item.attempts ?? '—'),
                            motivo, item.reserved && t.retryMark].filter(Boolean).join(' · '), 'text-xs'));
                    lista.append(linha);
                }
                if (paginaDiario > 1) nav.append(botao(t.prev, () => buscar(paginaDiario-1)));
                nav.append(elemento('span', t.page + ' ' + paginaDiario + ' / ' + dados.pages +
                    ' · ' + t.records + ' ' + dados.total, 'text-xs font-semibold'));
                if (dados.more) nav.append(botao(t.next, () => buscar(paginaDiario+1)));
            } catch {
                if (versaoBusca === n) lista.textContent = t.error;
            } finally {
                if (versaoBusca === n) lista.removeAttribute('aria-busy');
            }
        }
        form.onsubmit = e => { e.preventDefault(); buscar(1); };
        buscar(1);
    };
}
