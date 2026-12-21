import {fetchAPI, formatarDataHora} from '../utils.js';

import {node, metric, badge, progress} from '../xp_ui.js';

const statesUI = {
    synced:['green','check'], warnings:['amber','alert'], running:['indigo','sync'],
    disabled:['gray','off'], temporary:['amber','clock'], permanent:['red','alert'], configuration:['red','alert'],
    unavailable:['red','alert'], waiting:['gray','clock']
};

export function setupMonitor() {
    const root = document.getElementById('xp-monitor');
    if (!root || root.ontoggle) return;
    const find = q => root.querySelector(q);
    const i = JSON.parse(root.dataset.labels);
    const status = find('[data-status]');
    const states = Object.fromEntries([...find('[data-state]').options].map(o => [o.value,o.text]));
    const outbox = find('[data-outbox]');
    const date = t => t ? formatarDataHora(t) : '—';
    const num = n => n?.toLocaleString(document.documentElement.lang || undefined) ?? '—';
    let page = 1, batch = 1, timer, debounce, revision = 0, active = false;
    const visible = () => root.open && !document.hidden && root.getClientRects().length;
    const onScreen = () => root.getBoundingClientRect().bottom > 0 && root.getBoundingClientRect().top < window.innerHeight;

    function action(row, value) {
        const user = document.getElementById('xp-user');
        if (value === 'review') {
            const report = find('[data-report]');
            report.hidden = false;
            report.replaceChildren(node('h5', [row.username,row.source,row.code,row.message].filter(Boolean).join(' · '), 'font-bold'));
            const details = {attempted:date(row.attempted), failures:row.failures, ...row.counters, retry:date(row.retry)};
            for (const [key,v] of Object.entries(details)) report.append(node('p', i[key]+' · '+num(v)));
            report.focus();
            return;
        }
        document.getElementById('xp-admin').open = true;
        if (![...user.options].some(o => o.value === row.id)) user.add(new window.Option(row.username,row.id));
        user.value = row.id;
        if (value === 'events' || value === 'adjustment') {
            document.getElementById('xp-panel').dispatchEvent(new CustomEvent('xp:inspect',{detail:value === 'events' ? '' : value}));
        } else {
            user.dispatchEvent(new Event('change'));
            if (value === 'adjust') document.getElementById('xp-delta').focus();
            else document.querySelector('[data-job="'+(value === 'pending' ? 'sync' : value)+'"]').click();
        }
    }

    function render(data) {
        const values = {...data.stats, season:data.season, last:date(data.schedule?.last), next:date(data.schedule?.next)};
        const section = (target, fields) => find(target).replaceChildren(...fields.map(([key,icon,tone]) =>
            metric(i[key],num(values[key]),icon,tone)));
        section('[data-stats]', [['users','users'],['synced','check','green'],['pending','clock',values.pending?'amber':'gray'],
            ['errors','alert',values.errors?'red':'gray']]);
        section('[data-performance]', [['day','day'],['week','week'],['month','month'],['missions','trophy','green']]);
        const diagnostics = find('[data-diagnostics]');
        diagnostics.replaceChildren();
        for (const key of ['processed','duplicates','ignored','overlap','missing','limited','notices','closing','running','season','last','next']) {
            const box = node('div','','flex flex-wrap justify-between items-center gap-2');
            const alert = ['notices','missing','closing'].includes(key) && values[key];
            box.append(node('span',i[key],'xp-caption'),badge(num(values[key]),alert?'amber':'gray',alert?'alert':null));
            diagnostics.append(box);
        }
        const t = data.task;
        const task = find('[data-progress]');
        task.replaceChildren();
        if (t) {
            const label = t.state === 'pending' ? i.queue : i[t.state];
            task.append(progress(i.syncLabel,t.percent,label+' · '+num(t.done)+' / '+num(t.total)),
                node('p',[i.success+' '+num(t.success),i.errors+' '+num(t.failed),i.elapsed+' '+num(t.elapsed)+' s'].join(' · '),'xp-caption mt-2'));
        }
        const table = find('table');
        table.classList.toggle('xp-no-season',!data.season);
        const headers = [...root.querySelectorAll('th')].map(h=>h.textContent);
        const list = find('tbody');
        const focused = list.contains(document.activeElement) ? document.activeElement.closest('tr').rowIndex : null;
        list.replaceChildren();
        for (const row of data.rows) {
            const tr = node('tr','','border-t dark:border-gray-700');
            const state = badge(states[row.state],...(statesUI[row.state] || statesUI.waiting));
            const pending = row.pending ? badge(num(row.pending),'amber','clock') : '0';
            if (row.pending) pending.setAttribute('aria-label',i.pendingBadge+' · '+num(row.pending));
            const values = [row.username,row.level,num(row.xp),row.season_level,num(row.season_xp),date(row.synced),state,pending];
            values.forEach((value,index)=>{
                const td = node('td','','p-2');
                td.dataset.label = headers[index];
                if (value instanceof window.Element) td.append(value);
                else td.append(node('span',value));
                tr.append(td);
            });
            const cell = node('td','','p-2');
            const select = find('template').content.firstElementChild.cloneNode(true);
            select.setAttribute('aria-label',i.action+' · '+row.username);
            select.onchange = () => {
                if (select.value) action(row,select.value);
                select.selectedIndex = 0;
            };
            cell.append(select);
            tr.append(cell);
            list.append(tr);
        }
        if (focused && list.rows[focused-1]) list.rows[focused-1].querySelector('select').focus({preventScroll:true});
        status.textContent = data.rows.length ? '' : i.empty;
        find('[data-prev]').disabled = page === 1;
        find('[data-page]').textContent = page;
        find('[data-next]').disabled = !data.more;
        active = data.stats.running > 0 || ['pending','running'].includes(t?.state);
    }

    async function load(force=false) {
        clearTimeout(timer);
        if (!visible()) return;
        const id = ++revision;
        status.textContent = i.loading;
        status.classList.add('motion-safe:animate-pulse');
        const params = new URLSearchParams({page,q:find('[data-search]').value,state:find('[data-state]').value,sort:find('[data-sort]').value});
        if (force) params.set('refresh','1');
        try {
            const result = await fetchAPI(root.dataset.url+'?'+params);
            if (revision !== id) return;
            render(result);
            if (active && visible()) timer = setTimeout(() => {
                timer = null;
                if (onScreen()) load();
            },15000);
         } catch { if (revision === id) status.textContent = i.error; }
        finally { if (revision === id) status.classList.remove('motion-safe:animate-pulse'); }
    }
    async function deliveries() {
        if (!visible() || !outbox.open) return;
        const list = find('ul');
        list.textContent = i.loading;
        try {
            const data = await fetchAPI(root.dataset.deliveries+'?page='+batch);
            list.textContent = data.rows.length ? '' : i.empty;
            const names = {...i,pending:i.queue,running:i.delivery,retry:i.retrying};
            for (const d of data.rows) {
                const line = node('li',[d.username,d.kind,d.channel,names[d.state],i.attempts+' '+d.attempts,
                    date(d.last),d.next && i.retry+' '+date(d.next)].filter(Boolean).join(' · '),'break-words');
                for (const op of ['retry','cancel']) {
                    if (op === 'retry' ? d.state !== 'failed' : !['failed','retry','pending','manual'].includes(d.state)) continue;
                    const btn = node('button',op === 'retry' ? i.repeat : i.cancel,'btn m-1');
                    btn.type = 'button';
                    btn.onclick = async () => {
                        if (!confirm(i.confirm+' '+btn.textContent+' · '+d.username+' · '+d.channel)) return;
                        btn.disabled = true;
                        try {
                            await fetchAPI(root.dataset.deliveries,'POST',{id:d.id,action:op,confirm:true});
                            await deliveries();
                            load();
                        } catch { list.textContent = i.error; }
                    };
                    line.append(btn);
                }
                list.append(line);
            }
            find('[data-back]').disabled = batch === 1;
            find('[data-forward]').disabled = !data.more;
        } catch { list.textContent = i.error; }
    }
    outbox.ontoggle = deliveries;
    find('[data-back]').onclick = () => { batch--; deliveries(); };
    find('[data-forward]').onclick = () => { batch++; deliveries(); };
    find('[data-prev]').onclick = () => { page--; load(); };
    find('[data-next]').onclick = () => { page++; load(); };
    find('[data-update]').onclick = () => { load(true); deliveries(); };
    find('[data-search]').oninput = () => {
        clearTimeout(debounce);
        debounce = setTimeout(() => { page=1; find('[data-report]').hidden=true; load(); },400);
    };
    for (const field of root.querySelectorAll('[data-state],[data-sort]')) field.onchange = () => { page=1; find('[data-report]').hidden=true; load(); };
    new window.IntersectionObserver(entries => {
        if (entries[0].isIntersecting && active && !timer) load();
    }).observe(root);
    root.ontoggle = () => { load(); deliveries(); };
    root.addEventListener('xp:update', () => load());
    document.addEventListener('visibilitychange', () => { if (active) load(); });
    document.querySelector('[data-subtab="xp"]').addEventListener('click', () => load());
}
