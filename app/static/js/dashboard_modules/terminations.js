import { dom, state } from './config.js';
import { fetchAPI } from '../utils.js';
import { escapeHtml, formatDateTime, formatTimeAgo, getReasonText } from './formatters.js';

let page = 1;
let requestId = 0;
let pending;
let loaded = false;

function logRow(log) {
    const { i18n } = state;
    const raw = String(log.timestamp || '');
    const date = new Date(/[Zz]$|[+-]\d\d:?\d\d$/.test(raw) ? raw : raw + 'Z');
    const reason = getReasonText(log.reason);
    const blocked = log.reason?.startsWith('blocked');
    const color = blocked ? 'bg-rose-50 text-rose-700 dark:bg-rose-900/40 dark:text-rose-300'
        : 'bg-amber-50 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300';
    const when = Number.isNaN(date.getTime()) ? '' : `
        <time datetime="${date.toISOString()}">${escapeHtml(formatDateTime(date))}</time>
        <span aria-hidden="true">·</span>
        <span class="log-time-ago" data-timestamp="${date.toISOString()}">${escapeHtml(formatTimeAgo(date))}</span>`;
    return `
        <article data-log-id="${escapeHtml(log.id)}" class="flex items-start gap-1 p-3 rounded-xl bg-white dark:bg-gray-800 border border-gray-200 dark:border-gray-700">
            <div class="min-w-0 flex-1 space-y-1.5">
                <div class="flex items-center flex-wrap gap-2">
                    <strong class="text-sm break-all text-gray-900 dark:text-white">${escapeHtml(log.username)}</strong>
                    <span class="rounded-md px-2 py-1 text-xs font-semibold ${color}">${escapeHtml(reason)}</span>
                </div>
                <p class="text-sm break-words text-gray-700 dark:text-gray-200">${escapeHtml(log.media_title)}</p>
                <div class="flex flex-wrap items-center gap-x-1.5 text-xs text-gray-600 dark:text-gray-400">
                    ${log.platform ? `<span class="font-medium break-all">${escapeHtml(log.platform)}</span><span aria-hidden="true">·</span>` : ''}
                    ${when}
                </div>
            </div>
            <button type="button" class="delete-log-btn shrink-0 p-2 text-gray-500 dark:text-gray-400 hover:text-red-600 rounded-lg" title="${i18n.hideLog}" aria-label="${i18n.hideLog} · ${escapeHtml(log.username)}">
                <svg class="w-4 h-4" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2" stroke-linecap="round" fill="none" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7"/></svg>
            </button>
        </article>`;
}

function filtered() {
    return Boolean(dom.auditSearch.value.trim() || dom.auditReason.value);
}

function render(data, resetScroll) {
    const { i18n } = state;
    const { logs, total = logs.length, paginas = 1, pagina = 1, por_pagina = 20 } = data;
    page = pagina;
    const start = (page - 1) * por_pagina;
    dom.auditResults.textContent = total > 1 ? i18n.auditCount.replace('{start}', start + 1)
        .replace('{end}', start + logs.length).replace('{total}', total) : total ? i18n.auditSingle : '';
    dom.auditPagination.classList.toggle('hidden', paginas <= 1);
    dom.auditPage.textContent = i18n.auditPage.replace('{page}', page).replace('{pages}', paginas);
    dom.auditPrev.disabled = page <= 1;
    dom.auditNext.disabled = page >= paginas;
    dom.clearAllLogsBtn.disabled = !total || filtered();
    const empty = filtered() ? i18n.noAuditMatch : i18n.noTerminatedSessions;
    dom.auditLogContainer.innerHTML = logs.length ? logs.map(logRow).join('') :
        `<p class="py-6 text-sm text-center text-gray-500 dark:text-gray-400">${empty}</p>`;
    if (resetScroll) dom.auditLogContainer.scrollTop = 0;
}

// A consulta é a fonte da ordem e dos totais. Um corte importado pode ser mais
// antigo que a página atual, ou não fazer parte dos filtros aplicados.
export async function refreshAudit(target = page, request = null) {
    clearTimeout(pending);
    const current = ++requestId;
    const params = new URLSearchParams({ pagina: target, q: dom.auditSearch.value.trim(), motivo: dom.auditReason.value });
    dom.auditReset.classList.toggle('hidden', !filtered());
    dom.clearAllLogsBtn.classList.toggle('hidden', filtered());
    dom.auditRefresh.disabled = true;
    dom.auditRefresh.querySelector('svg').classList.add('animate-spin');
    dom.auditLogContainer.setAttribute('aria-busy', 'true');
    dom.clearAllLogsBtn.disabled = true;
    try {
        const data = await (request || fetchAPI(`${state.urls.auditLogsUrl}?${params}`));
        if (current !== requestId) return loaded;
        if (!data?.success || !Array.isArray(data.logs)) throw new Error(state.i18n.auditError);
        render(data, page !== data.pagina || page !== target);
        loaded = true;
        dom.auditError.classList.add('hidden');
        return true;
    } catch {
        if (current !== requestId) return loaded;
        if (!loaded) dom.auditLogContainer.replaceChildren();
        dom.auditError.textContent = loaded ? state.i18n.auditStale : state.i18n.auditError;
        dom.auditError.classList.remove('hidden');
        return false;
    } finally {
        if (current === requestId) {
            dom.auditRefresh.disabled = false;
            dom.auditRefresh.querySelector('svg').classList.remove('animate-spin');
            dom.auditLogContainer.setAttribute('aria-busy', 'false');
        }
    }
}

export function scheduleAuditRefresh() {
    clearTimeout(pending);
    pending = setTimeout(() => refreshAudit(), 250);
}

export function setupAudit(initialRequest) {
    dom.auditRefresh.addEventListener('click', () => refreshAudit());
    dom.auditSearch.addEventListener('input', () => {
        requestId++;
        page = 1;
        dom.auditPrev.disabled = true;
        dom.auditNext.disabled = true;
        dom.clearAllLogsBtn.disabled = true;
        dom.auditLogContainer.scrollTop = 0;
        scheduleAuditRefresh();
    });
    dom.auditReason.addEventListener('change', () => refreshAudit(1));
    dom.auditReset.addEventListener('click', () => {
        dom.auditSearch.value = '';
        dom.auditReason.value = '';
        refreshAudit(1);
        dom.auditSearch.focus();
    });
    dom.auditPrev.addEventListener('click', () => refreshAudit(page - 1));
    dom.auditNext.addEventListener('click', () => refreshAudit(page + 1));
    setInterval(() => {
        if (document.hidden) return;
        for (const el of dom.auditLogContainer.querySelectorAll('.log-time-ago')) {
            el.textContent = formatTimeAgo(new Date(el.dataset.timestamp));
        }
    }, 30000);
    return refreshAudit(1, initialRequest);
}
