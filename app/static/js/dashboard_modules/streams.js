import { dom, state } from './config.js';
import { fetchAPI } from '../utils.js';
import { escapeHtml } from './formatters.js';
import { syncStreamTimers, clearStreamTimers, streamMediaSignature } from './stream_timers.js';

let revision = 0;
let sessions = [];
const cards = new Map();
const normalize = value => String(value ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

function stateBadge(status) {
    const { i18n } = state;
    const badges = {
        paused: [i18n.paused, 'bg-amber-100 dark:bg-amber-900/50 text-amber-800 dark:text-amber-300'],
        buffering: [i18n.buffering, 'bg-blue-100 dark:bg-blue-900/50 text-blue-800 dark:text-blue-300'],
        playing: [i18n.playing, 'bg-emerald-100 dark:bg-emerald-900/50 text-emerald-800 dark:text-emerald-300']
    };
    const [label, color] = Object.hasOwn(badges, status) ? badges[status] :
        [status === 'stopped' ? i18n.stopped : i18n.notInformed, 'bg-gray-100 dark:bg-gray-700 text-gray-700 dark:text-gray-200'];
    return `<span class="inline-flex items-center rounded-full px-2 py-1 text-xs font-semibold ${color}">${label}</span>`;
}

function details(session) {
    const { i18n } = state;
    const sd = session.stream_details || {};
    const progress = typeof sd.transcode_progress === 'number'
        ? ` · ${Math.min(100, Math.max(0, sd.transcode_progress)).toFixed(1)}%` : '';
    const mode = sd.is_transcoding ? i18n.transcoding + progress :
        sd.is_transcoding === false ? i18n.directPlay : sd.stream;
    const line = (label, ...values) => `<div class="flex justify-between gap-2">
        <dt class="text-gray-500 dark:text-gray-400">${label}</dt>
        <dd class="text-right break-words min-w-0">${escapeHtml(values.filter(Boolean).join(' · ') || i18n.notInformed)}</dd>
    </div>`;
    return line(i18n.device, session.player, session.platform) +
        line('Stream', mode, sd.container) +
        line(i18n.video, sd.video_decision, sd.video_codec, sd.video_resolution) +
        line(i18n.audio, sd.audio_decision, sd.audio_codec);
}

function createCard(session) {
    const card = document.createElement('article');
    card.className = 'stream-card min-w-0 rounded-2xl p-3 sm:p-4 border border-gray-200 dark:border-gray-700 shadow-sm bg-white dark:bg-gray-800 text-gray-800 dark:text-gray-100';
    card.dataset.sessionKey = session.session_key;
    const key = escapeHtml(session.session_key);
    const image = src => src ? `<img class="absolute inset-0 w-full h-full object-cover" src="${escapeHtml(src)}" alt="">` : '';
    const name = session.user || state.i18n.notInformed;
    const platform = normalize(session.platform).replace(/[^a-z0-9-]/g, '');
    const device = [session.player, session.platform].filter(Boolean).join(' · ');
    const icon = normalize(device).includes('chromecast') ? 'chromecast' : platform || 'default';
    card.innerHTML = `
        <div class="flex gap-3">
            <div aria-hidden="true" class="relative shrink-0 w-16 sm:w-20 aspect-[2/3] self-start rounded-lg overflow-hidden grid place-items-center bg-gray-100 dark:bg-gray-700 text-gray-400">
                <svg class="w-8 h-8" fill="none" stroke="currentColor" stroke-width="1.5" viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="3"/><path d="m10 9 5 3-5 3z"/></svg>
                ${image(session.thumb_url)}
            </div>
            <div class="min-w-0 flex-1">
                <div class="flex items-center justify-between gap-1">
                    <span data-state></span>
                    <span class="platform-icon platform-${icon} shrink-0 !w-8 !h-8 !rounded-lg" title="${escapeHtml(session.platform)}"></span>
                </div>
                <h4 class="mt-1 font-bold leading-snug break-words">${escapeHtml(session.title || state.i18n.notInformed)}</h4>
                <p class="text-xs text-gray-500 dark:text-gray-400 break-words">${escapeHtml(session.subtitle)}</p>
                <div class="mt-2 flex items-center gap-2">
                    <span aria-hidden="true" class="relative shrink-0 grid place-items-center w-6 h-6 rounded-full overflow-hidden text-xs font-semibold bg-blue-100 text-blue-800">
                        ${escapeHtml(Array.from(name)[0])}${image(session.user_thumb)}
                    </span>
                    <span class="font-semibold text-sm truncate" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
                </div>
            </div>
        </div>
        <div class="flex flex-wrap items-center justify-between gap-1 mt-3 mb-1.5 text-xs tabular-nums font-medium">
            <span id="time-${key}"></span><span id="percent-${key}"></span>
        </div>
        <div class="w-full bg-gray-200 dark:bg-gray-700 rounded-full h-1.5 overflow-hidden">
            <div id="progress-${key}" class="bg-amber-400 h-full rounded-full transition-[width] duration-200 ease-linear"></div>
        </div>
        <details class="disclosure mt-3 text-xs">
            <summary class="cursor-pointer text-gray-600 dark:text-gray-300 font-semibold">
                ${state.i18n.streamDetails}<span class="block mt-1 font-normal truncate" data-device></span>
            </summary>
            <div class="disclosure-body">
                <dl class="space-y-1 mt-2 border-t border-gray-200 dark:border-gray-700 pt-2"></dl>
            </div>
        </details>`;
    card.querySelectorAll('img').forEach(img => img.addEventListener('error', () => img.remove(), { once: true }));
    return card;
}

function updateCard(session) {
    const key = session.session_key;
    const signature = JSON.stringify([streamMediaSignature(session), session.user_thumb,
        session.thumb_url, session.player, session.platform]);
    let card = cards.get(key);
    if (card?.dataset.signature !== signature) {
        const next = createCard(session);
        next.dataset.signature = signature;
        if (card) {
            next.querySelector('details').open = card.querySelector('details').open;
            card.replaceWith(next);
        } else {
            dom.activeStreamsContainer.append(next);
        }
        cards.set(key, next);
        card = next;
    }
    if (!card.dataset.state || card.dataset.state !== session.state) {
        card.dataset.state = session.state;
        card.querySelector('[data-state]').innerHTML = stateBadge(session.state);
    }
    const sd = session.stream_details || {};
    const mode = sd.is_transcoding ? state.i18n.transcoding : sd.is_transcoding === false ? state.i18n.directPlay : '';
    const description = [session.player || session.platform, mode, sd.video_resolution].filter(Boolean).join(' · ');
    const device = card.querySelector('[data-device]');
    if (device.textContent !== description) device.textContent = description;
    const html = details(session);
    const dl = card.querySelector('dl');
    if (dl.innerHTML !== html) dl.innerHTML = html;
}

function filterSessions() {
    const query = normalize(dom.streamSearch.value.trim());
    const mode = dom.streamFilter.value;
    let visible = 0;
    for (const session of sessions) {
        const matches = mode === 'all' || mode === session.state ||
            (mode === 'transcode' && session.stream_details?.is_transcoding);
        const found = matches && [session.title, session.subtitle, session.user, session.platform, session.player]
            .some(value => normalize(value).includes(query));
        cards.get(session.session_key).hidden = !found;
        if (found) visible++;
    }
    const count = query || mode !== 'all' ? `${visible}/${sessions.length}` : sessions.length;
    dom.streamCount.textContent = state.streamCount === '—' ? '—' : count;
    dom.streamEmpty.hidden = visible > 0;
    dom.streamEmpty.textContent = sessions.length ? state.i18n.noStreamMatch : state.i18n.noActiveStreams;
}

function busy(loading) {
    dom.activeStreamsContainer.setAttribute('aria-busy', String(loading));
    dom.streamRefresh.disabled = loading;
    dom.streamRefresh.querySelector('svg').classList.toggle('animate-spin', loading);
}

// WebSocket e HTTP disputam a mesma visualização. Um evento novo invalida
// qualquer consulta anterior, inclusive a primeira carga do painel.
export function receiveSessions(data) {
    revision++;
    busy(false);
    const valid = data?.success !== false && Array.isArray(data?.sessions);
    const container = dom.activeStreamsContainer;
    container.querySelectorAll('.stream-skeleton').forEach(el => el.remove());
    const count = document.querySelector('#active-streams-card [data-card-value]');
    dom.streamError.classList.toggle('hidden', valid);
    if (!valid) {
        clearStreamTimers();
        state.streamCount = '—';
        if (count) count.textContent = '—';
        dom.streamCount.textContent = '—';
        dom.streamEmpty.hidden = true;
        dom.streamError.textContent = sessions.length ? state.i18n.streamsStale : state.i18n.streamsUnavailable;
        return false;
    }

    const next = new Map();
    data.sessions.forEach((session, index) => {
        const key = String(session.session_key ?? '') || `unknown-${index}`;
        next.set(key, { ...session, session_key: key });
    });
    for (const [key, card] of cards) {
        if (!next.has(key)) {
            card.remove();
            cards.delete(key);
        }
    }
    sessions = [...next.values()];
    state.streamCount = sessions.length;
    if (count) count.textContent = state.streamCount;
    sessions.forEach(updateCard);
    syncStreamTimers(sessions);
    dom.streamUpdated.textContent = state.i18n.updatedAt.replace('{time}', new Date().toLocaleTimeString(document.documentElement.lang || 'pt-BR'));
    dom.streamFilters.classList.toggle('hidden', !sessions.length);
    filterSessions();
    return true;
}

export async function refreshSessions(request = fetchAPI(state.urls.activeStreamsUrl)) {
    const current = ++revision;
    busy(true);
    const data = await request.catch(() => null);
    return current === revision ? receiveSessions(data) : typeof state.streamCount === 'number';
}

export function setupStreams(initialRequest) {
    dom.activeStreamsContainer.innerHTML = '<div class="stream-skeleton h-44 rounded-xl animate-pulse bg-gray-200 dark:bg-gray-700"></div>'.repeat(2);
    dom.streamRefresh.addEventListener('click', () => refreshSessions());
    dom.streamSearch.addEventListener('input', filterSessions);
    dom.streamFilter.addEventListener('change', filterSessions);
    return refreshSessions(initialRequest);
}
