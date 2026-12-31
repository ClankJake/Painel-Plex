import {node, badge, metric, progress, number} from './xp_ui.js';
import {formatarDataHora} from './utils.js';

export const statuses = {
    pending:'Na fila', processing:'Em processamento', completed:'Benefício aplicado', manual_review:'Revisão administrativa',
    closed:'Encerrado sem compensação', expired:'Expirado', refunded:'XP devolvido', failed:'Falha na entrega'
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
        if (!response.ok || data.success !== true || (key && method==='POST' && !(Object.hasOwn(statuses,data.status) && Number.isInteger(data.id)))) {
            const error = new Error(data.message || 'Resposta inesperada.');
            if (response.status >= 400 && response.status < 500 && response.status !== 408) {
                error.status = response.status;
                error.definitive = ([400,404,409].includes(response.status) && data.business === true) ||
                    (response.status===422 && data.status==='refunded' && Number.isInteger(data.id));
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
    if (!p || !Object.keys(p).length) return 'Condições originais indisponíveis';
    switch (item.reward_type || item.type) {
    case 'extra_days': return !p.days?'Dias extras · prazo indisponível':'+'+p.days+(p.days === 1?' dia':' dias')+' de assinatura';
    case 'extra_screen_temp': return !p.hours?'Tela extra · duração indisponível':'+1 tela por '+p.hours+' h';
    default: return !p.percent || !p.validity_days?'Cupom · condições indisponíveis':p.percent+'% de desconto · válido por '+p.validity_days+' dias';
    }
}

function conditions(item) {
    const labels = {month:'por mês', season:'por temporada', lifetime:'no total'};
    const rules = [];
    if (item.max_per_user) rules.push(item.max_per_user+' por pessoa '+labels[item.limit_period]);
    if (item.cooldown_days) rules.push('Intervalo de '+item.cooldown_days+' dias');
    if (item.max_stock === null) rules.push('Estoque ilimitado');
    else rules.push('Estoque restante de '+(item.max_stock-item.stock_used));
    if (item.reward_type === 'discount_coupon') rules.push('Uso único e pessoal');
    if (item.preview?.available_at) rules.push('Disponível em '+formatarDataHora(item.preview.available_at));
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

function couponCode(row) {
    const group = node('div','','space-y-2');
    const code = node('code',row.code,'block break-all select-all text-indigo-800 dark:text-indigo-200 font-bold');
    const feedback = node('span','','xp-caption');
    feedback.role = 'status';
    const copy = button('Copiar código',async ()=>{
        let ok = false;
        try {
            await navigator.clipboard.writeText(row.code);
            ok = true;
        } catch {
            // A seleção precisa ficar dentro do dialog modal.
            const range = document.createRange();
            range.selectNodeContents(code);
            const selection = window.getSelection();
            selection.removeAllRanges();
            selection.addRange(range);
            try { ok = document.execCommand('copy'); } catch { /* seleção manual */ }
        }
        feedback.textContent = ok ? 'Código copiado.' : 'Selecione o código e copie manualmente.';
    });
    group.append(code,copy,feedback);
    if (!row.used && row.status === 'completed') group.append(node('p',
        'Use o cupom ao escolher o plano em Minha conta. Válido uma vez, somente para esta conta.','xp-caption'));
    return group;
}

export function redemption(row) {
    const box = node('div','','xp-box !p-3 space-y-2 break-words [overflow-wrap:anywhere]');
    const head = node('div','','flex flex-wrap gap-2 items-center justify-between');
    const [tone,icon] = {completed:['green','check'],manual_review:['amber','alert'],failed:['red','alert'],
        processing:['indigo','sync'],pending:['gray','clock'],refunded:['indigo','trophy']}[row.status] || ['gray','off'];
    head.append(node('strong',row.name),badge(row.used?'Cupom utilizado':statuses[row.status],tone,icon));
    box.append(head, node('p',benefit(row)+' · '+number(row.cost_xp)+' XP'),
        node('p','Resgate #'+row.id+' · '+formatarDataHora(row.date),'xp-caption'));
    if (row.expires_at) box.append(node('p','Validade até '+formatarDataHora(row.expires_at),'xp-caption'));
    if (row.refunded_at) box.append(node('p',number(row.cost_xp)+' XP devolvidos em '+formatarDataHora(row.refunded_at)));
    if (row.code) box.append(couponCode(row));
    if (row.user_id) box.append(node('p',row.username+' · ID '+row.user_id,'xp-caption'));
    if (row.review && row.status !== 'manual_review') box.append(badge(statuses.manual_review,'amber','alert'));
    if (row.pending && !waiting(row)) box.append(badge('Sincronização pendente','amber','sync'));
    if (row.status === 'manual_review') box.append(node('p','Pedido registrado. O saldo permanece reservado durante a análise.','xp-caption'));
    if (row.partial) box.append(badge('Entrega parcial','amber','clock'),
        node('p','Identificamos uma diferença no período do benefício e estamos verificando a situação.','xp-caption'));
    if (row.status === 'closed') box.append(node('p',
        'Resgate encerrado após análise administrativa. O XP permaneceu debitado e o benefício não foi concedido novamente.','xp-caption'));
    if (row.stale) box.append(badge('Pendente há mais de 24 horas','amber','alert'));
    else if (row.old) box.append(badge('Pendente há mais de uma hora','amber','clock'));
    return box;
}

function waiting(row) {
    return ['pending','processing'].includes(row.status);
}

export function rewardCard(item, confirm, balance) {
    const box = node('article','','xp-box flex flex-col gap-3 break-words [overflow-wrap:anywhere]');
    const heading = node('div','','flex flex-wrap items-center justify-between gap-2');
    heading.append(node('span',item.icon,'text-3xl'),badge(number(item.cost_xp)+' XP','indigo','trophy'));
    box.append(heading,node('h4',item.name,'font-bold text-base'),node('p',benefit(item),'font-medium'));
    if (item.description) box.append(node('p',item.description,'xp-caption whitespace-pre-wrap'));
    box.append(node('p',conditions(item),'xp-caption mt-auto'));
    if (item.max_stock !== null && [1,2,3].includes(item.max_stock-item.stock_used)) {
        box.append(badge('Últimas unidades','amber','alert'));
    }
    const action = button('Resgatar',()=>confirm(item),true);
    action.dataset.reward = item.id;
    action.disabled = !confirm || !!item.reason;
    if (balance < item.cost_xp) {
        const missing = item.cost_xp-balance;
        box.append(progress('Saldo para resgate',Math.floor(balance*100/item.cost_xp),
            number(balance)+' / '+number(item.cost_xp)+' XP'),
        node('p',(missing===1?'Falta ':'Faltam ')+number(missing)+' XP para resgatar.','xp-caption'));
    }
    if (item.reason && item.reason !== 'Saldo insuficiente.') {
        const reason = node('p',item.reason,'text-xs text-amber-800 dark:text-amber-300');
        if (item.preview?.available_at) reason.dataset.until = item.preview.available_at;
        box.append(reason);
    }
    box.append(action);
    return box;
}

export function setupStore(root) {
    if (!root || root.dataset.ready) return;
    root.dataset.ready = '1';
    const find = key => root.querySelector('[data-'+key+']');
    const url = root.dataset.url, dialog = root.querySelector('dialog'), content = find('content');
    const feedback = find('feedback'), offers = find('offers');
    const storage = 'xp:resgate:'+root.dataset.account;
    let pending, busy = false, timer, generation = 0, mode, visibleHistory, originId;
    let outstanding = [];
    let attempts = 0, misses = 0, poll, catalogRevision = 0, offset = 0;
    try { pending = JSON.parse(sessionStorage.getItem(storage)); } catch { pending = null; }

    function remember(intent) {
        pending = intent;
        try {
            if (intent) sessionStorage.setItem(storage,JSON.stringify(intent));
            else sessionStorage.removeItem(storage);
        } catch { /* Mantém a intenção em memória se o armazenamento estiver bloqueado. */ }
    }

    function open(title, view) {
        mode = view;
        visibleHistory = null;
        generation++;
        document.getElementById('store-title').textContent = title;
        content.replaceChildren();
        if (!dialog.open) dialog.showModal();
        dialog.scrollTop = 0;
    }
    find('close').onclick = ()=>dialog.close();
    dialog.oncancel = e=>{ if (find('close').disabled) e.preventDefault(); };
    dialog.onclose = ()=>{
        if (dialog.open) return;
        visibleHistory = null;
        generation++;
        const previous = offers.querySelector('[data-reward="'+originId+'"]');
        if (originId) (previous && !previous.disabled ? previous : find('history')).focus({preventScroll:true});
        originId = null;
    };
    function entry(row) {
        const labels = {admin_opening:'Crédito inicial',play:'Reprodução',mission:'Missão',streak:'Sequência',
            achievement:'Conquista',adjustment:'Ajuste administrativo',reward_redeem:'Resgate',reward_refund:'Estorno',
            season_reset:'Fim da temporada'};
        const line = node('div','','flex items-center justify-between gap-2 flex-wrap');
        const detail = node('div');
        detail.append(node('strong',labels[row.source] || row.source),
            node('p',formatarDataHora(row.date)+(row.rate ? ' · '+row.rate+'%':''),'xp-caption'));
        const debit = row.amount.startsWith('-');
        line.append(detail,badge((debit?'':'+')+row.amount+' XP',debit?'gray':'green',debit?'arrow':'check'));
        return line;
    }
    async function history(page=1, statement=false, status='', fromAlert=false) {
        open(statement?'Extrato da loja':'Meus resgates','history');
        if (!statement) visibleHistory = [page,statement,status,fromAlert];
        const current = ++generation;
        content.textContent = 'Carregando…';
        try {
            const data = await request(url+(statement?'/entries':'/redemptions')+'?'+new URLSearchParams({page,status}));
            if (current !== generation) return;
            // Após a última decisão, o filtro do aviso esconderia o resultado.
            if (fromAlert && status && !data.rows.length) return history();
            content.replaceChildren(...data.rows.map(statement?entry:redemption));
            if (statement) content.prepend(node('p','As frações são acumuladas. Os resgates usam pontos inteiros.','xp-caption'));
            if (statement && data.totals) {
                const t = data.totals;
                content.prepend(node('p','Débitos de '+number(t.debited)+' XP · '+number(t.refunded)+' XP devolvidos · '+
                    number(t.reserved)+' XP reservados · Gasto líquido de '+number(t.net)+' XP','font-medium'));
            }
            if (!data.rows.length) content.append(node('p',statement?'Nenhum lançamento.':'Você ainda não fez resgates.'));
            if (!statement) content.prepend(button('Atualizar resgates',()=>{
                attempts = 0;
                account();
                load();
                history(page,false,status,fromAlert);
            }));
            if (!statement && (page>1 || data.more || status || data.rows.length>5)) {
                const select = node('select','','xp-input');
                select.setAttribute('aria-label','Filtrar por estado');
                for (const [value,label] of Object.entries({'':'Todos os estados',...statuses})) {
                    const option = node('option',label);
                    option.value = value;
                    select.append(option);
                }
                select.value = status;
                select.onchange = ()=>history(1,false,select.value);
                content.prepend(select);
            }
            if (page > 1 || data.more) content.append(pager(page,data.more,n=>history(n,statement,status)));
            find('close').focus();
        } catch (error) {
            if (current === generation) content.replaceChildren(error.message,button('Tentar novamente',()=>history(page,statement,status)));
        }
    }
    find('statement').onclick = ()=>history(1,true);
    find('history').onclick = ()=>history();

    function lockOffers() {
        for (const btn of offers.querySelectorAll('button')) btn.disabled = true;
    }

    function retry(message) {
        feedback.replaceChildren(node('p',message),button('Verificar resgate',()=>check(true)));
        if (misses>=2 && pending?.key && !pending.rid) feedback.append(button('Reenviar o mesmo pedido',()=>submit(pending)));
        if (pending && !pending.rid) lockOffers();
    }

    function showOutstanding(rows) {
        outstanding = rows;
        const box = find('outstanding');
        box.replaceChildren();
        box.hidden = !rows.length;
        if (!rows.length) return;
        const review = rows.filter(r=>r.status==='manual_review').length;
        const line = node('div','','xp-box !p-3 flex flex-wrap items-center gap-2');
        if (review) line.append(badge(review===1?'1 resgate em análise':review+' resgates em análise','amber','alert'));
        if (rows.length > review) line.append(badge((rows.length-review)+' em processamento','indigo','sync'));
        line.append(node('p','O pedido está registrado e o saldo permanece reservado. Acompanhe em Meus resgates.','xp-caption'),
            button('Ver detalhes',()=>history(1,false,review===rows.length?'manual_review':'',true)));
        box.append(line);
    }

    async function checkOutstanding() {
        const seq = catalogRevision;
        const {rows} = await request(url+'/pending');
        if (seq !== catalogRevision || !Array.isArray(rows)) return;
        if (rows.length !== outstanding.length || rows.some((r,i)=>
            r.id!==outstanding[i].id || r.status!==outstanding[i].status)) {
            account();
            await load('Situação dos resgates atualizada.');
            if (visibleHistory) await history(...visibleHistory);
        }
    }

    function schedule() {
        clearTimeout(poll);
        if ((!pending && !outstanding.length) || document.hidden || busy) return;
        if (attempts>=8) {
            retry('A confirmação está demorando. Consulte Meus resgates ou verifique novamente.');
            return;
        }
        poll = setTimeout(()=>check(false),Math.min(30000,2500*2**attempts));
    }

    async function check(manual=false, submitted=false) {
        if ((!pending && !outstanding.length) || busy || (document.hidden && !manual)) return;
        clearTimeout(poll);
        if (manual) attempts = 0;
        attempts++;
        busy = true;
        const intent = pending;
        if (intent && !intent.rid) lockOffers();
        try {
            if (!intent) return await checkOutstanding();
            if (outstanding.some(row=>row.id!==intent.rid) && intent.rid) await checkOutstanding();
            const result = await request(url+'/status','GET',undefined,intent.key);
            if (result.found === false) {
                misses++;
                retry('Pedido ainda não localizado. A confirmação pode estar a caminho.');
                return;
            }
            const row = result.row;
            if (!result.found || !Number.isInteger(row?.id) || !Object.hasOwn(statuses,row.status) ||
                !row.payload || !row.date || !row.name || !Number.isInteger(row.cost_xp)) throw new Error();
            if (waiting(row)) {
                misses = 0;
                if (submitted || !intent.rid) {
                    remember({...intent,rid:row.id});
                    if (row.type === 'extra_days') account();
                    await load();
                }
                retry('Em processamento. Acompanhe em Meus resgates.');
                return;
            }
            remember(null);
            misses = attempts = 0;
            const success = row.status === 'completed';
            if (row.type !== 'discount_coupon') account();
            const fresh = await load(statuses[row.status]+' · '+row.name);
            if (visibleHistory) {
                await history(...visibleHistory);
            } else if (manual || (!dialog.open && root.open) || dialog.open && mode === 'submit') {
                open(success?'Resgate concluído':statuses[row.status],'receipt');
                content.append(redemption(row));
                if (fresh) content.append(node('p','Saldo atual de '+number(fresh.balance)+' XP','font-semibold'));
                content.append(button('Meus resgates',()=>history(),true));
                find('close').focus();
            }
        } catch {
            if (pending) retry('Ainda não foi possível confirmar. A chave do pedido foi preservada.');
        } finally {
            busy = false;
            if (mode === 'submit' && dialog.open) dialog.close();
            schedule();
        }
    }

    async function submit(intent) {
        if (busy || pending && !pending.rid && pending.key !== intent.key) return;
        clearTimeout(poll);
        busy = true;
        remember(intent);
        lockOffers();
        open('Confirmar resgate','submit');
        find('close').disabled = true;
        content.textContent = 'Confirmando resgate…';
        let registered = false;
        try {
            await request(url+'/'+intent.id+'/redeem','POST',{version:intent.version},intent.key);
            registered = true;
        } catch (error) {
            if (error.definitive) {
                remember(null);
                dialog.close();
                await load(error.message);
            } else {
                content.replaceChildren(node('p','O resgate pode ter sido concluído. Verifique o resultado antes de resgatar novamente.'),
                    button('Consultar com a mesma chave',()=>check(true),true));
                retry('Confirmação pendente. Sua intenção está salva.');
            }
        } finally {
            busy = false;
            find('close').disabled = false;
            if (dialog.open) find('close').focus();
        }
        if (registered) await check(true,true);
        else schedule();
    }

    function confirmReward(item) {
        if (busy || pending && !pending.rid) return;
        originId = item.id;
        open('Confirmar resgate','confirm');
        const p = item.preview;
        const key = Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('');
        const values = node('dl','','xp-box !p-3 space-y-2');
        function pair(label,value) {
            const line = node('div','','flex flex-wrap gap-2 justify-between');
            line.append(node('dt',label,'xp-caption'),node('dd',value,'font-semibold'));
            values.append(line);
        }
        pair('Saldo atual',number(p.balance)+' XP');
        pair('Custo',number(item.cost_xp)+' XP');
        pair('Saldo após resgate',number(p.remaining)+' XP');
        if (item.reward_type === 'extra_days') {
            pair('Vencimento atual',formatarDataHora(p.before));
            pair('Novo vencimento',formatarDataHora(p.after));
        } else {
            if (item.reward_type === 'extra_screen_temp') {
                pair('Limite atual',p.before+' telas');
                pair('Novo limite',p.after+' telas');
                pair('Duração',item.payload.hours+' h');
            }
            pair('Previsão de expiração',formatarDataHora(p.expected_end));
        }
        content.append(node('h4',item.icon+' '+item.name,'text-lg font-bold break-words'),
            node('p',benefit(item)),values,node('p',conditions(item),'xp-caption'),
            button('Confirmar por '+number(item.cost_xp)+' XP',()=>submit({id:item.id,version:item.version,key}),true));
    }

    function tick() {
        clearTimeout(timer);
        if (document.hidden) return;
        const timers = root.querySelectorAll('[data-until]');
        let delay = root.open ? 1000 : 2147483647;
        for (const el of timers) {
            const t = Math.max(0,Math.ceil((Date.parse(el.dataset.until)-Date.now()-offset)/1000));
            if (!t && !busy) {
                if (el.dataset.screen) account();
                load().then(()=>{ if (visibleHistory) history(...visibleHistory); });
                return;
            }
            if (!root.open) {
                delay = Math.min(delay,Math.max(1,t)*1000);
                continue;
            }
            const time = [Math.floor(t/3600),Math.floor(t/60)%60,t%60].map(v=>String(v).padStart(2,'0')).join(':');
            const soon = el.dataset.screen && t <= 3600;
            el.classList.toggle('text-amber-800',!!soon);
            el.classList.toggle('dark:text-amber-300',!!soon);
            el.textContent = (soon?'Expira em ':el.dataset.screen?'Termina em ':'Disponível em ')+time;
        }
        if (timers.length) timer = setTimeout(tick,delay);
    }

    function account() {
        document.dispatchEvent(new CustomEvent('xp:account'));
    }

    async function load(message='') {
        const seq = ++catalogRevision;
        clearTimeout(timer);
        if (!offers.children.length) offers.textContent = 'Carregando…';
        try {
            const data = await request(url);
            if (seq !== catalogRevision) return;
            root.hidden = !data.enabled && !data.has_history && !data.total && !pending;
            find('summary').replaceChildren(metric('Saldo resgatável',number(data.balance)+' XP','trophy'),
                metric('XP debitado',number(data.debited ?? data.spent)+' XP','arrow'),
                metric('Resgates',number(data.total),'check','green'),
                metric('Telas extras ativas',number(data.active.length),'tv'));
            find('summary').firstChild.title = 'Saldo com frações · '+data.exact_balance+' XP';
            find('summary').children[1].title = 'Total antes de estornos. Consulte o extrato para ver as reservas e o gasto líquido.';
            offset = Date.parse(data.server_time)-Date.now();
            const active = find('active');
            active.replaceChildren();
            if (data.active.length) active.append(node('p',data.contracted ?
                'Plano de '+data.contracted+(data.contracted===1?' tela':' telas')+' · '+data.active.length+
                (data.active.length===1?' temporária':' temporárias')+' · Limite atual de '+data.screens :
                'Plano ilimitado · As telas temporárias mantêm a validade original.','font-medium'));
            for (const row of data.active) {
                const line = node('div','','flex flex-wrap items-center gap-2 [overflow-wrap:anywhere]');
                const time = node('span','','tabular-nums');
                time.dataset.until = row.expires_at;
                time.dataset.screen = '1';
                line.append(badge(row.name,'green','clock'),time,node('span','Até '+formatarDataHora(row.expires_at),'xp-caption'));
                active.append(line);
            }
            offers.replaceChildren(...data.items.map(item=>rewardCard(item,confirmReward,data.balance)));
            if (!data.items.length) offers.textContent = data.reason || 'Nenhuma recompensa disponível no momento.';
            feedback.textContent = message;
            showOutstanding(data.outstanding || []);
            if (pending && !pending.rid) retry('Acompanhe a confirmação do resgate.');
            schedule();
            tick();
            return data;
        } catch (error) {
            if (seq !== catalogRevision) return;
            root.hidden = false;
            offers.replaceChildren(error.message,button('Tentar novamente',()=>load()));
            if (pending) retry('A confirmação continua pendente.');
        }
    }
    root.querySelector('summary').setAttribute('aria-expanded',String(root.open));
    root.addEventListener('toggle',()=>{
        root.querySelector('summary').setAttribute('aria-expanded',String(root.open));
        tick();
    });
    document.addEventListener('visibilitychange',()=>{
        clearTimeout(poll);
        tick();
        if (!document.hidden && (pending || outstanding.length) && attempts<8) check();
    });
    load().then(()=>{ if (pending && !document.hidden) check(); });
}
