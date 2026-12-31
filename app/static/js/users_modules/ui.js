// app/static/js/users_modules/ui.js

import * as dom from './dom.js';
import * as state from './state.js';
import * as api from './api.js';
import { i18n } from './config.js';
import { showToast, escapeHTML, formatarData, formatarDataHora } from '../utils.js';
import { handleInviteAction, handleUserAction } from './handlers.js';
import * as modals from './modals.js';

/**
 * Módulo de UI (Interface do Utilizador)
 * Responsável pela renderização do conteúdo principal (grelha de utilizadores, convites, contadores).
 */

// Re-exporta as funções dos modais para acesso global
export const {
    showConfirmationModal,
    showCreateInviteModal,
    showInviteLinkModal,
    showBulkActionsModal,
    showBulkScreenLimitModal,
    showScreenLimitModal,
    showLibraryManagementModal,
    showUserProfileModal,
    showPaymentHistoryModal,
    showReactivationModal,
    showExtendTrialModal,
    showInviteDetailsModal
} = modals;

// ==========================================
// HELPERS DE UTILIDADE
// ==========================================

/**
 * Sanitiza entradas de texto para prevenir ataques XSS ao injetar no HTML.
 *
 * 🛡️ NOTA: usa `escapeHTML`, que escapa TAMBÉM as aspas. A versão anterior
 * baseava-se em `textContent`/`innerHTML`, que deixa `"` e `'` intactos — o que
 * é seguro no corpo do HTML, mas não dentro de um atributo. Como estes valores
 * acabam em `value="..."`, `title="..."` e `data-code="..."`, o título de uma
 * biblioteca com aspas truncava silenciosamente o `value` da checkbox e o
 * administrador partilhava bibliotecas diferentes das que escolheu.
 */
const sanitizeHTML = (str) => escapeHTML(str);

/**
 * Idioma ativo da página (definido em `<html lang="...">`), para que datas e
 * números sigam a tradução escolhida em vez de estarem presos a pt-BR.
 */
const pageLocale = document.documentElement.lang || undefined;

// 📌 As duas delegam em `utils.js`. A versão local fazia `toLocaleString()`,
// que em pt-BR sai com vírgula e SEGUNDOS (`15/09/2026, 20:48:33`) — a mesma
// data de vencimento aparecia aqui de uma maneira e no painel principal de
// outra. O `pageLocale` fica: ainda ordena nomes com `localeCompare`.
const formatDate = (date) => formatarData(date);
const formatDateTime = (date) => formatarDataHora(date);

/**
 * Normaliza texto para pesquisa: minúsculas e sem acentos, para que "jose"
 * encontre "José" e vice-versa.
 */
const normalizeForSearch = (str) => String(str ?? '')
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '');

/**
 * Alterna as classes do Tailwind para o estado de Abas (Tabs) ativas/inativas.
 */
const toggleTabStyles = (element, isActive) => {
    if (!element) return;
    const activeClasses = ['bg-white', 'dark:bg-gray-600', 'shadow', 'text-gray-900', 'dark:text-white'];
    const inactiveClasses = ['text-gray-500', 'dark:text-gray-400', 'hover:text-gray-700', 'dark:hover:text-gray-200'];
    
    if (isActive) {
        element.classList.add(...activeClasses);
        element.classList.remove(...inactiveClasses);
    } else {
        element.classList.add(...inactiveClasses);
        element.classList.remove(...activeClasses);
    }
};

// ==========================================
// RENDERIZAÇÃO DE CONVITES
// ==========================================

let inviteRequest = 0;
let verificando = false;
let carregandoConvites = false;

/**
 * Carrega a página de convites da aba aberta.
 *
 * ⚡ Isto trazia a TABELA INTEIRA, com o histórico de resgates de cada convite,
 * e era pedida de dez em dez segundos — para contar quantos estavam abertos e
 * para filtrar as duas abas do lado do navegador. Quem faz o polling passa a
 * ser `verificarConvites()`, que pergunta dois números.
 */
export async function loadInvites() {
    const request = ++inviteRequest;
    carregandoConvites = true;
    dom.inviteListDiv.setAttribute('aria-busy', 'true');
    try {
        const estado = state.activeInviteTab === 'active' ? 'ativos' : 'historico';
        const resposta = await api.listInvites(estado, state.invitePage);

        if (request !== inviteRequest) return;
        if (!Array.isArray(resposta?.invites)) throw new Error(i18n.syncError);
        state.setAllInvitesCache(resposta.invites);
        state.setInvitePageCount(resposta.paginas || 1);
        state.setInviteTotal(resposta.total || 0);
        state.setActiveInviteCount(resposta.ativos || 0);
        dom.inviteCount.textContent = state.activeInviteCount === 1 ? i18n.oneInvite :
            i18n.activeInvites.replace('{count}', state.activeInviteCount);

        // Apagar o último convite de uma página deixava-a vazia com o botão
        // "anterior" ativo e nada para ver.
        if (state.invitePage > state.invitePageCount) {
            state.setInvitePage(state.invitePageCount);
            return loadInvites();
        }

        renderInvites();
    } catch (e) {
        if (request !== inviteRequest) return;
        dom.inviteCount.textContent = i18n.error;
        dom.invitePagination.classList.add('hidden');
        if (!state.allInvitesCache.length && dom.inviteListDiv) dom.inviteListDiv.innerHTML = `<p class="text-red-500">${i18n.syncError}</p>`;
    } finally {
        if (request === inviteRequest) {
            carregandoConvites = false;
            dom.inviteListDiv.setAttribute('aria-busy', 'false');
        }
    }
}

/**
 * O polling: "já foi usado algum convite?".
 *
 * Só recarrega a lista quando a resposta MUDA. Antes, cada volta reescrevia a
 * lista inteira — o que fechava qualquer menu aberto e fazia saltar a posição
 * de quem estava a percorrê-la.
 */
export async function verificarConvites() {
    if (verificando || carregandoConvites || document.hidden) return;
    const versao = inviteRequest;
    verificando = true;
    try {
        const { ativos } = await api.inviteSummary();
        if (versao !== inviteRequest || !Number.isInteger(ativos)) return;

        if (state.activeInviteCount > 0 && ativos < state.activeInviteCount) {
            showToast(i18n.inviteUsedUpdating || 'Um convite foi utilizado! Atualizando...', 'info');
            loadStatus(true);
        }

        if (ativos !== state.activeInviteCount) {
            await loadInvites();
        }
    } catch (e) {
        // Um polling que falha é silencioso de propósito: a página continua a
        // mostrar o que já tinha, e um toast de dez em dez segundos sobre uma
        // rede intermitente seria pior do que não dizer nada.
    } finally {
        verificando = false;
    }
}

/**
 * Filtra e desenha a lista de convites no ecrã consoante a aba ativa.
 */
export function renderInvites() {
    const currentTab = state.activeInviteTab; // 'active' ou 'history'
    // A filtragem é do SERVIDOR: o que chega já é só desta aba e desta página.
    const convitesDaPagina = state.allInvitesCache;

    // Atualiza visualmente os botões das abas
    toggleTabStyles(dom.inviteTabActive, currentTab === 'active');
    toggleTabStyles(dom.inviteTabHistory, currentTab === 'history');
    if (dom.inviteTabActive) dom.inviteTabActive.setAttribute('aria-selected', String(currentTab === 'active'));
    if (dom.inviteTabHistory) dom.inviteTabHistory.setAttribute('aria-selected', String(currentTab === 'history'));

    if (!dom.inviteListDiv) return;

    dom.inviteListDiv.innerHTML = convitesDaPagina.length > 0
        ? convitesDaPagina.map(renderInviteCard).join('')
        : `<p class="text-gray-500 dark:text-gray-400 text-sm text-center py-4">${i18n.noPendingInvites || 'Sem convites para mostrar.'}</p>`;

    renderInvitePagination();

    // Delegação direta de eventos nos botões gerados
    dom.inviteListDiv.querySelectorAll('button').forEach(button => {
        button.onclick = () => {
            const code = button.dataset.code;
            if (button.dataset.action === 'details') {
                const inviteDetails = convitesDaPagina.find(inv => inv.code === code);
                handleInviteAction('details', code, inviteDetails);
            } else {
                handleInviteAction(button.dataset.action, code);
            }
        };
    });
}


/**
 * Os dois botões e o rótulo. Escondidos quando há uma página só — que é o caso
 * da esmagadora maioria dos painéis, e onde dois botões desligados não ajudam
 * ninguém.
 */
function renderInvitePagination() {
    if (!dom.invitePagination) return;

    const umaPaginaSo = state.invitePageCount <= 1;
    dom.invitePagination.classList.toggle('hidden', umaPaginaSo);
    dom.invitePagination.classList.toggle('flex', !umaPaginaSo);
    if (umaPaginaSo) return;

    if (dom.invitePrev) dom.invitePrev.disabled = state.invitePage <= 1;
    if (dom.inviteNext) dom.inviteNext.disabled = state.invitePage >= state.invitePageCount;

    if (dom.invitePageLabel) {
        dom.invitePageLabel.textContent = (i18n.invitePageLabel || 'Página {page} de {pages} — {total} convites')
            .replace('{page}', state.invitePage)
            .replace('{pages}', state.invitePageCount)
            .replace('{total}', state.inviteTotal);
    }
}

export function mudarPaginaDeConvites(passo) {
    const destino = state.invitePage + passo;
    if (destino < 1 || destino > state.invitePageCount) return;
    state.setInvitePage(destino);
    loadInvites();
}

export function handleInviteTabChange(tab) {
    if (tab === state.activeInviteTab && carregandoConvites) return;
    state.setActiveInviteTab(tab);
    for (const botao of [dom.inviteTabActive, dom.inviteTabHistory]) {
        const ativo = botao === (tab === 'active' ? dom.inviteTabActive : dom.inviteTabHistory);
        botao.tabIndex = ativo ? 0 : -1;
        botao.setAttribute('aria-selected', String(ativo));
        toggleTabStyles(botao, ativo);
        if (ativo) dom.inviteListDiv.setAttribute('aria-labelledby', botao.id);
    }
    // A aba nova tem outra contagem: ficar na página 7 ao passar para uma aba
    // com duas dava uma lista vazia.
    state.setInvitePage(1);
    loadInvites();
}

/**
 * Retorna o HTML de um cartão de convite único.
 */
function renderInviteCard(details) {
    const { code, expires_at, use_count, max_uses, trial_duration_minutes, note } = details;
    const isExpired = expires_at && new Date(expires_at) < new Date();
    const isFull = use_count >= max_uses;
    const isActive = !isExpired && !isFull;
    const safeCode = sanitizeHTML(code);

    let statusHtml = '';
    if (isActive) {
         statusHtml = `<span class="px-2 py-1 text-xs font-medium rounded-full text-green-800 bg-green-100 dark:bg-green-900/30 dark:text-green-300">${i18n.active}</span>`;
    } else if (isFull) {
         statusHtml = `<span class="px-2 py-1 text-xs font-medium rounded-full text-gray-800 bg-gray-200 dark:bg-gray-700 dark:text-gray-300">${i18n.exhausted || 'Esgotado'}</span>`;
    } else {
         statusHtml = `<span class="px-2 py-1 text-xs font-medium rounded-full text-red-800 bg-red-100 dark:bg-red-900/30 dark:text-red-300">${i18n.expired}</span>`;
    }

    const usageHtml = `<span class="text-xs text-gray-500 dark:text-gray-400">${use_count}/${max_uses} ${i18n.uses}</span>`;
    const trialHtml = trial_duration_minutes > 0 ? `<span class="px-2 py-1 text-xs font-medium text-purple-800 bg-purple-100 rounded-full dark:bg-purple-900/30 dark:text-purple-300">${i18n.trial}</span>` : '';
    let expirationHtml = '';

    if (expires_at) {
        const expDate = new Date(expires_at);
        if (!isExpired) {
            const diffMinutes = Math.floor((expDate - new Date()) / 60000);
            const diffHours = Math.floor(diffMinutes / 60);
            const diffDays = Math.floor(diffHours / 24);
            
            const expiresInText = diffDays > 0 ? i18n.expiresInDays.replace('{days}', diffDays) : 
                                 (diffHours > 0 ? i18n.expiresInHours.replace('{hours}', diffHours) : 
                                 i18n.expiresInMinutes.replace('{minutes}', diffMinutes));
            
            expirationHtml = `<span class="text-xs text-gray-500 dark:text-gray-400 flex items-center gap-1"><svg class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2"><path stroke-linecap="round" stroke-linejoin="round" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" /></svg>${expiresInText}</span>`;
        } else {
            expirationHtml = `<span class="text-xs text-gray-500 dark:text-gray-400 flex items-center gap-1" title="${sanitizeHTML(`${i18n.expiredOn || 'Vencido em:'} ${formatDateTime(expDate)}`)}"><svg class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" /></svg> ${formatDate(expDate)}</span>`;
        }
    }

    // Para quem o convite foi feito. Sem isto, um código aleatório numa lista
    // de vinte não diz nada a ninguém três meses depois — e, enquanto ninguém
    // o resgatasse, não havia sequer um nome a que o ligar.
    const noteHtml = note
        ? `<span class="text-xs text-gray-600 dark:text-gray-300 truncate max-w-[14rem]" title="${sanitizeHTML(note)}">${sanitizeHTML(note)}</span>`
        : '';

    return `
    <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-2 p-2 rounded-lg hover:bg-gray-200 dark:hover:bg-gray-700/50 border border-gray-100 dark:border-gray-700/30">
        <div class="flex items-center gap-3 flex-wrap">
            <span class="font-mono font-bold text-sm break-all text-gray-900 dark:text-white">${safeCode}</span>
            ${noteHtml}
            ${statusHtml} ${trialHtml} ${usageHtml} ${expirationHtml}
        </div>
        <div class="flex items-center gap-2">
            <button data-action="copy-invite" data-code="${safeCode}" title="${i18n.copyLink}" class="p-2 rounded-full text-gray-500 hover:bg-blue-100 dark:hover:bg-blue-500/20 transition-colors" ${!isActive ? 'disabled style="opacity: 0.5; cursor: default;"' : ''}>
                <svg class="h-5 w-5" viewBox="0 0 20 20" fill="currentColor"><path d="M8 3a1 1 0 011-1h2a1 1 0 110 2H9a1 1 0 01-1-1z" /><path d="M6 3a2 2 0 00-2 2v11a2 2 0 002 2h8a2 2 0 002-2V5a2 2 0 00-2-2 3 3 0 01-3 3H9a3 3 0 01-3-3z" /></svg>
            </button>
            <button data-action="details" data-code="${safeCode}" title="${i18n.inviteDetails || 'Detalhes'}" class="p-2 rounded-full text-gray-500 hover:bg-yellow-100 dark:hover:bg-yellow-500/20 transition-colors">
                <svg class="h-5 w-5" viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7-4a1 1 0 11-2 0 1 1 0 012 0zM9 9a1 1 0 000 2v3a1 1 0 001 1h1a1 1 0 100-2v-3a1 1 0 00-1-1H9z" clip-rule="evenodd" /></svg>
            </button>
            <button data-action="delete-invite" data-code="${safeCode}" title="${i18n.deleteInvite}" class="p-2 rounded-full text-gray-500 hover:bg-red-100 dark:hover:bg-red-500/20 transition-colors">
                <svg class="h-5 w-5" viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M9 2a1 1 0 00-.894.553L7.382 4H4a1 1 0 000 2v10a2 2 0 002 2h8a2 2 0 002-2V6a1 1 0 100-2h-3.382l-.724-1.447A1 1 0 0011 2H9zM7 8a1 1 0 012 0v6a1 1 0 11-2 0V8zm5-1a1 1 0 00-1 1v6a1 1 0 102 0V8a1 1 0 00-1-1z" clip-rule="evenodd" /></svg>
            </button>
        </div>
    </div>`;
}

// ==========================================
// RENDERIZAÇÃO DE UTILIZADORES
// ==========================================

let currentPage = 1;
let usersLoaded = false;


const compareNames = new Intl.Collator(pageLocale, { sensitivity: 'base', numeric: true });
const tabs = {
    all: () => true,
    active: ({ user }) => user.status === 'active' && !user.is_blocked,
    trial: entry => tabs.active(entry) && entry.user.is_on_trial && entry.trial && entry.date && !entry.expired,
    blocked: ({ user }) => user.is_blocked,
    inactive: ({ user }) => user.status === 'inactive'
};

// O instante expira à hora exata. Para hoje e amanhã vale o calendário do painel.
const panelZone = document.getElementById('usersHeader')?.dataset.timeZone;
let calendar;
try {
    if (panelZone) calendar = new Intl.DateTimeFormat('en-US', { timeZone: panelZone });
} catch {
    // Navegadores antigos podem desconhecer uma zona IANA instalada no servidor.
    calendar = null;
}
function day(date) {
    if (!calendar) return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate());
    const [month, day, year] = calendar.format(date).split('/').map(Number);
    return Date.UTC(year, month - 1, day);
}

function userEntry(user, now, today) {
    const trial = !user.expiration_date && Boolean(user.trial_end_date);
    const iso = user.expiration_date || user.trial_end_date;
    const naive = iso && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:[0-9.]+)?$/.test(iso);
    const time = Date.parse(naive ? iso + 'Z' : iso);
    const date = Number.isFinite(time) ? new Date(time) : null;
    const days = date ? (day(date) - today) / 86400000 : null;
    return { user, trial, date, days, expired: date && date <= now };
}

function matchesExpiry(entry, expiry) {
    if (expiry === 'none') return !entry.date;
    if (expiry === 'expired') return entry.expired;
    if (expiry === 'today') return !entry.expired && entry.days === 0;
    const dias = expiry === 'week' ? 7 : Number(expiry);
    if (dias > 0) return entry.date && !entry.expired && entry.days <= dias;
    return true;
}

function sortEntries(a, b) {
    const { sortBy } = state.viewState;
    if (sortBy.startsWith('exp_')) {
        // Sem data sempre no fim, independentemente da direção.
        if (Boolean(a.date) !== Boolean(b.date)) return a.date ? -1 : 1;
        if (a.date && a.date.getTime() !== b.date.getTime()) return sortBy === 'exp_asc' ? a.date - b.date : b.date - a.date;
    }
    return compareNames.compare(a.user.username, b.user.username) * (sortBy === 'name_desc' ? -1 : 1);
}

export function renderUserGrid(page = 1) {
    if (!usersLoaded) return;
    const { searchTerm, filter, expiry, screens, telegram } = state.viewState;
    const term = normalizeForSearch(searchTerm.trim());
    const now = new Date();
    const today = day(now);
    const matches = state.allUsersCache
        .filter(user => screens === 'all' || String(user.screen_limit ?? 0) === screens)
        .filter(user => !state.telegramEnabled || telegram === 'all' ||
            (user.telegram_estado === 'vinculado') === (telegram === 'linked'))
        .filter(user => !term || [user.username, user.name, user.email, user.id]
            .some(value => normalizeForSearch(value).includes(term)))
        .map(user => userEntry(user, now, today))
        .filter(entry => matchesExpiry(entry, expiry));

    for (const [key, match] of Object.entries(tabs)) {
        dom.tabCounts[key].textContent = matches.filter(match).length;
    }

    const entries = matches.filter(tabs[filter]).sort(sortEntries);
    const size = Number(dom.usersPerPage.value);
    const total = entries.length;
    const pages = Math.ceil(total / size);
    currentPage = Math.max(1, Math.min(page, pages));
    const start = (currentPage - 1) * size;
    const visible = entries.slice(start, start + size);
    dom.userResults.classList.remove('hidden');
    dom.resetUsers.classList.toggle('hidden', !term && filter === 'all' && expiry === 'all' && screens === 'all' && telegram === 'all');
    dom.resultCount.textContent = total > 1
        ? i18n.resultCount.replace('{start}', start + 1).replace('{end}', start + visible.length).replace('{total}', total)
        : total ? i18n.oneResult : i18n.zeroResults;
    dom.userPageLabel.textContent = i18n.userPage.replace('{page}', currentPage).replace('{pages}', pages);
    dom.userPagination.classList.toggle('hidden', pages <= 1);
    dom.userPrev.disabled = currentPage === 1;
    dom.userNext.disabled = currentPage >= pages;
    if (!total) {
        dom.userGrid.innerHTML = `<p class="text-gray-500 dark:text-gray-400 text-center col-span-full py-10">${state.allUsersCache.length ? i18n.noUsersFound : i18n.emptyList}</p>`;
        return;
    }
    atualizarCartoes(visible);
}

export function atualizarHorarios() {
    renderUserGrid(currentPage);
}

// Só os cartões da página atual mantêm referências. O relógio muda o texto
// temporal sem reconstruir botões, imagens ou o painel de ações rápidas.
const assinaturas = new WeakMap();

function atualizarCartoes(entradas) {
    const grid = dom.userGrid;
    const antigos = new Map([...grid.querySelectorAll('article')].map(el => [el.dataset.id, el]));
    if (!antigos.size) grid.replaceChildren();
    const foco = document.activeElement;
    const ativo = grid.contains(foco) ? foco.closest('article') : null;
    const novos = entradas.map(entrada => {
        const id = String(entrada.user.id).trim();
        const anterior = antigos.get(id);
        const assinatura = JSON.stringify(entrada.user);
        if (anterior && assinaturas.get(anterior) === assinatura) {
            const tempo = anterior.querySelector('[data-expiration]');
            const html = expirationInfo(entrada);
            if (tempo.innerHTML !== html) tempo.innerHTML = html;
            return anterior;
        }
        const cartao = renderUserCard(entrada);
        cartao.dataset.id = id;
        assinaturas.set(cartao, assinatura);
        if (anterior?.querySelector('[aria-expanded="true"]')) cartao.querySelector('[aria-expanded]').click();
        return cartao;
    });
    for (const el of antigos.values()) if (!novos.includes(el)) el.remove();
    novos.forEach((el, i) => {
        if (el !== grid.children[i]) grid.insertBefore(el, grid.children[i] || null);
    });
    if (ativo && document.activeElement !== foco) {
        const el = novos.find(n => n.dataset.id === ativo.dataset.id);
        const botao = el && [...el.querySelectorAll('button')].find(b => b.dataset.action === foco.dataset.action);
        (botao || grid).focus({ preventScroll: true });
    }
}

export function changeUserPage(step) {
    renderUserGrid(currentPage + step);
    dom.userGrid.focus({ preventScroll: true });
    dom.usersSection.scrollIntoView({ block: 'start' });
}

function expirationInfo({ trial, date, days, expired }) {
    if (!date) return `<span class="text-gray-600 dark:text-gray-300">${i18n.noExpiration}</span>`;
    let label = i18n.expires;
    if (expired) label = trial ? i18n.testFinished : i18n.expiredLabel;
    else if (trial) {
        const minutes = Math.max(1, Math.ceil((date - Date.now()) / 60000));
        const remaining = minutes < 60 ? `${minutes}m` : `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
        label = i18n.inTestWithTime.replace('{remainingTime}', remaining);
    } else if (days === 0) label = i18n.dueToday;
    else if (days === 1) label = i18n.dueTomorrow;
    else if (days <= 7) label = i18n.dueSoon.replace('{days}', days);
    const tone = expired ? 'text-rose-700 dark:text-rose-300' :
        trial ? 'text-purple-700 dark:text-purple-300' :
        days === 0 ? 'text-orange-800 dark:text-orange-300' :
        days <= 7 ? 'text-amber-800 dark:text-amber-300' : '';
    return `<span class="font-semibold ${tone}">${label}</span> · <time datetime="${date.toISOString()}">${formatarDataHora(date, { timeZone: calendar ? panelZone : undefined })}</time>`;
}

export function quantidadeTelas(n) {
    return n === 1 ? `1 ${i18n.screenSingular.toLowerCase()}` : `${n} ${i18n.screenPlural.toLowerCase()}`;
}

function limiteDoCartao(user) {
    const telas = Number(user.effective_screens ?? user.screen_limit);
    const definido = telas > 0 ? quantidadeTelas(telas) : i18n.unlimited;
    const estado = user.limit_state;
    if (!estado || estado === 'individual' || estado === 'unlimited') return definido;
    if (estado === 'inherited') {
        return i18n.inheritedLimit.replace('{limit}', quantidadeTelas(user.effective_limit));
    }
    if (estado === 'panel') return `${definido} · ${i18n.limitPanel}`;
    const configurado = i18n.limitConfigured.replace('{limit}', telas ? definido : i18n.noPersonalLimit);
    return `<span>${configurado}<strong class="block text-amber-800 dark:text-amber-300">
        ${estado === 'pending' ? i18n.limitPending : i18n.limitUnknown}</strong></span>`;
}

function renderUserCard(entry) {
    const { user } = entry;
    const inactive = tabs.inactive(entry);
    const card = document.createElement('article');
    card.className = 'flex flex-col min-w-0 border border-gray-200 dark:border-gray-700 rounded-2xl bg-white dark:bg-gray-800 shadow-sm hover:border-blue-300 dark:hover:border-blue-500/70 transition-colors p-3 sm:p-4';
    const name = user.username || user.name || String(user.id);
    const initial = Array.from(name.trim())[0] || '?';
    const status = inactive ? i18n.inactiveTitle : user.is_blocked ? i18n.blockedTitle :
        i18n.activeTitle;
    const color = inactive ? 'bg-gray-100 text-gray-700 dark:bg-gray-700 dark:text-gray-200' :
        user.is_blocked ? 'bg-rose-50 text-rose-700 dark:bg-rose-500/15 dark:text-rose-300' :
        'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300';
    const telegram = { vinculado: i18n.tgVinculado, notificacoes: i18n.tgNotificacoes,
        pendente: i18n.tgPendente, disponivel: i18n.tgDisponivel }[user.telegram_estado];
    const limit = limiteDoCartao(user);

    const action = (id, label, style = 'bg-gray-100 hover:bg-gray-200 dark:bg-gray-700 dark:hover:bg-gray-600 text-gray-800 dark:text-gray-100') =>
        `<button type="button" data-action="${id}" class="rounded-lg px-1 sm:px-2.5 py-2 text-xs font-semibold transition-colors disabled:opacity-50 ${style}">${escapeHTML(label)}</button>`;
    const danger = 'bg-rose-50 hover:bg-rose-100 dark:bg-rose-900/25 dark:hover:bg-rose-900/50 text-rose-700 dark:text-rose-300';
    const primary = 'users-primary';
    const extra = [action('payment-history', i18n.paymentHistory)];
    if (inactive) {
        extra.push(action('delete-permanently', i18n.deletePermanently, danger));
    } else {
        extra.push(action('manage-libraries', i18n.libraries), action('manage-limit', i18n.screenLimit));
        if (entry.trial) extra.push(action('extend-trial', i18n.extendTrial));
        extra.push(user.is_blocked ? action('unblock', i18n.unblock) : action('block', i18n.block, danger));
        extra.push(action('remove', i18n.removeUserButton, danger));
    }

    card.setAttribute('aria-label', name);
    card.innerHTML = `
        <div class="flex items-start gap-2 sm:gap-3 lg:min-h-16">
            <div aria-hidden="true" class="users-avatar">
                ${escapeHTML(initial.toUpperCase())}
                ${user.thumb ? `<img src="${escapeHTML(user.thumb)}" alt="" loading="lazy" class="absolute inset-0 w-full h-full object-cover">` : ''}
            </div>
            <div class="flex-1 min-w-0">
                <h3 class="font-bold text-gray-900 dark:text-white" title="${escapeHTML(name)}">${escapeHTML(name)}</h3>
                ${user.name && user.name !== name ? `<p class="text-sm text-gray-600 dark:text-gray-300" title="${escapeHTML(user.name)}">${escapeHTML(user.name)}</p>` : ''}
                <p class="text-sm text-gray-600 dark:text-gray-300">${escapeHTML(user.email || `ID · ${user.id}`)}</p>
            </div>
            <span class="shrink-0 text-xs font-semibold rounded-full px-2.5 py-1 ${color}">${status}</span>
        </div>
        <div class="users-subscription">
            <span data-expiration class="tabular-nums leading-5">${expirationInfo(entry)}</span>
            <span data-limit class="inline-flex items-center gap-1.5">
                <svg class="w-4 h-4 shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="1.75" aria-hidden="true"><rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/></svg>
                ${limit}
            </span>
            ${telegram ? `<span class="tg-estado" data-tipo="${escapeHTML(user.telegram_estado)}">Telegram · ${escapeHTML(telegram)}</span>` : ''}
        </div>
        <div class="user-actions mt-auto grid grid-cols-2 gap-2">
            ${inactive ? action('reactivate', i18n.reactivate, primary) : action('manage-profile', i18n.profile, primary)}
            ${inactive ? '' : action('renew-month', i18n.addOneMonth, 'text-emerald-700 bg-emerald-50 hover:bg-emerald-100 dark:text-emerald-300 dark:bg-emerald-900/40')}
            ${action('copy-payment-link', i18n.paymentLink)}
            <button type="button" aria-expanded="false" class="flex items-center justify-center gap-1 text-xs font-semibold text-gray-700 dark:text-gray-200 p-2 rounded-lg hover:bg-gray-100 dark:hover:bg-gray-700 sm:ml-auto">
                ${i18n.moreActions}
                <svg class="disclosure-arrow w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>
            </button>
        </div>
        <div class="disclosure-panel" inert>
            <div class="disclosure-body"><div class="flex flex-wrap gap-2 pt-3">${extra.join('')}</div></div>
        </div>`;

    card.querySelector('[data-action="copy-payment-link"]').title = i18n.copyPaymentLink;
    card.querySelector('img')?.addEventListener('error', event => event.target.remove(), { once: true });
    const toggle = card.querySelector('[aria-expanded]');
    const actions = card.lastElementChild;
    actions.id = 'user-actions-' + encodeURIComponent(user.id);
    toggle.setAttribute('aria-controls', actions.id);
    toggle.addEventListener('click', () => {
        const hidden = actions.toggleAttribute('inert');
        toggle.setAttribute('aria-expanded', String(!hidden));
        toggle.querySelector('svg').classList.toggle('rotate-180', !hidden);
    });
    card.addEventListener('click', async event => {
        const button = event.target.closest('button[data-action]');
        if (!button || button.disabled) return;
        if (button.dataset.action !== 'copy-payment-link') {
            handleUserAction(button.dataset.action, user);
            return;
        }
        button.disabled = true;
        try {
            await handleUserAction(button.dataset.action, user);
        } finally {
            button.disabled = false;
        }
    });
    return card;
}

// No máximo uma consulta em voo e uma nova leitura se houve alterações
// durante a primeira. A resposta ultrapassada nunca substitui os cartões.
let carregando = null;
let repetir = false;

export function loadStatus(force = false) {
    if (carregando) {
        repetir ||= force;
        return carregando;
    }
    carregando = atualizarLista(force).finally(() => { carregando = null; });
    return carregando;
}

async function atualizarLista(force) {
    dom.refreshButton.disabled = dom.retryUsers.disabled = true;
    dom.refreshButton.querySelector('svg').classList.add('animate-spin');
    dom.userGrid.setAttribute('aria-busy', 'true');
    dom.syncIndicator.classList.remove('hidden');
    try {
        let data;
        do {
            repetir = false;
            try {
                data = await api.fetchStatus(force);
            } catch (erro) {
                if (!repetir) throw erro;
            }
            force = true;
        } while (repetir);
        if (!Array.isArray(data?.users) || data.users.some(u => !u?.username || u.id == null)) throw new Error();
        state.setAllUsersCache(data.users);
        state.setAllLibraries(Array.isArray(data.libraries) ? data.libraries : []);
        state.setTelegramEnabled(data.telegram_enabled === true);
        state.setDiscordEnabled(data.discord_enabled);
        dom.telegramFilter.classList.toggle('hidden', !state.telegramEnabled);
        if (!state.telegramEnabled && state.viewState.telegram !== 'all') {
            dom.telegramFilter.value = 'all';
            state.setViewState({ telegram: 'all' });
        }
        usersLoaded = true;
        renderUserGrid(currentPage);
        dom.lastSync.textContent = i18n.lastSync.replace('{time}', formatDateTime(
            data.directory_synced_at ? new Date(data.directory_synced_at * 1000) : new Date()));
        dom.userLoadError.classList.add('hidden');
    } catch {
        if (!usersLoaded) dom.userGrid.replaceChildren();
        dom.userLoadError.querySelector('span').textContent = usersLoaded ? i18n.staleUsers : i18n.loadingUsersFailed;
        dom.userLoadError.classList.remove('hidden');
    } finally {
        dom.refreshButton.disabled = dom.retryUsers.disabled = false;
        dom.refreshButton.querySelector('svg').classList.remove('animate-spin');
        dom.userGrid.setAttribute('aria-busy', 'false');
        dom.syncIndicator.classList.add('hidden');
    }
}
