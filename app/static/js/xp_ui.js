// Elementos compartilhados com o perfil em Estatísticas e com a administração.
// O conteúdo recebido da API entra sempre como texto.
export function node(tag, text = '', classes = '') {
    const el = document.createElement(tag);
    el.textContent = text ?? '—';
    el.className = classes;
    return el;
}

// O mesmo contêiner de uma linha usado pelos grupos renderizados no servidor.
export function disclosure(classes, heading, ...children) {
    const detail = node('details', '', classes);
    detail.dataset.expand = '';
    const body = node('div', '', 'disclosure-body');
    body.append(...children);
    detail.append(heading, body);
    return detail;
}

const formatter = new Intl.NumberFormat(document.documentElement.lang || undefined);
export const number = value => formatter.format(value);

const paths = {
    day:'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0',
    week:'M4 20V10h3v10H4Zm6 0V4h4v16h-4Zm7 0v-7h3v7h-3Z',
    month:'M6 5h12a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3ZM7 3v4m10-4v4M3 10h18',
    trophy:'M6 3h12v6a6 6 0 0 1-12 0zM6 5H2q0 7 5 7M18 5h4q0 7-5 7M12 15v4m-5 2h10l-2-2H9z',
    check:'m5 12 4 4L19 6',
    lock:'M7 10V7a5 5 0 0 1 10 0v3M5 10h14v11H5Z',
    users:'M16 21v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2m11-14a4 4 0 1 1-8 0 4 4 0 1 1 8 0M17 4a4 4 0 0 1 0 7m1 4q4 1 4 6',
    clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
    alert:'M12 3 2 21h20ZM12 10v4m0 3v.1',
    arrow:'M4 12h15m-6-6 6 6-6 6',
    sync:'M4 10a8 8 0 0 1 14-3l2 3m0-5v5h-5M20 14a8 8 0 0 1-14 3l-2-3m0 5v-5h5',
    film:'M3 4h18v16H3zM7 4v16M17 4v16M3 9h4m-4 6h4m10-6h4m-4 6h4M7 12h10',
    tv:'M4 6h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2ZM8 2l4 4 4-4M8 22h8',
    moon:'M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14Z',
    camera:'M4 6h10a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2ZM16 10l6-4v12l-6-4',
    rocket:'M8 15C10 8 15 3 21 3c0 6-5 11-12 13ZM9 11H3l4-4h5m1 8v6l4-4v-5M6 16q-3 1-3 5 4 0 5-3M17 8a1 1 0 1 1-2 0 1 1 0 1 1 2 0',
    medal:'M5 3h5l2 4 2-4h5l-5 8m-4 0L5 3m13 13a6 6 0 1 1-12 0 6 6 0 1 1 12 0Zm-6-2v4m-2-2h4',
    off:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M6 6l12 12'
};

function icon(key, classes) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    const path = document.createElementNS(ns, 'path');
    for (const [attr,v] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'1.8',
        'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true',class:classes})) svg.setAttribute(attr,v);
    path.setAttribute('d', paths[key]);
    svg.append(path);
    return svg;
}

const achievementPaths = new Map([
    ['movie_marathon','film'], ['series_binger','tv'], ['night_owl','moon'],
    ['pioneer','rocket'], ['director_fan','camera'], ['time_traveler','clock'],
    ['weekend_warrior','month'], ['permanent','medal']
]);

export function achievementIcon(category) {
    return icon(achievementPaths.get(category) || 'trophy','w-5 h-5 shrink-0');
}

export function renderAchievementIcons(root) {
    for (const el of root.querySelectorAll('[data-ach-icon]:empty')) {
        el.append(achievementIcon(el.dataset.achIcon));
    }
}

const tones = {
    gray:'bg-gray-100 text-gray-700 dark:bg-gray-700 dark:text-gray-200',
    green:'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/50 dark:text-emerald-200',
    red:'bg-red-100 text-red-800 dark:bg-red-900/50 dark:text-red-200',
    amber:'bg-amber-100 text-amber-900 dark:bg-amber-900/50 dark:text-amber-200',
    indigo:'bg-indigo-100 text-indigo-800 dark:bg-indigo-900/60 dark:text-indigo-200'
};

export function badge(label, tone, key) {
    const el = node('span', label, 'xp-badge '+tones[tone]);
    if (key) el.prepend(icon(key,'w-4 h-4 shrink-0'));
    return el;
}

export function metric(label, value, key, tone='indigo') {
    const box = node('div','','xp-box flex flex-wrap gap-2 items-center !p-3');
    if (key) box.append(icon(key,'p-2 w-9 h-9 rounded-xl shrink-0 '+tones[tone]));
    const body = node('div','','min-w-0 flex-1');
    body.append(node('p',label,'xp-caption'),node('strong',value,'text-lg tabular-nums block'));
    box.append(body);
    return box;
}

export function progress(label, value, caption='') {
    const percent = Math.min(100, Math.max(0, Number(value) || 0));
    const box = node('div','','space-y-1.5');
    const line = node('div','','flex flex-wrap justify-between gap-1 text-xs font-semibold');
    line.append(node('span',caption),node('span',number(percent)+'%','tabular-nums'));
    const track = node('div','','h-3 bg-gray-200 dark:bg-gray-700 rounded-full overflow-hidden');
    for (const [key,v] of Object.entries({role:'progressbar','aria-label':label,'aria-valuenow':percent,
        'aria-valuemin':0,'aria-valuemax':100})) track.setAttribute(key,v);
    const fill = node('div','','h-full rounded-full bg-gradient-to-r from-indigo-500 to-purple-500 motion-safe:transition-[width] duration-700 w-0');
    track.append(fill);
    box.append(line,track);
    window.requestAnimationFrame(()=>window.requestAnimationFrame(()=>{ fill.style.width = percent+'%'; }));
    return box;
}

export function levelCard(level, i, balance, season) {
    const box = node('section','','xp-box flex flex-col gap-3 bg-gradient-to-br '+(season ?
        'from-amber-50 to-white dark:from-amber-900/25 dark:to-gray-800 !border-amber-200 dark:!border-amber-800' :
        'from-indigo-50 to-purple-50 dark:from-indigo-900/25 dark:to-purple-900/20 !border-indigo-200 dark:!border-indigo-800'));
    const title = node('div','','flex flex-wrap gap-2 items-center justify-between');
    title.append(badge(season ? season.name : i.permanent,season ? 'amber':'indigo',season?'month':'trophy'));
    if (season) title.append(badge(i.active,'green','check'));
    const main = node('div','','flex flex-wrap gap-3 items-center');
    const name = node('div','','flex-1 min-w-[7rem]');
    name.append(node('p',i.level+' '+level.level_number,'xp-caption font-semibold uppercase tracking-wide'),
        node('h4',level.level_name,'text-lg font-bold leading-tight'));
    const total = node('div','','ml-auto text-right');
    total.append(node('strong',number(level.xp),'block font-extrabold text-2xl tabular-nums '+(season ?
        'text-amber-800 dark:text-amber-300':'text-indigo-700 dark:text-indigo-300')),node('p',season?i.seasonXp:i.life,'xp-caption'));
    main.append(node('span',level.level_icon,'text-4xl'),name,total);
    const n = level.next_level;
    box.append(title,main,progress(season?.name || i.permanent,level.progress_percent,
        n ? i.remaining.replace('{xp}',number(level.xp_for_next_level)) : i.max));
    if (n) box.append(node('p',i.next+'  '+n.icon+' '+n.name,'text-sm font-medium'));
    if (season) {
        const footer = node('div','','flex flex-wrap items-center gap-2 text-xs font-medium');
        if (season.position) footer.append(badge(i.position+' #'+season.position,'amber'));
        if (season.days_remaining != null) footer.append(node('span',number(season.days_remaining)+' '+i.days));
        footer.append(node('span',i.end+' · '+season.next_reset_display));
        box.append(footer);
    }
    if (balance) {
        const detail = disclosure('mt-auto border-t border-gray-200 dark:border-gray-600',
            node('summary',i.detail,'cursor-pointer font-semibold pt-3'),
            node('p',balance.exact+' XP','font-bold mt-2'),node('p',i.fraction+' · '+balance.fraction+' XP'),
            node('p',i.missing+' · '+balance.missing+' XP'),node('p',i.hint,'xp-caption mt-2'));
        box.append(detail);
    }
    return box;
}
