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

const requests = new WeakMap();

export async function sectionData(container, url, method = 'GET', payload = null) {
    requests.get(container)?.abort();
    const controller = new AbortController();
    requests.set(container, controller);
    const timer = setTimeout(() => controller.abort(), 15000);
    container.setAttribute('aria-busy', 'true');
    try {
        return await fetchAPI(url, method, payload, controller.signal);
    } finally {
        clearTimeout(timer);
        if (requests.get(container) === controller) {
            requests.delete(container);
            container.setAttribute('aria-busy', 'false');
        }
    }
}

export function skeleton(text) {
    return `<div role="status" class="w-full py-2 motion-safe:animate-pulse"><span class="sr-only">${escapeHTML(text)}</span>
        <div class="h-3 rounded-full bg-gray-200 dark:bg-gray-700"></div>
        <div class="h-3 rounded-full bg-gray-200 dark:bg-gray-700 w-2/3 mt-2"></div></div>`;
}

export async function loadSection(container, url, i18n, render) {
    const generation = container.generation = (container.generation || 0) + 1;
    container.innerHTML = skeleton(i18n.wait);
    try {
        const result = await sectionData(container, url);
        if (generation !== container.generation) return;
        if (!result?.success) throw new Error(i18n.loadError);
        container.replaceChildren();
        render(result);
    } catch (error) {
        if (generation !== container.generation) return;
        const message = error.status && error.status < 500 ? error.message : i18n.loadError;
        offerRetry(container, i18n, () => loadSection(container, url, i18n, render), message);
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

function historyTable(items, i18n) {
    // Algumas fontes só informam os aparelhos da conta, sem vinculá-los às reproduções.
    const showPlayer = items.some(item => item.player);
    const label = 'py-3 px-2 lg:px-4';
    return `<table aria-labelledby="account-history-tab" class="block w-full md:table md:table-fixed text-left">
        <thead class="sr-only md:not-sr-only bg-gray-50 dark:bg-gray-700/50 text-xs font-semibold uppercase tracking-wider text-gray-600 dark:text-gray-300">
            <tr>
                <th scope="col" class="${label} rounded-l-lg">${escapeHTML(i18n.title)}</th>
                <th scope="col" class="${label} ${showPlayer ? 'w-[18%]' : 'w-[23%]'}">${escapeHTML(i18n.date)}</th>
                ${showPlayer ? `<th scope="col" class="${label} w-[21%]">${escapeHTML(i18n.player)}</th>` : ''}
                <th scope="col" class="${label} rounded-r-lg ${showPlayer ? 'w-[23%]' : 'w-[28%]'}">${escapeHTML(i18n.progress)}</th>
            </tr>
        </thead>
        <tbody class="block md:table-row-group divide-y divide-gray-200 dark:divide-gray-700">
            ${items.map(item => historyItem(item, showPlayer, i18n)).join('')}
        </tbody>
    </table>`;
}

function historyItem(item, showPlayer, i18n) {
    const percent = Math.min(100, Math.max(0, Math.round(Number(item.percent_complete) || 0)));
    const [date, time] = String(item.date || '').split(/ (?=\d{2}:\d{2}$)/);
    const cell = 'md:table-cell md:py-3 md:px-2 lg:px-4';
    const detail = `${cell} ${small} md:text-sm md:text-gray-700 dark:md:text-gray-300`;
    return `<tr class="relative block min-h-24 py-3 pl-[60px] text-xs md:table-row md:hover:bg-gray-50 dark:md:hover:bg-gray-700/25">
        <th scope="row" class="${cell} block font-normal mb-1">
            <div class="md:flex items-center gap-3">
                <div class="absolute left-0 top-1/2 -translate-y-1/2 md:relative md:top-auto md:translate-y-0 shrink-0 w-12 h-[72px] grid place-items-center rounded-lg overflow-hidden bg-gray-100 dark:bg-gray-700" aria-hidden="true">
                    <svg class="w-6 h-6 text-gray-400" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="2"><path d="M6 4v16l13-8Z"/></svg>
                    ${item.poster_url ? `<img src="${escapeHTML(item.poster_url)}" alt="" loading="lazy" class="absolute inset-0 w-full h-full object-cover">` : ''}
                </div>
                <div class="min-w-0 space-y-1">
                    <span class="block ${heading}">${escapeHTML(item.title || i18n.unavailable)}</span>
                    ${item.subtitle ? `<span class="block ${small}">${escapeHTML(item.subtitle)}</span>` : ''}
                </div>
            </div>
        </th>
        <td class="${detail} ${date || !item.player ? 'inline' : 'hidden'} tabular-nums">
            ${escapeHTML(date || i18n.unavailable)}
            ${time ? `<span class="md:block md:mt-1 ${small}">${escapeHTML(time)}</span>` : ''}
        </td>
        ${showPlayer ? `<td class="${detail} ${item.player ? 'inline' : 'hidden'}">
            ${date ? '<span class="md:hidden" aria-hidden="true">· </span>' : ''}${escapeHTML(item.player || i18n.unavailable)}
        </td>` : ''}
        <td class="${cell} block mt-1">
            <div class="flex items-center gap-2 max-w-xs md:max-w-none">
                <div class="h-1.5 md:h-2 flex-1 rounded-full bg-gray-200 dark:bg-gray-700 overflow-hidden">
                    <div class="h-full rounded-full ${percent === 100 ? 'bg-emerald-500' : 'bg-amber-400'}" style="width:${percent}%"></div>
                </div>
                <span class="font-semibold tabular-nums md:w-10 text-right md:text-sm ${percent === 100 ? 'md:text-emerald-700 dark:md:text-emerald-400' : ''}">${percent}%</span>
            </div>
        </td>
    </tr>`;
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
        container.innerHTML = skeleton(i18n.loadingHistory);
        try {
            const data = await sectionData(container, `${urls.getWatchHistoryUrl}?${new URLSearchParams({ page, search: query })}`);
            if (request !== version) return;
            if (!data?.success || !Array.isArray(data.history)) throw new Error(data?.message || i18n.loadError);
            const current = Number(data.pagination?.current_page) || page;
            const total = Math.max(1, Number(data.pagination?.total_pages) || 1);
            if (!data.history.length && current > total) return load(total);
            container.innerHTML = data.history.length ? historyTable(data.history, i18n) :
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
            if (request === version) offerRetry(container, i18n, () => load(page), i18n.loadError);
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
