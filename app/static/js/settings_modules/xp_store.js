import {formatarDataHora} from '../utils.js';
import {node, badge, disclosure, metric, number} from '../xp_ui.js';
import {request, button, benefit, statuses, pager, redemption, rewardCard} from '../xp_store.js';

const types = {extra_days:'Dias extras',extra_screen_temp:'Tela temporária',discount_coupon:'Cupom de desconto'};
const periods = {lifetime:'Vitalício',month:'Mês calendário',season:'Temporada'};
const metrics = {total:'Resgates',debited:'XP debitado',reserved:'XP reservado',net:'Gasto líquido em XP',
    delivered:'Benefícios entregues',expired:'Expirados',closed:'Encerrados sem compensação',days:'Dias concedidos',screens:'Telas extras ativas',
    coupons:'Cupons emitidos',used:'Cupons utilizados',pending:'Em processamento',sync:'Sincronizações pendentes',
    review:'Em revisão',failed:'Falhas definitivas',refunded:'XP estornado'};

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
    const issue = node('span','','text-xs text-red-700 dark:text-red-300');
    const validate = ()=>{ issue.textContent = control.validationMessage; };
    control.addEventListener('invalid',validate);
    control.addEventListener('input',validate);
    wrap.append(control,issue);
    container.append(wrap);
    return control;
}

function editor(title, submit, save) {
    const dialog = node('dialog','','xp-box m-auto w-[94vw] max-w-2xl max-h-[90vh] overflow-auto text-sm text-gray-900 dark:text-gray-100 backdrop:bg-gray-900/70');
    const form = node('form','','space-y-4 [overflow-wrap:anywhere]');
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
    dialog.oncancel = e=>{ if (cancel.disabled) e.preventDefault(); };
    form.onsubmit = async event=>{
        event.preventDefault();
        if (confirm.disabled) return;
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
            fields.oninput?.();
        }
    };
    return {dialog,fields,confirm,cancel};
}

function popup(title) {
    const dialog = node('dialog','','xp-box m-auto w-[94vw] max-w-2xl max-h-[90vh] overflow-auto text-sm text-gray-900 dark:text-gray-100 backdrop:bg-gray-900/70 [overflow-wrap:anywhere] space-y-4');
    const heading = node('h3',title,'text-lg font-bold');
    heading.id = 'store-detail-heading';
    dialog.setAttribute('aria-labelledby',heading.id);
    const header = node('div','','flex justify-between gap-3 items-center');
    header.append(heading,button('Fechar',()=>dialog.close()));
    dialog.append(header);
    document.body.append(dialog);
    const origin = document.activeElement;
    dialog.onclose = ()=>{
        dialog.remove();
        if (origin?.isConnected) origin.focus({preventScroll:true});
    };
    dialog.showModal();
    return dialog;
}

const findings = {used_unknown:'Uso comprovado sem duração recuperável',delivered:'Entrega anterior comprovada',absent:'Ausência de entrega comprovada',
    independent:'Renovação independente sem entrega',inconclusive:'Apuração inconclusiva'};
const actions = {close_usage:'Encerrar uso sem prazo recuperável',record:'Registrar evidência',apply:'Aplicar tela devida',exception:'Encerrar após apuração',
    retry:'Tentar sincronização novamente',verify:'Reconciliar benefício',
    review:'Encaminhar para revisão',resolve:'Confirmar resolução',refund:'Estornar resgate'};
const transitions = {reclassificacao:'Período reavaliado',processing:'Resgate solicitado',evidencia:'Evidência registrada',debito:'XP debitado',
    assinatura:'Alteração de assinatura',desbloqueio:'Desbloqueio registrado',closed:'Encerramento excepcional',
    registro:'Benefício registrado',completed:'Benefício aplicado',manual_review:'Em revisão',
    refunded:'XP devolvido',failed:'Falha de entrega',expired:'Expiração',tentativa:'Tentativa de sincronização',
    envio:'Envio ao servidor',agendamento:'Vencimento agendado',revisao:'Sincronização em revisão',
    pendente:'Pendente',intervencao:'Intervenção administrativa',sincronizado:'Sincronização confirmada'};
const labels = {STORE_ENABLED:'Loja ativa',STORE_STACK:'Acúmulo de telas',STORE_CARRY:'Acúmulo entre temporadas',
    STORE_ACTIVE:'Contas ativas',STORE_EXPIRED:'Vencidos',STORE_TRIAL:'Testes',STORE_MISSIONS:'Missões',
    STORE_ACHIEVEMENTS:'Conquistas',STORE_ADJUSTMENTS:'Ajustes',STORE_RATE:'Conversão (%)',
    STORE_DAYS_USER:'Dias por conta',STORE_DAYS_GLOBAL:'Dias no total',STORE_ATTEMPTS:'Tentativas máximas',
    STORE_TIMEOUT_MINUTES:'Prazo (min)',STORE_BACKOFF_MINUTES:'Intervalo máximo (min)'};

function duration(seconds) {
    if (seconds == null) return 'Informação indisponível';
    const hours = Math.floor(seconds/3600), minutes = Math.floor(seconds%3600/60);
    return [hours && hours+' h',minutes && minutes+' min',seconds%60 && seconds%60+' s'].filter(Boolean).join(' ') || '0 h';
}

function detailsPanel(row) {
    const body = node('div','','space-y-3');
    body.append(redemption(row));
    const info = node('dl','','grid sm:grid-cols-2 gap-3');
    function pair(label,value,container=info) {
        const part = node('div','','min-w-0');
        part.append(node('dt',label,'xp-caption'),node('dd',value ?? '—','font-medium'));
        container.append(part);
    }
    const date = v=>v ? formatarDataHora(v) : '—';
    pair('Tipo',types[row.type]);
    pair('Tentativas',row.attempts);
    pair('Última tentativa',date(row.last_attempt));
    pair('Próxima tentativa',date(row.next_attempt));
    pair('Entrega',date(row.delivered_at));
    pair('Estorno',date(row.refunded_at));
    pair('Responsável pela resolução',row.resolved_by);
    const e = row.evidence;
    const yes = value=>value == null?'Sem registro':value?'Sim':'Não';
    if (row.pending || row.review) pair('Pendência',row.reason || row.review_reason || row.last_error || 'Aguardando sincronização');
    if (row.last_error && row.last_error !== row.reason) pair('Última ocorrência',row.last_error);
    if (e.legacy) body.append(badge('Registro legado','amber','clock'));
    if (e.historical) pair('Origem da confirmação','Evidência histórica verificada');
    if (e.uncertain) pair('Resultado externo','Sem confirmação de entrega.');
    if (e.confirmed_at) pair('Confirmação',date(e.confirmed_at));
    if (e.resolved_at) pair('Decisão administrativa',date(e.resolved_at));
    body.append(info);
    const section = node('dl','','grid sm:grid-cols-2 gap-3');
    const fact = (label,value)=>pair(label,value,section);
    if (row.type === 'extra_screen_temp') {
        const limit = n=>n === 0?'Ilimitado':n;
        fact('Duração histórica',e.hours?e.hours+' h':'Não comprovada');
        if (e.reconstructed) fact('Reconstrução administrativa',date(e.reconstructed.at)+' · Administrador '+e.reconstructed.actor);
        fact('Plano original',limit(e.original?.base));
        fact('Plano atual',limit(e.base));
        fact('Limite efetivo anterior',limit(e.original?.limit ?? e.before));
        fact('Outros bônus ativos',e.others);
        fact('Bônus deste resgate',e.quantity);
        fact('Limite solicitado originalmente',limit(e.original_target));
        fact('Limite efetivo esperado',limit(e.desired));
        fact('Último limite remoto confirmado',e.remote===0?'Sem limite individual':e.remote);
        fact('Última verificação',date(e.checked_at));
        fact('Envio ao servidor',date(e.requested_at));
        if (e.original_requested_at && e.original_requested_at!==e.requested_at) {
            fact('Envio original',date(e.original_requested_at));
        }
    } else if (row.type === 'extra_days') {
        const sources = {pix:'Pagamento Pix',manual:'Renovação manual',credit:'Crédito',referral:'Indicação',edit:'Edição de perfil'};
        fact('Vencimento anterior',date(e.before));
        fact('Vencimento calculado pela loja',date(e.after));
        fact('Vencimento atual',date(e.current_end));
        fact('Dias da recompensa',e.days ?? row.payload.days);
        fact('Desbloqueio necessário',yes(e.unblock));
        fact('Desbloqueio registrado',date(e.unblocked_at));
        fact('Reativação confirmada',date(e.reactivated));
        if (e.included_at) fact('Incorporação na renovação',date(e.included_at));
        fact('Agendamento confirmado',yes(e.scheduled));
        fact('Assinatura',e.active==null?null:e.blocked?'Bloqueada':e.expired?'Vencida':e.active?'Ativa':'Inativa');
        fact('Alteração posterior',e.source?sources[e.source]+' · '+date(e.change_at):e.changed?'Vencimento alterado':'Sem registro');
        const classifications = {included:'Comprovado integralmente',partial:'Parcialmente comprovado',
            independent:'Renovação independente',unknown:'Não comprovado · requer apuração'};
        if (e.period?.total) fact('Duração adquirida',duration(e.period.total));
        if (e.change_at || e.payments?.length || e.changed) {
            fact('Classificação do período',classifications[e.renewal]);
            fact('Motivo da classificação',e.explanation);
            fact('Acesso comprovado',duration(e.period?.access));
            fact('Período incorporado',duration(e.period?.added));
            fact('Tempo não comprovado',duration(e.period?.missing));
            if (e.paid_end) fact('Vencimento após alteração',date(e.paid_end));
            for (const old of e.prior || []) fact('Classificação anterior',classifications[old.result] || 'Sem registro');
            if (e.suspect) body.append(badge('Rever classificação histórica · decisão preservada','amber','alert'));
        }
        if (e.payment_base) fact('Base da renovação',date(e.payment_base));
        if (e.control) fact('Projeção sem o benefício',date(e.control));
        for (const p of e.payments || []) fact(p.linked?'Pagamento vinculado':'Pagamento localizado',
            date(p.date)+' · '+(p.status==='CONCLUIDA'?'Concluído':'Em processamento'));
        const events = {'utilizador.bloquear':'Bloqueio','utilizador.desbloquear':'Desbloqueio',
            'utilizador.renovar':'Renovação','utilizador.editar_perfil':'Perfil alterado'};
        for (const event of e.events || []) fact(events[event.action],date(event.date));
    } else {
        fact('Desconto',row.payload.percent==null?null:row.payload.percent+'%');
        fact('Utilizado',yes(row.used));
        fact('Cobrança vinculada ou reservada',yes(row.reserved));
        fact('Permite estorno',yes(row.refundable));
    }
    body.append(node('h4','Evidências disponíveis','font-semibold'),section);
    if (e.missing.length) body.append(node('p','Sem registro · '+e.missing.join(' · '),'xp-caption'));
    for (const entry of e.records) {
        const card = node('div','','xp-box !p-3 space-y-2');
        card.append(badge(findings[entry.finding],'indigo','users'),
            node('p',entry.evidence),node('p',date(entry.at)+' · Administrador '+entry.actor,'xp-caption'));
        if (entry.date) card.append(node('p','Data da entrega verificada · '+date(entry.date)));
        if (entry.access_until) card.append(node('p','Acesso verificado até '+date(entry.access_until)));
        body.append(card);
    }
    if (e.exception) body.append(node('p',e.closure?.kind==='usage_without_term'?
        'Uso histórico identificado sem prazo recuperável. O XP permaneceu debitado.':
        'Apuração encerrada sem comprovação integral da entrega ou devolução de XP.','xp-caption'));
    if (e.closure) body.append(node('p',e.closure.reason+' · '+e.closure.reference));
    const rules = node('dl','','grid grid-cols-2 gap-2');
    const snap = row.snapshot;
    pair('Versão',snap.version,rules);
    pair('Estoque',snap.max_stock ?? 'Ilimitado',rules);
    pair('Limite por pessoa',snap.max_per_user ? snap.max_per_user+' · '+periods[snap.limit_period] : 'Sem limite',rules);
    pair('Intervalo em dias',snap.cooldown_days,rules);
    for (const [key,value] of Object.entries(snap.conditions)) {
        pair(labels[key.slice(3)] || key,typeof value==='boolean'?(value?'Sim':'Não'):value,rules);
    }
    body.append(disclosure('xp-box !p-3',node('summary','Condições originais','xp-heading'),
        node('p',snap.description,'xp-caption my-2'),rules),node('h4','Extrato da loja','font-semibold'));
    for (const entry of row.entries) body.append(node('p','#'+entry.id+' · '+date(entry.date)+' · '+entry.amount+' XP'));
    const timeline = node('ol','','space-y-2 mt-3');
    const events = row.timeline.concat(row.entries.filter(e=>e.source==='reward_redeem')
        .map(e=>({action:'loja.debito',date:e.date})));
    for (const item of events.sort((a,b)=>Date.parse(a.date)-Date.parse(b.date))) {
        const key = item.action.slice(5);
        const line = node('li','','border-l-2 pl-3 space-y-1');
        const alert = ['manual_review','revisao','failed','pendente'].includes(key);
        line.append(badge(transitions[key] || 'Atualização do resgate',alert?'amber':'indigo',
            alert?'alert':key==='completed'?'check':'clock'),
        node('p',date(item.date)+(item.actor?' · ID '+item.actor:''),'xp-caption'));
        if (item.operation) line.append(node('p',[actions[item.operation],item.reason].filter(Boolean).join(' · ')));
        timeline.append(line);
    }
    body.append(disclosure('xp-box !p-3',node('summary','Linha do tempo','xp-heading'),timeline));
    return body;
}

function formValues(data) {
    const payload = {};
    for (const k of ['days','hours','percent','validity_days']) {
        if (k in data) { payload[k] = Number(data[k]); delete data[k]; }
    }
    for (const k of ['max_per_user','max_stock','cost_xp','sort_order','cooldown_days']) {
        data[k] = data[k] === '' ? null : Number(data[k]);
    }
    return {...data,payload,is_active:data.is_active === 'yes'};
}

export function setupStoreAdmin() {
    const root = document.getElementById('xp-store-admin');
    if (!root || root.dataset.ready) return;
    root.dataset.ready = '1';
    for (const part of [root,...root.querySelectorAll('details[data-expand]')]) {
        const sync = ()=>part.querySelector('summary').setAttribute('aria-expanded',String(part.open));
        part.addEventListener('toggle',sync);
        sync();
    }
    const typeFilter = root.querySelector('[data-filter=type]');
    for (const [value,label] of Object.entries(types)) typeFilter.append(option(value,label));
    const url = root.dataset.url;
    const find = key=>root.querySelector('[data-'+key+']');
    const feedback = find('feedback'), list = find('items'), report = find('report');
    const status = root.querySelector('[data-filter=status]');
    const itemFilter = root.querySelector('[data-filter=item]');
    const account = userSearch(find('user-search'),url,()=>history());
    for (const [value,label] of Object.entries(statuses)) status.append(option(value,label));
    let revision = 0, catalogRevision = 0;

    let countRevision = 0;
    async function attention() {
        const id = ++countRevision;
        try {
            const {count} = await request(url+'/attention');
            if (id !== countRevision) return;
            find('attention').replaceChildren(badge(count+' em atenção','amber','alert'));
            find('attention').hidden = find('show-attention').hidden = !count;
        } catch { /* O histórico continua disponível mesmo se o contador falhar. */ }
    }
    find('show-attention').onclick = ()=>{
        const section = report.closest('details');
        section.open = true;
        const filter = root.querySelector('[data-filter=attention]');
        filter.value = '1';
        history();
        filter.focus();
    };
    attention();

    async function details(id,page) {
        const dialog = popup('Resgate #'+id);
        const content = node('div','Carregando…','space-y-4');
        dialog.append(content);
        const path = url+'/redemptions/'+id;
        async function render(message='') {
            const {row} = await request(path);
            const controls = node('div','','flex flex-wrap gap-2');
            const feedback = node('div',message,'font-medium');
            feedback.role = 'status';
            content.replaceChildren(detailsPanel(row),controls,feedback);
            for (const action of row.actions) {
                controls.append(button(actions[action],()=>{
                    const closing = ['exception','close_usage'].includes(action);
                    const title = closing?'Encerrar resgate sem compensação?':actions[action];
                    const facts = row.evidence;
                    const previous = facts.records.at(-1);
                    const locked = previous?.finding==='delivered' && previous.date;
                    const {dialog:confirm,fields,confirm:submit,cancel} = editor(title,
                        closing?'Encerrar sem compensação':actions[action],async data=>{
                        const evidence = action==='record'?{finding:data.finding,reference:data.reference,
                            historical_hours:data.historical_hours?Number(data.historical_hours):null,
                            access_until:data.access_until?new Date(data.access_until).toISOString():null,
                            delivered_at:data.delivered_at?new Date(data.delivered_at).toISOString():
                                data.finding==='delivered' && locked?locked:null}:
                            closing?{reference:data.reference,acknowledge:data.acknowledge==='on'}:{};
                        await request(path+'/actions','POST',{action,revision:row.revision,
                            context:row.evidence.context,confirm:true,reason:data.reason || '',...evidence});
                        await Promise.all([attention(),refresh('Intervenção registrada.',page),render('Situação atualizada.')]);
                    });
                    const note = {refund:'Confirme que o benefício não foi usado ou entregue. O saldo e o estoque serão devolvidos se a verificação permitir.',
                        record:'Registre a fonte conferida e a conclusão. Nenhum benefício ou valor será alterado nesta etapa.',
                        apply:'Aplicar a tela sobre o plano atual pelo prazo contratado na loja. Exige ausência de entrega comprovada.',
                        exception:'Não foi possível comprovar integralmente a entrega desta recompensa.',
                        close_usage:'O uso anterior foi identificado, mas não foi possível reconstruir o prazo do benefício para a conta.',
                        resolve:'Confirme que verificou a entrega no servidor. O painel também conferirá o estado atual.',
                        verify:'Consultar a situação atual sem conceder o benefício novamente.',
                        retry:'Repetir a sincronização com o plano atual. O XP não será debitado novamente.',
                        review:'Pausar tentativas automáticas. A reserva de saldo e estoque será mantida.'};
                    fields.append(node('p',row.name+' · '+(row.username || 'Conta removida')+' · '+number(row.cost_xp)+' XP','sm:col-span-2 break-words'),
                        node('p',note[action],'sm:col-span-2'));
                    if (closing) {
                        const warning = node('div','','sm:col-span-2 xp-box !p-3 space-y-2');
                        warning.append(badge('Decisão permanente','amber','alert'),
                            node('p','Resgate #'+row.id+' · '+formatarDataHora(row.date)+' · '+statuses[row.status]),
                            node('p',row.reason || row.review_reason || 'Apuração administrativa'),
                            node('p','Evidência conferida · '+previous.evidence),
                            node('strong','O encerramento manterá o XP debitado, o estoque consumido e a cota utilizada.'),
                            node('p','A decisão ficará registrada permanentemente na auditoria.'));
                        if (row.partial) warning.append(node('p','Tempo não comprovado · '+duration(facts.period?.missing)));
                        fields.append(warning);
                    }
                    if (action==='record') {
                        const options = {'':'Selecione a conclusão',...findings};
                        const days = row.type==='extra_days';
                        const reconstruct = row.type==='extra_screen_temp' && facts.legacy && !facts.hours;
                        if (!days || !facts.payments?.some(p=>p.status==='CONCLUIDA')) delete options.independent;
                        if (!reconstruct || !row.user_id || locked) delete options.used_unknown;
                        if (!row.user_id || row.type==='discount_coupon') delete options.delivered;
                        if (!row.user_id || row.type==='discount_coupon' || facts.has_delivery) {
                            delete options.absent;
                            delete options.independent;
                        }
                        if (!facts.can_investigate) delete options.inconclusive;
                        const finding = field(fields,'finding','Resultado da apuração','',options);
                        const date = locked?null:field(fields,'delivered_at','Entrega original (hora local)','','datetime-local');
                        if (locked) fields.append(node('p','Entrega registrada em '+formatarDataHora(locked)));
                        const until = days?field(fields,'access_until','Fim comprovado (hora local)','','datetime-local'):null;
                        const hours = reconstruct?field(fields,'historical_hours','Duração original verificada (horas)','','number',8760):null;
                        if (hours) fields.append(node('p','Use somente a duração documentada na época do resgate. Sem esse dado, registre o uso sem duração.','sm:col-span-2 xp-caption'));
                        if (date) date.step = 'any';
                        if (until) until.step = 'any';
                        finding.onchange = ()=>{
                            for (const input of [date,until,hours].filter(Boolean)) {
                                input.required = finding.value==='delivered';
                                input.disabled = input.parentElement.hidden = !input.required;
                            }
                        };
                        finding.onchange();
                    }
                    if (action==='record' || closing) {
                        const source = field(fields,'reference',closing?'Referência da apuração (mínimo de 12 caracteres)':
                            'Evidência verificada (sem dados sensíveis)','','text',240);
                        source.minLength = 12;
                        source.parentElement.classList.add('sm:col-span-2');
                    }
                    if (!['retry','verify'].includes(action)) {
                        const reason = field(fields,'reason',closing?'Justificativa detalhada (mínimo de 24 caracteres)':
                            'Justificativa (sem dados sensíveis)','','text',240);
                        reason.minLength = closing?24:6;
                        reason.parentElement.classList.add('sm:col-span-2');
                        const label = node('label','','flex items-center gap-2 sm:col-span-2');
                        const box = node('input');
                        box.type = 'checkbox';
                        box.required = true;
                        label.append(box,closing?'Estou ciente de que esta ação encerrará o resgate sem devolução de XP ou nova concessão do benefício.':
                            'Conferi o resgate e confirmo esta ação.');
                        fields.append(label);
                        if (closing) {
                            box.name = 'acknowledge';
                            const ref = fields.querySelector('[name=reference]');
                            fields.oninput = ()=>{
                                submit.disabled = cancel.disabled || !box.checked || reason.value.trim().length<24 || ref.value.trim().length<12;
                            };
                            fields.oninput();
                        }
                    }
                    dialog.close();
                    confirm.addEventListener('close',()=>{
                        document.body.append(dialog);
                        dialog.showModal();
                        dialog.scrollTop = 0;
                        dialog.querySelector('button').focus();
                    },{once:true});
                    confirm.showModal();
                }));
            }
        }
        try { await render(); } catch (error) { content.textContent = error.message; }
    }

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
            for (const row of data.rows) {
                const box = redemption(row);
                box.append(button('Detalhes',()=>details(row.id,page)));
                report.append(box);
            }
            if (page>1 || data.more) report.append(pager(page,data.more,history));
        } catch (error) { if (id === revision) report.textContent = error.message; }
    }

    async function refresh(message='',page=1) {
        const current = ++catalogRevision;
        feedback.textContent = message;
        list.textContent = 'Carregando…';
        try {
            const data = await request(url);
            if (current !== catalogRevision) return;
            const filter = itemFilter.value;
            itemFilter.replaceChildren(option('','Todas'));
            list.replaceChildren();
            for (const item of data.items) {
                itemFilter.append(option(item.id,item.name));
                const card = node('div','','xp-box space-y-3 !p-3 [overflow-wrap:anywhere]');
                const info = node('div','','flex-1 min-w-0 break-words');
                info.append(node('strong',item.icon+' '+item.name+' · '+number(item.cost_xp)+' XP'),
                    node('p',benefit(item)+' · Estoque usado '+item.stock_used+' / '+(item.max_stock ?? '∞'),'xp-caption'));
                const actions = node('div','','flex flex-wrap items-center gap-2');
                info.prepend(badge(item.is_active?'Ativa':'Inativa',item.is_active?'green':'gray'),' ');
                actions.append(button('Editar',()=>edit(item)),
                    button(item.is_active?'Desativar':'Ativar',()=>change(item)),
                    button('Duplicar',()=>edit({...item,id:null,is_active:false,stock_used:0,
                        name:(item.name.slice(0,91)+' (cópia)')})),
                    button('Prévia',()=>popup('Prévia da recompensa').append(rewardCard(item))),
                    button('Histórico',()=>{
                        const section = report.closest('details');
                        section.open = true;
                        itemFilter.value = String(item.id);
                        history();
                        section.scrollIntoView({block:'start'});
                    }),button('Arquivar',()=>change(item,true)));
                card.append(info,actions);
                list.append(card);
            }
            if (!data.items.length) list.textContent = 'Cadastre a primeira recompensa da loja.';
            itemFilter.value = filter;
            await history(page);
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
            await request(url+(item.id?'/'+item.id:''),item.id?'PUT':'POST',formValues(data));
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
        const preview = node('div','','sm:col-span-2 min-w-0');
        fields.append(preview);
        function update() {
            const values = formValues(Object.fromEntries(new FormData(dialog.querySelector('form'))));
            values.name ||= 'Nome da recompensa';
            values.stock_used = item.stock_used || 0;
            values.cost_xp ||= 0;
            const stock = fields.querySelector('[name=max_stock]');
            stock.min = values.stock_used;
            preview.replaceChildren(node('p','Prévia','xp-caption mb-2'),rewardCard(values));
        }
        fields.addEventListener('input',update);
        fields.addEventListener('change',update);
        update();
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
    root.addEventListener('toggle',()=>{ if (root.open) refresh(); });
}
