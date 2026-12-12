import { escapeHTML } from './utils.js';

function matchReason(item, i18n) {
    if (item.match_type === 'trending') {
        return i18n.weeklyViewers.replace('{count}', item.weekly_viewers);
    }
    if (item.match_type === 'genre') {
        const genres = (item.shared_genres || []).join(', ');
        return genres ? `${i18n.matchGenre} ${genres}` : '';
    }
    if (item.shared_viewers === 1) return i18n.matchViewersOne;
    return i18n.matchViewers.replace('{count}', item.shared_viewers);
}

function subtitle(item, i18n) {
    if (item.media_type !== 'movie') return i18n.series;
    return item.year ? `${i18n.movie} · ${item.year}` : i18n.movie;
}

// A ilustração fica atrás da capa enquanto carrega e se o proxy falhar.
const gradients = [
    'from-indigo-950 via-purple-900 to-slate-900',
    'from-slate-950 via-cyan-900 to-indigo-950',
    'from-purple-950 via-rose-900 to-slate-950',
    'from-teal-950 via-emerald-900 to-slate-950',
];

function poster(item) {
    const color = [...item.key].reduce((sum, char) => sum + char.charCodeAt(0), 0) % gradients.length;
    return `
        <div class="relative aspect-[2/3] overflow-hidden rounded-xl bg-gradient-to-br ${gradients[color]} text-white flex flex-col items-center justify-center gap-3" aria-hidden="true">
            <svg class="w-9 h-9 opacity-70" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5">
                <rect x="2" y="3" width="20" height="18" rx="3"/><path d="M6 3v18M18 3v18M2 9h4m12 0h4M2 15h4m12 0h4M10 9l4 3-4 3z"/>
            </svg>
            <span class="line-clamp-3 px-2 text-center text-sm font-semibold break-words">${escapeHTML(item.title)}</span>
            ${item.poster_url ? `<img data-rec-poster src="${escapeHTML(item.poster_url)}" alt="" loading="lazy" class="absolute inset-0 w-full h-full object-cover">` : ''}
        </div>`;
}

export function renderRecommendationCard(item, i18n) {
    const title = escapeHTML(item.title);
    const reason = escapeHTML(matchReason(item, i18n));
    const body = `
        <div class="relative">
            ${poster(item)}
            ${item.rank ? `<span class="absolute left-2 top-2 bg-gray-950/90 text-white text-xs font-bold px-2 py-1 rounded-md">#${item.rank}</span>` : ''}
            ${item.item_url ? `<div class="absolute inset-0 rounded-xl bg-black/60 opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 transition-opacity flex items-center justify-center">
                <span class="text-white text-sm font-semibold">${escapeHTML(i18n.watchOnPlex)} ↗</span>
            </div>` : ''}
        </div>
        <p class="text-sm font-semibold text-gray-900 dark:text-gray-100 mt-2 truncate" title="${title}">${title}</p>
        <p class="text-xs text-gray-500 dark:text-gray-400">${escapeHTML(subtitle(item, i18n))}</p>
        <p class="text-xs text-purple-700 dark:text-purple-300 mt-1 line-clamp-2" title="${reason}">${reason}</p>`;
    return item.item_url
        ? `<a href="${escapeHTML(item.item_url)}" target="_blank" rel="noopener noreferrer" class="group block shrink-0 w-36 snap-start rounded-xl focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-purple-500">${body}</a>`
        : `<div class="shrink-0 w-36 snap-start">${body}</div>`;
}

export function setupRecommendations({ sections = [], trending = [], reason }, i18n, render) {
    if (!sections.length && !trending.length) {
        render([], reason);
        return;
    }
    const controls = document.getElementById('recommendations-controls');
    const modes = document.getElementById('recommendations-modes');
    const type = document.getElementById('recommendations-type');
    const genre = document.getElementById('recommendations-genre');
    const count = document.getElementById('recommendations-count');
    const pick = document.getElementById('recommendations-pick');
    const dialog = document.getElementById('recommendations-dialog');
    const result = document.getElementById('recommendations-result');
    const again = document.getElementById('recommendations-again');
    const watch = document.getElementById('recommendations-watch');

    const sources = {
        personal: sections,
        trending: [{ source: 'trending', items: trending.map((item, i) => ({ ...item, rank: i + 1 })) }],
    };
    let mode = sections.length ? 'personal' : 'trending';
    let visible = [];
    let remaining = [];
    let lastPick;

    document.getElementById('recommendations-section').addEventListener('error', event => {
        if (event.target.matches('img[data-rec-poster]')) event.target.remove();
    }, true);

    // O gênero é escolhido entre os títulos do tipo atual. Mantém a seleção
    // anterior quando possível, sem criar combinações que não têm resultado.
    function update() {
        const rows = sources[mode];
        const all = rows.flatMap(row => row.items);
        const types = new Set(all.map(item => item.media_type));
        if (!types.has(type.value)) type.value = '';
        type.classList.toggle('hidden', types.size < 2);
        const matchesType = item => !type.value || item.media_type === type.value;
        const genres = new Set(all.filter(matchesType).flatMap(item => item.genres || []));
        const previous = genre.value;
        genre.replaceChildren(genre.options[0]);
        for (const name of [...genres].sort((a, b) => a.localeCompare(b, 'pt-BR'))) {
            const option = document.createElement('option');
            option.value = name;
            option.textContent = name;
            genre.append(option);
        }
        if (genres.has(previous)) genre.value = previous;
        genre.classList.toggle('hidden', !genres.size);
        type.parentElement.classList.toggle('hidden', !genres.size && types.size < 2);
        const filtered = rows.map(row => ({
            ...row,
            items: row.items.filter(item => matchesType(item) && (!genre.value || item.genres?.includes(genre.value))),
        })).filter(row => row.items.length);

        visible = filtered.flatMap(row => row.items.map(item => ({ item, seed: row.seed })));
        remaining = [];
        count.textContent = visible.length === 1 ? i18n.oneSuggestion : i18n.suggestionCount.replace('{count}', visible.length);
        modes.querySelectorAll('button').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
        });
        render(filtered, reason);
    }

    function draw() {
        if (!remaining.length) {
            remaining = [...visible];
            // Ao recomeçar a rodada, o último título fica fora do primeiro sorteio.
            const last = remaining.findIndex(entry => entry.item === lastPick);
            if (last >= 0) remaining.push(...remaining.splice(last, 1));
        }
        const skipLast = remaining.length > 1 && remaining.at(-1).item === lastPick;
        const index = Math.floor(Math.random() * (remaining.length - Number(skipLast)));
        const [{ item, seed }] = remaining.splice(index, 1);
        lastPick = item;
        const context = seed ? `${i18n.becauseYouWatched} ${seed.title}` : i18n.trendingTitle;
        result.innerHTML = `
            <div class="w-1/3 shrink-0">${poster(item)}</div>
            <div class="min-w-0 break-words">
                <p class="text-xs text-gray-500 dark:text-gray-400">${escapeHTML(subtitle(item, i18n))}</p>
                <h4 id="recommendations-choice" class="mt-1 text-xl font-bold">${escapeHTML(item.title)}</h4>
                <p class="text-sm mt-1 text-gray-600 dark:text-gray-300">${escapeHTML(item.genres?.join(' · '))}</p>
                <p class="text-sm mt-3 font-medium text-purple-700 dark:text-purple-300">${escapeHTML(context)}</p>
                <p class="text-xs mt-1 text-gray-500 dark:text-gray-400">${escapeHTML(matchReason(item, i18n))}</p>
            </div>`;
        if (item.item_url) watch.href = item.item_url;
        else watch.removeAttribute('href');
        watch.classList.toggle('hidden', !item.item_url);
        again.classList.toggle('hidden', visible.length < 2);
        if (!dialog.open) dialog.showModal();
    }

    modes.classList.toggle('hidden', !sections.length || !trending.length);
    modes.querySelectorAll('button').forEach(button => {
        button.onclick = () => {
            if (mode === button.dataset.mode) return;
            mode = button.dataset.mode;
            update();
        };
    });
    type.onchange = genre.onchange = update;
    pick.onclick = again.onclick = draw;
    update();
    controls.classList.remove('hidden');
    pick.classList.remove('hidden');
}
