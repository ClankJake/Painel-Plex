import { escapeHTML, fetchAPI, formatarDataHora } from './utils.js';

const muted = 'text-sm text-center py-6 text-gray-500 dark:text-gray-400';
const row = 'flex flex-wrap items-center gap-3 py-3 border-b last:border-b-0 border-gray-200 dark:border-gray-700';
const small = 'text-xs text-gray-500 dark:text-gray-400 break-words';
const heading = 'font-semibold text-sm text-gray-900 dark:text-gray-100 break-words';
const platforms = new Set('alexa android atv chrome chromecast dlna firefox gtv ie ios jellyfin kodi lg linux macos msedge opera playstation plex plexamp roku safari samsung tivo windows xbox'.split(' '));

export function offerRetry(container, i18n, retry, message = i18n.loadError) {
    container.innerHTML = `<div class="${muted}" role="alert">
        <p class="break-words">${escapeHTML(message)}</p>
        <button type="button" class="mt-3 py-2 px-4 rounded-lg bg-gray-100 dark:bg-gray-700 font-semibold text-gray-800 dark:text-white">${escapeHTML(i18n.accountRetry)}</button>
    </div>`;
    container.querySelector('button').onclick = retry;
}

export async function loadSection(container, url, i18n, render) {
    container.setAttribute('aria-busy', 'true');
    container.innerHTML = `<p role="status" class="${muted}">${escapeHTML(i18n.wait)}</p>`;
    try {
        const result = await fetchAPI(url);
        if (!result?.success) throw new Error(result?.message || i18n.loadError);
        render(result);
    } catch (error) {
        offerRetry(container, i18n, () => loadSection(container, url, i18n, render), error.message);
    } finally {
        container.setAttribute('aria-busy', 'false');
    }
}

export function loadDevices({ urls, i18n }) {
    const container = document.getElementById('device-list-container');
    loadSection(container, urls.getAccountDevicesUrl, i18n, ({ devices }) => {
        if (!devices?.length) {
            container.innerHTML = `<p class="${muted}">${i18n.noDevicesFound}</p>`;
            return;
        }
        const search = document.getElementById('device-search');
        const count = document.getElementById('device-count');
        const normalize = text => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
        const render = () => {
            const query = normalize(search.value.trim());
            const visible = devices.filter(d => normalize([d.player, d.platform].join(' ')).includes(query));
            count.textContent = `${visible.length}/${devices.length}`;
            container.innerHTML = visible.map(device => {
                const key = (device.platform_key || device.platform || '').toLowerCase().split(' ')[0];
                const lastSeen = device.last_seen > 0 ? formatarDataHora(device.last_seen * 1000) : '';
                return `<article class="${row}">
                    <div class="platform-icon platform-${platforms.has(key) ? key : 'default'} shrink-0" aria-hidden="true"></div>
                    <div class="min-w-0 flex-1">
                        <h4 class="${heading}">${escapeHTML(device.player || i18n.unavailable)}</h4>
                        <p class="${small}">${escapeHTML(device.platform)}</p>
                    </div>
                    <div class="w-full sm:w-auto sm:text-right">
                        <span class="${small}">${i18n.lastSeen}</span>
                        <span class="ml-1 sm:ml-0 sm:block text-sm font-medium">${escapeHTML(lastSeen || i18n.unavailable)}</span>
                    </div>
                </article>`;
            }).join('') || `<p class="${muted}">${i18n.noMatches}</p>`;
        };
        document.getElementById('device-tools').classList.toggle('hidden', devices.length < 2);
        search.oninput = render;
        render();
    });
}

export function loadPayments({ urls, i18n }) {
    const container = document.getElementById('payment-history-container');
    const currency = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
    loadSection(container, urls.getPaymentHistoryUrl, i18n, ({ payments }) => {
        container.innerHTML = payments.map(p => {
            const description = p.description || [p.provider, p.screens > 0 ? `${p.screens} ${p.screens === 1 ? i18n.screenSingular : i18n.screenPlural}` : ''].filter(Boolean).join(' · ');
            return `<article class="${row}">
                <div class="flex-1 min-w-0 space-y-1">
                    <h4 class="${heading}">${escapeHTML(description)}</h4>
                    <p class="${small}">${escapeHTML(formatarDataHora(p.created_at))}</p>
                    ${p.coupon_code ? `<span class="text-xs font-medium break-all text-indigo-600 dark:text-indigo-300">🏷 ${escapeHTML(p.coupon_code)}</span>` : ''}
                </div>
                <div class="text-right">
                    <p class="${heading} tabular-nums">${currency.format(p.value)}</p>
                    <span class="text-xs text-emerald-700 dark:text-emerald-300">${p.status === 'CONCLUIDA' ? i18n.completed : escapeHTML(p.status)}</span>
                </div>
            </article>`;
        }).join('') || `<p class="${muted}">${i18n.noPaymentsFound}</p>`;
    });
}

function historyItem(item) {
    const percent = Math.min(100, Math.max(0, Math.round(Number(item.percent_complete) || 0)));
    return `<article class="${row}">
        <div class="relative shrink-0 w-12 h-[72px] grid place-items-center rounded-lg overflow-hidden bg-gray-100 dark:bg-gray-700" aria-hidden="true">
            <svg class="w-6 h-6 text-gray-400" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="2"><path d="M6 4v16l13-8Z"/></svg>
            ${item.poster_url ? `<img src="${escapeHTML(item.poster_url)}" alt="" loading="lazy" class="absolute inset-0 w-full h-full object-cover">` : ''}
        </div>
        <div class="min-w-0 flex-1 space-y-1">
            <h4 class="${heading}">${escapeHTML(item.title)}</h4>
            ${item.subtitle ? `<p class="${small}">${escapeHTML(item.subtitle)}</p>` : ''}
            <p class="${small}">${escapeHTML([item.date, item.player].filter(Boolean).join(' · '))}</p>
            <div class="flex items-center gap-2 max-w-xs">
                <div class="h-1.5 flex-1 rounded-full bg-gray-200 dark:bg-gray-700 overflow-hidden">
                    <div class="h-full ${percent === 100 ? 'bg-emerald-500' : 'bg-amber-400'}" style="width:${percent}%"></div>
                </div>
                <span class="text-xs font-semibold tabular-nums">${percent}%</span>
            </div>
        </div>
    </article>`;
}

// A lista é carregada na primeira visita. Voltar à aba preserva a consulta e a página.
export function initWatchHistory({ urls, i18n }) {
    const container = document.getElementById('history-container');
    const controls = document.getElementById('history-pagination');
    const search = document.getElementById('historySearchInput');
    let version = 0;
    let timeout;
    container.addEventListener('error', e => {
        if (e.target.tagName === 'IMG') e.target.remove();
    }, true);

    async function load(page = 1) {
        const request = ++version;
        const query = search.value.trim();
        controls.replaceChildren();
        container.setAttribute('aria-busy', 'true');
        container.innerHTML = `<p class="${muted}">${i18n.loadingHistory}</p>`;
        try {
            const data = await fetchAPI(`${urls.getWatchHistoryUrl}?${new URLSearchParams({ page, search: query })}`);
            if (request !== version) return;
            if (!data?.success || !Array.isArray(data.history)) throw new Error(data?.message || i18n.loadError);
            const current = Number(data.pagination?.current_page) || page;
            const total = Math.max(1, Number(data.pagination?.total_pages) || 1);
            if (!data.history.length && current > total) return load(total);
            container.innerHTML = data.history.map(historyItem).join('') ||
                `<p class="${muted}">${query ? i18n.noMatches : i18n.noHistoryFound}</p>`;
            if (total <= 1) return;
            const button = 'rounded-lg p-2 bg-gray-100 dark:bg-gray-700 text-xs sm:text-sm disabled:opacity-50';
            controls.innerHTML = `<button type="button" id="hist-prev" class="${button}">${i18n.previous}</button>
                <span class="text-xs sm:text-sm">${i18n.pageOf.replace('{currentPage}', current).replace('{totalPages}', total)}</span>
                <button type="button" id="hist-next" class="${button}">${i18n.next}</button>`;
            controls.firstElementChild.disabled = current <= 1;
            controls.lastElementChild.disabled = current >= total;
            controls.firstElementChild.onclick = () => load(current - 1);
            controls.lastElementChild.onclick = () => load(current + 1);
        } catch (error) {
            if (request === version) offerRetry(container, i18n, () => load(page), error.message);
        } finally {
            if (request === version) container.setAttribute('aria-busy', 'false');
        }
    }
    search.addEventListener('input', () => {
        version++;
        clearTimeout(timeout);
        controls.replaceChildren();
        timeout = setTimeout(() => load(), 300);
    });
    load();
}
