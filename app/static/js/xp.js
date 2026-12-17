// Dados pessoais sob demanda. Texto de usuários, títulos e regras nunca vira HTML.
import {fetchAPI, formatarDataHora} from './utils.js';

const root = document.getElementById('xp-panel');
const find = selector => root.querySelector(selector);
const i = root.dataset;
const user = document.getElementById('xp-user');
const rows = find('[data-rows]');
const period = find('[data-period]');
const filters = find('[data-filters]');
const season = find('[name="season"]');
const personal = find('[data-personal]');
const next = find('[data-next-page]');
const prev = find('[data-prev]');
const csv = find('[data-csv]');
let view = 'levels', page = 1, historic = '', data, revision = 0;

function node(tag, text, classes = '') {
    const el = document.createElement(tag);
    el.textContent = text;
    el.className = classes;
    return el;
}

function progress(level, title) {
    const box = node('section', '', 'rounded-xl bg-indigo-50 dark:bg-indigo-950/40 p-4 space-y-2');
    box.append(node('p', title, 'text-xs font-semibold uppercase text-indigo-700 dark:text-indigo-300'),
        node('h4', level.level_icon+' '+i.level+' '+level.level_number+' · '+level.level_name+' · '+level.xp+' XP', 'font-bold text-lg'));
    const bar = node('progress', '', 'w-full accent-indigo-600 motion-safe:transition-all');
    bar.max = 100;
    bar.value = level.progress_percent;
    bar.setAttribute('aria-label', title);
    const n = level.next_level;
    box.append(bar, node('p', level.progress_percent+'% · '+(n ?
        level.xp_for_next_level+' XP → '+n.icon+' '+n.name : i.max)));
    personal.append(box);
}

function levels(list, current) {
    for (const [index, level] of list.entries()) {
        const n = index+1;
        const status = n < current ? '✓ '+i.earned : n === current ? i.current : n === current+1 ? i.next : '🔒 '+i.locked;
        rows.append(node('p', n+' · '+level.icon+' '+level.name+' · '+level.threshold+' XP · '+status,
            n === current ? 'font-bold text-indigo-700 dark:text-indigo-300' : ''));
    }
}

function option(row) {
    if (![...season.options].some(o => o.value === String(row.id))) {
        const el = node('option', row.name);
        el.value = row.id;
        season.append(el);
    }
}

async function load() {
    const request = ++revision;
    personal.replaceChildren();
    rows.replaceChildren();
    season.replaceChildren(season.options[0]);
    const args = new URLSearchParams();
    if (user?.value) args.set('user', user.value);
    try {
        const [profile, archive] = await Promise.all([fetchAPI(i.progress+'?'+args), fetchAPI(i.archive)]);
        if (request !== revision) return;
        data = profile;
        const active = data.season;
        if (data.enabled) {
            progress(data.level, i.permanent);
            const summary = node('div', '', 'grid grid-cols-3 text-center gap-2');
            for (const key of ['day','week','month']) {
                const box = node('div', period.querySelector('[value="'+key+'"]').textContent, 'p-2 rounded-lg bg-gray-50 dark:bg-gray-900');
                box.append(node('strong', data.summary[key]+' XP', 'block text-base'));
                summary.append(box);
            }
            personal.append(summary, node('p', i.sync+' · '+(data.synced ? formatarDataHora(data.synced) : '—')+
                (data.estimated ? ' · '+i.estimate : ''), 'text-xs'));
            if (active) {
                progress(active.level, [i.season,active.name,active.position && '#'+active.position,active.next_reset_display,
                    active.days_remaining != null && active.days_remaining+' '+i.days].filter(Boolean).join(' · '));
                if (active.id) option(active);
            }
            for (const m of data.missions || []) {
                personal.append(node('p', (m.done ? '✓ ' : '')+m.name+' · '+m.progress+'/'+m.goal+' · '+m.reward+' XP'));
            }
        }
        period.querySelector('[value="season"]').hidden = !active;
        if (!active && period.value === 'season') period.value = 'lifetime';
        for (const row of archive.rows || []) option(row);
        season.hidden = season.options.length === 1;
        find('[data-view="archive"]').hidden = !archive.rows?.length;
        await render(user ? 'events' : 'levels');
    } catch { rows.textContent = i.error; }
}

async function render(mode, offset = 1, past = '') {
    const request = ++revision;
    view = mode;
    page = offset;
    historic = past;
    for (const btn of root.querySelectorAll('[data-view]')) btn.setAttribute('aria-pressed', String(btn.dataset.view === view));
    filters.hidden = view !== 'events';
    period.hidden = view !== 'ranking' || !!historic;
    prev.hidden = page === 1;
    next.hidden = true;
    rows.replaceChildren();
    if (mode === 'levels') {
        if (!data?.enabled) { rows.textContent = i.empty; return; }
        levels(data.levels, data.level.level_number);
        if (data.season) {
            rows.append(node('h4', data.season.name, 'font-semibold pt-3'));
            levels(data.season.levels, data.season.level.level_number);
        }
        return;
    }
    const q = new URLSearchParams({page});
    if (view === 'events') {
        for (const el of filters.querySelectorAll('[name]')) if (el.value) q.set(el.name, el.value);
        if (user?.value) q.set('user', user.value);
        if (csv) csv.href = i.export+'?'+q;
    }
    if (view === 'ranking') {
        if (historic) q.set('season', historic);
        else q.set('period', period.value);
    }
    try {
        const result = await fetchAPI(i[view]+'?'+q);
        if (request !== revision) return;
        next.hidden = !result.more;
        for (const r of result.rows) {
            const line = node('div', '', 'rounded-lg p-3 break-words '+(r.mine ? 'bg-indigo-100 dark:bg-indigo-900' : 'bg-gray-50 dark:bg-gray-900'));
            if (view === 'events') {
                const label = find('option[value="'+r.type+'"]').textContent;
                const parts = r.type === 'play' || r.type === 'ignored' ?
                    [r.estimated && i.estimate,r.seconds+' s', i.base+' '+r.base,i.bonus+' '+r.bonus] : [];
                if (r.composition) parts.push(r.composition);
                parts.push(i.total+' '+r.total+' XP');
                line.append(node('strong', [formatarDataHora(r.date),label,r.title,r.reason,r.season,r.flag].filter(Boolean).join(' · ')),
                    node('p', parts.filter(Boolean).join(' · ')));
            } else if (view === 'archive') {
                option(r);
                const button = node('button', [r.name, formatarDataHora(r.end), r.participants+' '+i.participants,
                    r.forced_pending != null && i.forced+' '+r.forced_pending,'→'].filter(Boolean).join(' · '), 'text-left font-semibold');
                button.type = 'button';
                button.onclick = () => render('ranking',1,r.id);
                line.append(button);
            } else {
                line.append(node('strong', (['🥇','🥈','🥉'][r.position-1] || '#'+r.position)+' '),
                    node('span',r.avatar,'inline-block rounded-full px-2 bg-indigo-200 text-indigo-900'),
                    node('span',' '+r.name+' · '+r.icon+' '+r.level+' '+r.level_name+' · '+r.xp+' XP'));
            }
            rows.append(line);
        }
        if (!result.rows.length) rows.textContent = i.empty;
    } catch { if (request === revision) rows.textContent = i.error; }
}

root.ontoggle = () => { if (root.open) load(); };
user?.addEventListener('change', () => { if (root.open) load(); });
for (const btn of root.querySelectorAll('[data-view]')) btn.onclick = () => render(btn.dataset.view);
filters.onchange = () => render('events');
period.onchange = () => render('ranking');
prev.onclick = () => render(view,page-1,historic);
next.onclick = () => render(view,page+1,historic);
if (csv) csv.onclick = e => { if (!confirm(csv.textContent+'?')) e.preventDefault(); };
