import {setupStore} from './xp_store.js';
import {fetchAPI, formatarDataHora} from './utils.js';
import {node, number, badge, metric, progress, levelCard, achievementIcon, disclosure} from './xp_ui.js';
import {medals} from './medals.js';

const root = document.getElementById('xp-panel');
const find = selector => root.querySelector(selector);
const i = root.dataset;
const user = document.getElementById('xp-user');
const rows = find('[data-rows]');
const period = find('[data-period]');
const filters = find('[data-filters]');
const season = find('[name="season"]');
const personal = root.closest('.xp-hub').querySelector('[data-personal]');
const next = find('[data-next-page]');
const prev = find('[data-prev]');
const csv = find('[data-csv]');
const tabs = [...root.querySelectorAll('[data-view]')];
let view = user ? 'events' : 'levels', page = 1, historic = null, data, revision = 0;

function button(label, action) {
    const btn = node('button',label,'btn xp-button');
    btn.type = 'button';
    btn.onclick = action;
    return btn;
}

function loading(target) {
    const skeleton = node('div','','space-y-3 motion-safe:animate-pulse');
    skeleton.append(node('span',i.loading,'sr-only'));
    for (let n=0;n<3;n++) skeleton.append(node('div','','bg-gray-100 dark:bg-gray-700 h-12 rounded-xl'));
    target.replaceChildren(skeleton);
}

function message(target, retry) {
    const box = node('div','','xp-box text-center space-y-3');
    box.append(node('p',retry ? i.error : i.empty, retry ? 'text-red-700 dark:text-red-300':'xp-caption'));
    if (retry) box.append(button(i.retry,retry));
    target.replaceChildren(box);
}

function levels(list, current, title) {
    const grid = node('div','','xp-grid');
    for (const [index, level] of list.entries()) {
        const n = index+1;
        const card = node('div','','xp-box flex flex-col gap-2 '+(n === current ?
            'ring-2 ring-indigo-500 !bg-indigo-50 dark:!bg-indigo-950/50' : ''));
        const status = n < current ? badge(i.earned,'green','check') : n === current ?
            badge(i.current,'indigo','trophy') : n === current+1 ? badge(i.next,'amber','arrow') : badge(i.locked,'gray','lock');
        const header = node('div','','flex items-center justify-between flex-wrap gap-2');
        header.append(node('span',level.icon,'text-2xl'),status);
        card.append(header,node('p',i.level+' '+n,'xp-caption'),node('h5',level.name,'font-bold'),
            node('span',number(level.threshold)+' XP','mt-auto tabular-nums'));
        grid.append(card);
    }
    rows.append(node('h4',title,'font-bold pt-2'),grid);
}

function missions() {
    const groups = JSON.parse(i.groups);
    const descriptions = new Map(JSON.parse(i.missions).map(([name,index,text])=>[name,{index,text}]));
    for (const [index,label] of groups.entries()) {
        const grid = node('div','','xp-grid');
        for (const m of data.missions) {
            const entry = descriptions.get(m.name);
            if ((entry?.index ?? 0) !== index) continue;
            const box = node('article','','xp-box flex flex-col gap-3');
            box.append(badge(m.done ? i.complete : i.progressing,m.done?'green':'gray',m.done?'check':'clock'),
                node('h5',m.name,'font-bold text-base'),
                node('p',entry?.text.replace('{n}',number(m.goal)) || label,'xp-caption flex-1'),
                progress(m.name,Math.round(100*m.progress/m.goal),i.goal+'  '+number(m.progress)+' / '+number(m.goal)),
                node('p',i.reward+' · '+number(m.reward)+' XP','font-semibold text-indigo-700 dark:text-indigo-300'));
            grid.append(box);
        }
        if (grid.childElementCount) rows.append(node('h4',label,'font-bold pt-2'),grid);
    }
}

function option(row) {
    if (![...season.options].some(o => o.value === String(row.id))) {
        const el = node('option', row.name);
        el.value = row.id;
        season.append(el);
    }
}

function statement(r) {
    const label = [...filters.querySelector('[name=type]').options].find(o => o.value === r.type)?.textContent;
    const heading = node('summary','','cursor-pointer p-3');
    const line = node('div','','xp-event');
    const info = node('div','','flex-1 min-w-[7rem] space-y-1');
    const extras = node('div','','flex flex-wrap gap-1');
    const title = node('strong',r.title || label,'block');
    if (r.type === 'achievement') {
        title.className = 'flex gap-2 items-center';
        title.prepend(achievementIcon(r.category));
    }
    info.append(title);
    if (r.title) info.append(node('p',label,'xp-caption'));
    const date = node('p',formatarDataHora(r.date),'xp-caption');
    if (r.season) date.append(node('span',r.season,'block'));
    if (r.reason) info.append(node('p',r.reason,'text-sm'));
    const limited = r.breakdown?.some(([key])=>key===i.limited);
    if (limited) extras.append(badge(i.limited,'amber','alert'));
    if (r.estimated) extras.append(badge(i.estimate,'gray'));
    if (r.flag) extras.append(badge(r.flag,'amber','alert'));
    if (r.bonus > 0) extras.append(badge(i.bonus+' +'+number(r.bonus)+' XP','indigo','trophy'));
    if (extras.childElementCount) info.append(extras);
    const tone = r.type === 'ignored' || !r.total ? 'gray' : r.total < 0 ? 'red' : 'green';
    line.append(info,date,badge((r.total>0?'+':'')+number(r.total)+' XP',tone));
    heading.append(line);
    const list = node('dl','','grid grid-cols-2 gap-2 p-3 text-sm bg-gray-50 dark:bg-gray-900/50');
    for (const [key,value] of r.breakdown || []) {
        if (key !== i.units) list.append(node('dt',key),node('dd',value,'text-right font-semibold'));
    }
    return disclosure('border-b border-gray-200 dark:border-gray-700 last:border-0', heading, list);
}

function ranking(list) {
    const podium = node('div','','flex flex-col sm:flex-row sm:justify-center gap-3 sm:gap-5');
    podium.dataset.podium = '';
    if (historic) rows.append(button(historic.name+' · '+i.closed,()=>render('archive')));
    for (const r of list) {
        const medal = medals[r.position-1];
        const card = node('article','','flex gap-3 p-3 min-w-0 items-center border rounded-2xl '+(medal ?
            'sm:flex-col sm:justify-end sm:w-1/3 sm:max-w-xs sm:pb-5 bg-gradient-to-b to-white dark:to-gray-800 '+medal.card :
            'border-gray-200 dark:border-gray-700 flex-wrap')+(r.mine?' ring-2 ring-indigo-500':''));
        const avatar = node('span',r.avatar,'relative shrink-0 grid place-items-center bg-gray-100 dark:bg-gray-700 rounded-full font-bold '+(medal ?
            'w-12 h-12 sm:w-16 sm:h-16 mb-2 ring-2 '+medal.ring : 'w-9 h-9'));
        avatar.setAttribute('aria-hidden','true');
        if (r.thumb && r.thumb.startsWith('/') && !r.thumb.startsWith('//')) {
            const photo = node('img','','absolute inset-0 w-full h-full rounded-full object-cover');
            photo.alt = '';
            photo.loading = 'lazy';
            photo.addEventListener('error', () => photo.remove(), {once:true});
            photo.src = r.thumb;
            avatar.append(photo);
        }
        if (medal) avatar.append(node('span',['🥇','🥈','🥉'][r.position-1],'absolute -bottom-2 px-2 rounded-full shadow-sm '+medal.badge));
        const body = node('div','','min-w-0 w-full '+(medal?'sm:text-center':'flex-1'));
        body.append(node('strong','#'+r.position+' '+r.name+(r.mine?' ('+i.you+')':''),'block'),
            node('p',r.icon+' '+i.level+' '+r.level+' · '+r.level_name,'xp-caption'));
        const total = node('span',number(r.xp)+' XP','font-bold text-base tabular-nums');
        card.append(avatar,body);
        if (medal) {
            body.append(total);
            podium.append(card);
        } else {
            card.append(total);
            rows.append(card);
        }
    }
    if (podium.childElementCount) rows.prepend(podium);
}

function selectTab(mode) {
    for (const btn of tabs) {
        const selected = btn.dataset.view === mode;
        btn.classList.toggle('active',selected);
        btn.setAttribute('aria-selected',String(selected));
        btn.tabIndex = selected ? 0 : -1;
        if (selected) find('#xp-results').setAttribute('aria-labelledby',btn.id);
    }
}

async function render(mode, offset = 1, past = null) {
    if (!data) return;
    const request = ++revision;
    view = mode;
    page = offset;
    historic = past;
    selectTab(view);
    filters.hidden = view !== 'events';
    period.hidden = view !== 'ranking' || !!historic;
    prev.hidden = page === 1;
    next.hidden = true;
    const counter = find('[data-page-label]');
    counter.hidden = true;
    rows.replaceChildren();
    if (mode === 'levels') {
        if (!data.enabled) return message(rows);
        levels(data.levels, data.level.level_number,i.permanent);
        if (data.season) levels(data.season.levels,data.season.level.level_number,data.season.name);
        return;
    }
    if (mode === 'missions') return missions();
    const q = new URLSearchParams({page});
    if (view === 'events') {
        for (const el of filters.querySelectorAll('[name]')) if (el.value && (el.type !== 'checkbox' || el.checked)) q.set(el.name, el.value);
        if (user?.value) q.set('user', user.value);
        if (csv) csv.href = i.export+'?'+q;
    }
    if (view === 'ranking') {
        if (historic) q.set('season', historic.id);
        else q.set('period', period.value);
    }
    try {
        loading(rows);
        const result = await fetchAPI(i[view]+'?'+q);
        if (request !== revision) return;
        rows.replaceChildren();
        next.hidden = !result.more;
        counter.hidden = !result.more && page === 1;
        counter.querySelector('span').textContent = page;
        if (!result.rows.length) return message(rows);
        if (view === 'ranking') return ranking(result.rows);
        if (view === 'events') {
            const list = node('div','','xp-box !p-0');
            const head = node('div','','xp-event-head xp-caption font-semibold bg-gray-50 dark:bg-gray-900/50 rounded-t-2xl');
            head.append(node('span',i.item),node('span',i.date),node('span',i.total,'text-right'));
            list.append(head,...result.rows.map(statement));
            rows.append(list);
            return;
        }
        for (const r of result.rows) {
            option(r);
            const btn = button('',()=>render('ranking',1,r));
            btn.className = 'xp-box w-full flex flex-wrap items-center justify-between gap-2 text-left hover:border-amber-500';
            btn.append(node('strong',r.name),badge(i.closed,'gray','lock'),node('span',formatarDataHora(r.end)),
                node('span',r.participants+' '+i.participants));
            if (r.forced_pending != null) btn.append(badge(i.forced+' '+r.forced_pending,'amber','alert'));
            rows.append(btn);
        }
    } catch { if (request === revision) message(rows,()=>render(mode,offset,past)); }
}

async function load() {
    const request = ++revision;
    data = null;
    if (csv) csv.removeAttribute('href');
    loading(personal);
    rows.replaceChildren();
    const selected = season.value;
    season.replaceChildren(season.options[0]);
    const args = new URLSearchParams();
    if (user?.value) args.set('user', user.value);
    try {
        const profile = await fetchAPI(i.progress+'?'+args);
        if (request !== revision) return;
        data = profile;
        const store = document.getElementById('xp-store');
        if (!user && store) {
            let saved = false;
            try { saved = !!sessionStorage.getItem('xp:resgate:'+store.dataset.account); } catch { /* sem armazenamento */ }
            if (data.store_available || saved) setupStore(store);
        }
        const active = data.season;
        personal.replaceChildren();
        if (!data.enabled && !user) {
            root.closest('.xp-hub').hidden = true;
            return;
        }
        if (data.enabled) {
            const cards = node('div','','xp-cards');
            cards.append(levelCard(data.level,i,data.balance));
            if (active) {
                cards.append(levelCard(active.level,i,active.balance,active));
                if (active.id) option(active);
            }
            const summary = node('div','','xp-totals');
            for (const key of ['day','week','month']) {
                summary.append(metric(period.querySelector('[value="'+key+'"]').textContent,
                    number(data.summary[key])+' XP',key,key==='day'?'green':'indigo'));
            }
            personal.append(cards,summary,node('p',i.sync+' · '+(data.synced ? formatarDataHora(data.synced) : '—')+
                (data.estimated ? ' · '+i.estimate : ''),'xp-caption text-right'));
        }
        period.querySelector('[value="season"]').hidden = !active;
        if (!active && period.value === 'season') period.value = 'lifetime';
        find('[data-view="missions"]').hidden = !data.missions?.length;
        if (root.open) await explore(selected);
    } catch { if (request === revision) message(personal,load); }
}

async function explore(selected='') {
    // O arquivo pertence ao perfil, mas a aba e os filtros podem mudar durante a consulta.
    const profile = data;
    const request = revision;
    selectTab(user?'events':'levels');
    loading(rows);
    try {
        const archive = await fetchAPI(i.archive);
        if (data !== profile) return;
        for (const row of archive.rows || []) option(row);
        if (request === revision && [...season.options].some(o=>o.value===selected)) season.value = selected;
        season.hidden = season.options.length === 1;
        find('[data-view="archive"]').hidden = !archive.rows?.length;
    } catch {
        if (data !== profile) return;
        find('[data-view="archive"]').hidden = false;
    }
    if (request === revision) await render(user?'events':'levels');
}

root.ontoggle = () => {
    if (!root.open) return;
    if (user) load();
    else if (data) explore(season.value);
};
if (!user) load();
user?.addEventListener('change', () => { if (root.open) load(); });
for (const btn of tabs) btn.onclick = () => render(btn.dataset.view);
find('[role=tablist]').onkeydown = e => {
    const visible = tabs.filter(b=>!b.hidden);
    const index = visible.indexOf(e.target);
    const destination = {ArrowLeft:(index+visible.length-1)%visible.length,ArrowRight:(index+1)%visible.length,
        Home:0,End:visible.length-1}[e.key];
    if (destination === undefined) return;
    e.preventDefault();
    visible[destination].focus();
    visible[destination].click();
};
function clearFilters(type='') {
    for (const el of filters.querySelectorAll('[name]')) {
        if (el.type === 'checkbox') el.checked = false;
        else el.value = el.name === 'type' ? type : '';
    }
}
find('[data-clear]').onclick = () => { clearFilters(); render('events'); };
filters.onchange = () => render('events');
period.onchange = () => render('ranking');
prev.onclick = () => render(view,page-1,historic);
next.onclick = () => render(view,page+1,historic);
if (csv) csv.onclick = e => { if (!confirm(csv.textContent+'?')) e.preventDefault(); };
root.addEventListener('xp:inspect', e => {
    clearFilters(e.detail);
    if (root.open) load();
    else root.open = true;
    root.scrollIntoView({block:'center'});
});
