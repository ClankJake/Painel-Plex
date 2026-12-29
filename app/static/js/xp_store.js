import {node, badge, metric, number} from './xp_ui.js';
import {formatarDataHora} from './utils.js';

export const statuses = {
    pending:'Na fila', processing:'Em processamento', completed:'Concluído',
    expired:'Expirado', refunded:'Estornado', failed:'Falhou'
};

export function button(text, action, primary=false) {
    const btn = node('button',text,primary ?
        'btn min-h-10 px-4 py-2 bg-indigo-600 hover:bg-indigo-700 text-white disabled:opacity-50' : 'btn xp-button');
    btn.type = 'button';
    btn.onclick = action;
    return btn;
}

export async function request(url, method='GET', body, key) {
    const controller = new AbortController();
    const timer = setTimeout(()=>controller.abort(),15000);
    try {
        const headers = {'Content-Type':'application/json'};
        if (key) headers['Idempotency-Key'] = key;
        const response = await fetch(url,{method, headers, body:JSON.stringify(body), signal:controller.signal});
        const data = await response.json();
        if (!response.ok || data.success !== true || (key && !(data.status in statuses && data.id))) {
            const error = new Error(data.message || 'Resposta inesperada.');
            if (response.status >= 400 && response.status < 500 && response.status !== 408) {
                error.status = response.status;
            }
            throw error;
        }
        return data;
    } catch (error) {
        if (error.status) throw error;
        throw new Error('Não foi possível confirmar a resposta. Verifique sua conexão.');
    } finally { clearTimeout(timer); }
}

export function benefit(item) {
    const p = item.payload;
    switch (item.reward_type || item.type) {
    case 'extra_days': return '+'+p.days+(p.days === 1?' dia':' dias')+' de assinatura';
    case 'extra_screen_temp': return '+1 tela por '+p.hours+' h';
    default: return p.percent+'% de desconto · válido por '+p.validity_days+' dias';
    }
}

function conditions(item) {
    const labels = {month:'por mês', season:'por temporada', lifetime:'no total'};
    const rules = [];
    if (item.max_per_user) rules.push(item.max_per_user+' por pessoa '+labels[item.limit_period]);
    if (item.cooldown_days) rules.push('Intervalo de '+item.cooldown_days+' dias');
    if (item.max_stock !== null) rules.push('Estoque restante de '+(item.max_stock-item.stock_used));
    if (item.reward_type === 'discount_coupon') rules.push('Uso único e pessoal');
    if (item.preview.available_at) rules.push('Disponível em '+formatarDataHora(item.preview.available_at));
    return rules.join(' · ');
}

export function pager(page, more, load) {
    const bar = node('div','','flex gap-3 flex-wrap items-center justify-end');
    const prev = button('Anterior',()=>load(page-1));
    const next = button('Próxima',()=>load(page+1));
    prev.disabled = page === 1;
    next.disabled = !more;
    bar.append(prev,node('span','Página '+page,'xp-caption'),next);
    return bar;
}

export function redemption(row) {
    const box = node('div','','xp-box !p-3 space-y-1 break-words');
    const head = node('div','','flex flex-wrap gap-2 items-center justify-between');
    head.append(node('strong',row.name),badge(row.used?'Utilizado':statuses[row.status],
        row.status === 'completed' ? 'green':'gray'));
    box.append(head, node('p',benefit(row)+' · '+number(row.cost_xp)+' XP'),
        node('p',formatarDataHora(row.date)+(row.expires_at?' · Validade até '+formatarDataHora(row.expires_at):''),'xp-caption'));
    if (row.code) box.append(node('code',row.code,'block break-all select-all text-indigo-800 dark:text-indigo-200 font-bold'));
    if (row.user_id) box.append(node('p',row.username+' · ID '+row.user_id+' · Resgate #'+row.id,'xp-caption'));
    if (row.pending) box.append(badge('Sincronização pendente','amber','sync'));
    return box;
}

export function setupStore(root) {
    if (!root || root.dataset.ready) return;
    root.dataset.ready = '1';
    const find = key => root.querySelector('[data-'+key+']');
    const url = root.dataset.url, dialog = root.querySelector('dialog'), content = find('content');
    const feedback = find('feedback'), offers = find('offers');
    const storage = 'xp:resgate:'+root.dataset.account;
    let pending, busy = false, timer, generation = 0;
    try { pending = JSON.parse(sessionStorage.getItem(storage)); } catch { pending = null; }

    function remember(intent) {
        pending = intent;
        try {
            if (intent) sessionStorage.setItem(storage,JSON.stringify(intent));
            else sessionStorage.removeItem(storage);
        } catch { /* Mantém a intenção em memória se o armazenamento estiver bloqueado. */ }
    }

    function open(title) {
        document.getElementById('store-title').textContent = title;
        content.replaceChildren();
        if (!dialog.open) dialog.showModal();
        dialog.scrollTop = 0;
    }
    find('close').onclick = ()=>dialog.close();
    dialog.oncancel = e=>{ if (busy) e.preventDefault(); };
    dialog.onclose = ()=>{ generation++; };
    function entry(row) {
        const labels = {admin_opening:'Crédito inicial',play:'Reprodução',mission:'Missão',streak:'Sequência',
            achievement:'Conquista',adjustment:'Ajuste',reward_redeem:'Resgate',reward_refund:'Estorno',
            season_reset:'Fim da temporada'};
        const line = node('div','','flex items-center justify-between gap-2 flex-wrap');
        const detail = node('div');
        detail.append(node('strong',labels[row.source] || row.source),
            node('p',formatarDataHora(row.date)+(row.rate ? ' · '+row.rate+'%':''),'xp-caption'));
        line.append(detail,badge(row.amount+' XP',row.amount.startsWith('-')?'gray':'green'));
        return line;
    }
    async function history(page=1, statement=false) {
        open(statement?'Extrato da loja':'Meus resgates');
        const current = ++generation;
        content.textContent = 'Carregando…';
        try {
            const data = await request(url+(statement?'/entries':'/redemptions')+'?page='+page);
            if (current !== generation) return;
            content.replaceChildren(...data.rows.map(statement?entry:redemption));
            if (statement) content.prepend(node('p','As frações são acumuladas. Os resgates usam pontos inteiros.','xp-caption'));
            if (!data.rows.length) content.textContent = statement?'Nenhum lançamento.':'Você ainda não fez resgates.';
            if (page > 1 || data.more) content.append(pager(page,data.more,n=>history(n,statement)));
            find('close').focus();
        } catch (error) {
            if (current === generation) content.replaceChildren(error.message,button('Tentar novamente',()=>history(page,statement)));
        }
    }
    find('statement').onclick = ()=>history(1,true);
    find('history').onclick = ()=>history();

    async function submit(intent) {
        if (busy) return;
        busy = true;
        remember(intent);
        find('close').disabled = true;
        content.textContent = 'Confirmando resgate…';
        try {
            const result = await request(url+'/'+intent.id+'/redeem','POST',{version:intent.version},intent.key);
            remember(null);
            dialog.close();
            await load(result.status === 'processing' ? 'Em processamento. Acompanhe em Meus resgates.' :
                'Resgate concluído! '+result.name+(intent.coupon?' · Consulte o código em Meus resgates.':''));
        } catch (error) {
            if (error.status) {
                remember(null);
                dialog.close();
                await load(error.message);
            } else {
                content.replaceChildren(node('p',error.message+' O resgate pode ter sido concluído.'),
                    button('Consultar com a mesma chave',()=>submit(intent),true));
                retry();
            }
        } finally {
            busy = false;
            find('close').disabled = false;
            if (dialog.open) find('close').focus();
            else find('history').focus({preventScroll:true});
        }
    }

    function retry() {
        offers.replaceChildren(node('p','Resgate sem confirmação. Consulte o resultado antes de fazer outro.'),
            button('Verificar resgate',()=>{
                open('Verificar resgate');
                submit(pending);
            },true));
    }

    function confirmReward(item, balance) {
        open('Confirmar resgate');
        const preview = item.preview;
        const key = Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
        content.append(node('h4',item.icon+' '+item.name,'text-lg font-bold break-words'),
            node('p',benefit(item)+' · '+number(item.cost_xp)+' XP'),
            node('p','Saldo de '+number(balance)+' XP → '+number(balance-item.cost_xp)+' XP','font-semibold'));
        if (item.reward_type === 'extra_days') content.append(node('p','Novo vencimento em '+formatarDataHora(preview.after)));
        if (item.reward_type === 'extra_screen_temp') content.append(node('p','Limite de '+preview.before+' → '+preview.after+' telas'));
        content.append(node('p',conditions(item),'xp-caption'),button('Confirmar por '+number(item.cost_xp)+' XP',
            ()=>submit({id:item.id,version:item.version,key,coupon:item.reward_type==='discount_coupon'}),true));
    }

    function card(item, balance) {
        const box = node('article','','xp-box flex flex-col gap-3 break-words');
        const heading = node('div','','flex items-center justify-between gap-2');
        heading.append(node('span',item.icon,'text-3xl'),badge(number(item.cost_xp)+' XP','indigo','trophy'));
        box.append(heading,node('h4',item.name,'font-bold text-base'),node('p',benefit(item),'font-medium'));
        if (item.description) box.append(node('p',item.description,'xp-caption'));
        const action = button('Resgatar',()=>confirmReward(item,balance),true);
        box.append(node('p',conditions(item),'xp-caption mt-auto'));
        if (item.reason) {
            box.append(node('p',item.reason,'text-xs text-amber-800 dark:text-amber-300'));
            action.disabled = true;
        }
        box.append(action);
        return box;
    }

    function countdown(rows, serverTime) {
        clearInterval(timer);
        const active = find('active');
        active.replaceChildren();
        if (!rows.length) return;
        const offset = Date.parse(serverTime) - Date.now();
        const timers = rows.map(row=>{
            const line = node('div','','flex flex-wrap items-center gap-2');
            const remaining = node('span','','tabular-nums');
            line.append(badge(row.name,'green','clock'),remaining);
            active.append(line);
            return {remaining,end:Date.parse(row.expires_at)};
        });
        function tick() {
            for (const {remaining,end} of timers) {
                const t = Math.max(0,Math.ceil((end-Date.now()-offset)/1000));
                remaining.textContent = 'Termina em '+[Math.floor(t/3600),Math.floor(t/60)%60,t%60]
                    .map(v=>String(v).padStart(2,'0')).join(':');
                if (!t) {
                    clearInterval(timer);
                    if (!busy) load();
                    return;
                }
            }
        }
        timer = setInterval(tick,1000);
        tick();
    }

    async function load(message='') {
        offers.textContent = 'Carregando…';
        feedback.textContent = message;
        try {
            const data = await request(url);
            root.hidden = !data.enabled && !data.total && !pending;
            find('summary').replaceChildren(metric('Saldo resgatável',number(data.balance)+' XP','trophy'),
                metric('Resgates',number(data.total),'check','green'),
                metric('Telas extras ativas',number(data.active.length),'tv'));
            find('summary').firstChild.title = 'Saldo com frações · '+data.exact_balance+' XP';
            countdown(data.active, data.server_time);
            const screens = document.getElementById('user-screen-limit');
            if (screens && data.screens) screens.textContent = data.screens;
            if (pending) return retry();
            offers.replaceChildren(...data.items.map(item=>card(item,data.balance)));
            if (!data.items.length) offers.textContent = data.reason || 'Nenhuma recompensa disponível no momento.';
        } catch (error) {
            root.hidden = false;
            offers.replaceChildren(error.message,button('Tentar novamente',()=>load()));
        }
    }
    load();
}
