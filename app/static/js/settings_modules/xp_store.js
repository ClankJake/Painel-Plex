import {node, badge, metric, number} from '../xp_ui.js';
import {request, button, benefit, statuses, pager, redemption} from '../xp_store.js';

const types = {extra_days:'Dias extras',extra_screen_temp:'Tela temporária',discount_coupon:'Cupom de desconto'};
const periods = {lifetime:'Vitalício',month:'Mês calendário',season:'Temporada'};
const metrics = {total:'Resgates',spent:'XP gasto',days:'Dias concedidos',screens:'Telas extras ativas',
    coupons:'Cupons emitidos',used:'Cupons utilizados',pending:'Pendências',failed:'Falhas e estornos'};

function option(value, label) {
    const el = node('option',label);
    el.value = value;
    return el;
}

// O histórico aceita texto livre. Um crédito exige uma conta escolhida na lista.
function userSearch(container, url, filter) {
    const key = filter ? 'store-filter-user' : 'store-credit-user';
    const label = node('label','Usuário');
    const wrap = node('div','','relative');
    const input = node('input','','xp-input');
    const list = node('ul','','w-full mt-1 max-h-48 overflow-y-auto rounded-lg border border-gray-300 dark:border-gray-600 shadow-lg bg-white dark:bg-gray-900');
    if (filter) list.classList.add('absolute','z-20');
    const hint = node('p','','xp-caption mt-1');
    label.htmlFor = input.id = key;
    input.type = 'search';
    input.placeholder = 'Digite o nome, login ou ID';
    input.autocomplete = 'off';
    input.maxLength = 100;
    input.required = !filter;
    list.id = key+'-users';
    list.setAttribute('role','listbox');
    list.setAttribute('aria-label','Usuários encontrados');
    hint.setAttribute('role','status');
    input.setAttribute('role','combobox');
    input.setAttribute('aria-autocomplete','list');
    input.setAttribute('aria-controls',list.id);
    wrap.append(input,list);
    container.append(label,wrap,hint);

    let timer, revision = 0, selected, active, users;
    function close() {
        clearTimeout(timer);
        revision++;
        active = -1;
        list.hidden = true;
        list.replaceChildren();
        input.setAttribute('aria-expanded','false');
        input.removeAttribute('aria-activedescendant');
        hint.textContent = '';
    }
    function choose(user) {
        close();
        selected = user;
        input.value = user.username+' · ID '+user.id;
        input.setCustomValidity('');
        if (filter) filter();
    }
    async function suggest(term, current) {
        try {
            const data = await request(url+'/users?'+new URLSearchParams({q:term}));
            if (current !== revision) return;
            users = data.users;
            if (!users.length) {
                hint.textContent = 'Nenhum usuário encontrado.';
                return;
            }
            users.forEach((user,index)=>{
                const row = node('li','','cursor-pointer px-3 py-2 break-words hover:bg-gray-100 dark:hover:bg-gray-800 aria-selected:bg-indigo-100 dark:aria-selected:bg-indigo-900');
                row.id = list.id+'-'+index;
                row.setAttribute('role','option');
                row.setAttribute('aria-selected','false');
                const name = user.name && user.name !== user.username ? user.name+' · ' : '';
                row.append(node('strong',user.username),node('div',name+'ID '+user.id,'xp-caption'));
                row.onmousedown = event=>event.preventDefault();
                row.onclick = ()=>choose(user);
                list.append(row);
            });
            list.hidden = false;
            input.setAttribute('aria-expanded','true');
        } catch {
            if (current === revision) hint.textContent = 'Falha ao buscar usuários. Tente novamente.';
        }
    }
    function search() {
        close();
        const term = input.value.trim();
        if (term && !selected) timer = setTimeout(suggest,250,term,revision);
    }
    input.oninput = ()=>{
        selected = null;
        if (!filter) input.setCustomValidity('Selecione um usuário na lista.');
        search();
    };
    input.onfocus = search;
    input.onblur = close;
    input.onkeydown = event=>{
        if (event.isComposing) return;
        if (event.key === 'Escape' && !list.hidden) {
            event.preventDefault();
            close();
        } else if (event.key === 'Enter') {
            event.preventDefault();
            if (active >= 0) choose(users[active]);
            else if (filter) { close(); filter(); }
            else input.reportValidity();
        } else if (!list.hidden && ['ArrowDown','ArrowUp'].includes(event.key)) {
            event.preventDefault();
            if (active >= 0) list.children[active].setAttribute('aria-selected','false');
            active = event.key === 'ArrowDown' ? (active+1)%users.length : (active<=0 ? users.length : active)-1;
            const row = list.children[active];
            row.setAttribute('aria-selected','true');
            input.setAttribute('aria-activedescendant',row.id);
            row.scrollIntoView({block:'nearest'});
        }
    };
    close();
    return ()=>({user:selected,term:input.value.trim()});
}

function field(container, name, label, value, type='text', max=100, min=1, optional=false) {
    const wrap = node('label',label,'min-w-0 font-medium');
    const control = node(typeof type === 'object' ? 'select':'input','','xp-input');
    if (typeof type === 'object') {
        for (const [v,text] of Object.entries(type)) control.append(option(v,text));
    } else {
        control.type = type;
        if (type === 'number') {
            control.min = min;
            control.max = max;
        } else control.maxLength = max;
    }
    control.name = name;
    control.required = !optional;
    control.value = value ?? '';
    wrap.append(control);
    container.append(wrap);
    return control;
}

function editor(title, submit, save) {
    const dialog = node('dialog','','xp-box m-auto w-[94vw] max-w-2xl max-h-[90vh] overflow-auto text-sm text-gray-900 dark:text-gray-100 backdrop:bg-gray-900/70');
    const form = node('form','','space-y-4');
    const heading = node('h3',title,'text-lg font-bold');
    heading.id = 'store-action-title';
    dialog.setAttribute('aria-labelledby',heading.id);
    const error = node('p','','text-red-700 dark:text-red-300');
    error.role = 'alert';
    const actions = node('div','','flex gap-2 justify-end flex-wrap');
    const confirm = button(submit,null,true);
    confirm.type = 'submit';
    const cancel = button('Cancelar',()=>dialog.close());
    actions.append(cancel,confirm);
    const fields = node('div','','grid sm:grid-cols-2 gap-3');
    form.append(heading,fields,error,actions);
    dialog.append(form);
    document.body.append(dialog);
    dialog.onclose = ()=>dialog.remove();
    dialog.oncancel = e=>{ if (confirm.disabled) e.preventDefault(); };
    form.onsubmit = async event=>{
        event.preventDefault();
        cancel.disabled = confirm.disabled = true;
        confirm.textContent = 'Salvando…';
        try {
            await save(Object.fromEntries(new FormData(form)));
            dialog.close();
        } catch (e) {
            error.textContent = e.message;
        } finally {
            cancel.disabled = confirm.disabled = false;
            confirm.textContent = submit;
        }
    };
    return {dialog,fields};
}

export function setupStoreAdmin() {
    const root = document.getElementById('xp-store-admin');
    if (!root) return;
    const url = root.dataset.url;
    const find = key=>root.querySelector('[data-'+key+']');
    const feedback = find('feedback'), list = find('items'), report = find('report');
    const status = root.querySelector('[data-filter=status]');
    const itemFilter = root.querySelector('[data-filter=item]');
    const account = userSearch(find('user-search'),url,()=>history());
    for (const [value,label] of Object.entries(statuses)) status.append(option(value,label));
    let revision = 0;

    async function history(page=1) {
        const id = ++revision;
        const params = new URLSearchParams({page});
        const {user,term} = account();
        if (user) params.set('user',user.id);
        else if (term) params.set('q',term);
        for (const el of root.querySelectorAll('[data-filter]')) {
            if (el.value) params.set(el.dataset.filter,el.value);
        }
        report.textContent = 'Carregando…';
        try {
            const data = await request(url+'/redemptions?'+params);
            if (id !== revision) return;
            const grid = node('div','','grid grid-cols-2 lg:grid-cols-4 gap-2');
            for (const [key,label] of Object.entries(metrics)) grid.append(metric(label,number(data.metrics[key])));
            const top = data.metrics.popular.map(r=>r.name+' ('+r.count+')').join(' · ');
            report.replaceChildren(grid,node('p',top?'Mais resgatadas · '+top:'Nenhum resgate concluído.','xp-caption break-words'));
            for (const row of data.rows) report.append(redemption(row));
            if (page>1 || data.more) report.append(pager(page,data.more,history));
        } catch (error) { if (id === revision) report.textContent = error.message; }
    }

    async function refresh(message='') {
        feedback.textContent = message;
        list.textContent = 'Carregando…';
        try {
            const data = await request(url);
            const filter = itemFilter.value;
            itemFilter.replaceChildren(option('','Todas'));
            list.replaceChildren();
            for (const item of data.items) {
                itemFilter.append(option(item.id,item.name));
                const card = node('div','','xp-box space-y-3 md:space-y-0 md:flex md:gap-3 md:items-center !p-3');
                const info = node('div','','flex-1 min-w-0 break-words');
                info.append(node('strong',item.icon+' '+item.name+' · '+number(item.cost_xp)+' XP'),
                    node('p',benefit(item)+' · Estoque usado '+item.stock_used+' / '+(item.max_stock ?? '∞'),'xp-caption'));
                const actions = node('div','','flex flex-wrap items-center gap-2');
                info.prepend(badge(item.is_active?'Ativa':'Inativa',item.is_active?'green':'gray'),' ');
                actions.append(button('Editar',()=>edit(item)),
                    button(item.is_active?'Desativar':'Ativar',()=>change(item)),
                    button('Arquivar',()=>change(item,true)));
                card.append(info,actions);
                list.append(card);
            }
            if (!data.items.length) list.textContent = 'Cadastre a primeira recompensa da loja.';
            itemFilter.value = filter;
            await history();
        } catch (error) { list.replaceChildren(error.message,button('Tentar novamente',()=>refresh())); }
    }

    async function change(item, archive=false) {
        if (archive && !window.confirm('Arquivar '+item.name+'? Os resgates serão preservados.')) return;
        const {id,stock_used,version,...values} = item;
        try {
            await request(url+'/'+id,archive?'DELETE':'PUT',archive?{}:{...values,is_active:!values.is_active});
            await refresh('Catálogo atualizado.');
        } catch (error) { feedback.textContent = error.message; }
    }

    function edit(item={}) {
        const {dialog,fields} = editor(item.id?'Editar recompensa':'Nova recompensa','Salvar recompensa',async data=>{
            const payload = {};
            for (const k of ['days','hours','percent','validity_days']) {
                if (k in data) { payload[k] = Number(data[k]); delete data[k]; }
            }
            for (const k of ['max_per_user','max_stock','cost_xp','sort_order','cooldown_days']) {
                data[k] = data[k] === '' ? null : Number(data[k]);
            }
            data.is_active = data.is_active === 'yes';
            await request(url+(item.id?'/'+item.id:''),item.id?'PUT':'POST',{...data,payload});
            await refresh('Recompensa salva.');
        });
        field(fields,'name','Nome',item.name);
        field(fields,'icon','Ícone',item.icon ?? '🎁','text',16);
        field(fields,'description','Descrição',item.description,'text',500,1,true);
        field(fields,'cost_xp','Custo em XP',item.cost_xp,'number',100000000);
        const type = field(fields,'reward_type','Benefício',item.reward_type || 'extra_days',types);
        field(fields,'is_active','Visibilidade',item.is_active===false?'no':'yes',{yes:'Ativa',no:'Inativa'});
        const payload = node('div','','sm:col-span-2 grid sm:grid-cols-2 gap-3');
        fields.append(payload);
        type.onchange = ()=>{
            payload.replaceChildren();
            const p = item.payload || {};
            if (type.value === 'extra_days') field(payload,'days','Dias extras',p.days || 1,'number',365);
            if (type.value === 'extra_screen_temp') field(payload,'hours','Duração em horas',p.hours || 24,'number',8760);
            if (type.value === 'discount_coupon') {
                field(payload,'percent','Desconto em %',p.percent || 10,'number',100);
                field(payload,'validity_days','Validade em dias',p.validity_days || 30,'number',365);
            }
        };
        type.onchange();
        field(fields,'max_stock','Estoque total (opcional)',item.max_stock,'number',100000000,0,true);
        field(fields,'sort_order','Ordem de exibição',item.sort_order ?? 0,'number',1000000,0);
        field(fields,'max_per_user','Limite por pessoa (opcional)',item.max_per_user,'number',1000000,1,true);
        field(fields,'limit_period','Período do limite',item.limit_period || 'lifetime',periods);
        field(fields,'cooldown_days','Intervalo em dias',item.cooldown_days ?? 0,'number',3650,0);
        fields.append(node('p','Sem valor, o estoque e o limite são ilimitados. O intervalo é contado a partir do último resgate.','xp-caption self-end'));
        dialog.showModal();
    }

    find('credit').onclick = ()=>{
        const {dialog,fields} = editor('Crédito inicial único','Creditar saldo',async data=>{
            const {user} = recipient();
            if (!user) throw new Error('Selecione um usuário na lista.');
            await request(url+'/credit','POST',{...data,user_id:user.id,amount:Number(data.amount)});
            feedback.textContent = 'Crédito inicial registrado para '+user.username+' · ID '+user.id+'.';
        });
        const picker = node('div','','sm:col-span-2 min-w-0 font-medium');
        fields.append(picker);
        const recipient = userSearch(picker,url);
        field(fields,'amount','XP resgatável','','number',100000000);
        field(fields,'reason','Motivo','','text',300);
        dialog.showModal();
    };
    find('new').onclick = ()=>edit();
    find('apply').onclick = ()=>history();
    root.ontoggle = ()=>{ if (root.open) refresh(); };
}
