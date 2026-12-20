import {achievementIcon, renderAchievementIcons, node} from '../xp_ui.js';

// O formulário geral continua responsável por detectar e salvar apenas as alterações.
export function initAchievements(config, fields) {
    for (const input of document.querySelectorAll('[data-ach-field]')) {
        fields[input.id] = {type:input.type, default:input.type==='checkbox' ? false : ''};
    }
    for (const input of document.querySelectorAll('[data-ach-enabled]')) {
        input.checked = !(config.ACHIEVEMENT_DISABLED || []).includes(input.dataset.achEnabled);
    }
    for (const input of document.querySelectorAll('[data-ach-repeat]')) {
        input.checked = (config.ACHIEVEMENT_RECURRING || []).includes(input.dataset.achRepeat);
    }
    for (const input of document.querySelectorAll('[data-ach-period]')) {
        input.value = config.ACHIEVEMENT_PERIODS?.[input.dataset.achPeriod] || 'periodic';
    }
    renderAchievementIcons(document);
    const panel = document.getElementById('achievement-tools');
    if (panel && !panel.dataset.ready) tools(panel);
}

export function trackGoals(register) {
    const group = document.getElementById('achievement-goals');
    if (!group) return;
    const list = selector => [...group.querySelectorAll(selector)];
    register('ACHIEVEMENT_DISABLED', group, () => list('[data-ach-enabled]:not(:checked)').map(el=>el.dataset.achEnabled));
    register('ACHIEVEMENT_RECURRING', group, () => list('[data-ach-repeat]:checked').map(el=>el.dataset.achRepeat));
    register('ACHIEVEMENT_PERIODS', group, () => Object.fromEntries(list('[data-ach-period]').map(el=>[el.dataset.achPeriod,el.value])));
}

export function validateGoal(el, invalid) {
    const root = el.closest('#gam-subtab-content-achievements');
    if (!root) return;
    if (el.dataset.achOrder) {
        const group = [...root.querySelectorAll('[data-ach-order="'+el.dataset.achOrder+'"]')];
        if (group.some((input,i)=>i && +input.value <= +group[i-1].value)) invalid(el, root.dataset.order);
    }
    if (el.id.startsWith('ACHIEVEMENT_OWL_') && document.getElementById('ACHIEVEMENT_OWL_START').value ===
            document.getElementById('ACHIEVEMENT_OWL_END').value) invalid(el,root.dataset.hours);
}

function tools(panel) {
    panel.dataset.ready = 'true';
    const find = selector => panel.querySelector(selector);
    const account = find('[data-account]');
    const msg = find('[data-message]');
    const more = find('[data-more]');
    const records = find('[data-records]');
    const labels = panel.dataset;
    let poll, timer, request = 0, page = 0, historyRequest = 0;
    const api = async (url, body) => {
        const response = await fetch(url, body ? {method:'POST',headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
        const data = await response.json();
        if (!response.ok) throw new Error(data.message || labels.error);
        return data;
    };
    function clear() {
        historyRequest++;
        page = 0;
        records.replaceChildren();
        more.hidden = true;
    }
    async function refresh() {
        clearTimeout(poll);
        const seq = ++request;
        try {
            const data = await api(labels.url+'?search='+encodeURIComponent(find('[data-search-user]').value));
            if (request !== seq) return;
            const previous = account.value;
            account.replaceChildren(account.options[0],...data.users.map(row=>new window.Option(row.name,row.id)));
            if (data.users.some(row=>row.id===previous)) account.value = previous;
            const jobs = find('[data-jobs]');
            const expanded = jobs.querySelector('details')?.open;
            const focused = jobs.querySelector('summary:focus');
            jobs.innerHTML = data.html;
            const report = jobs.querySelector('details');
            if (report && expanded) report.open = true;
            if (focused) report?.querySelector('summary')?.focus({preventScroll:true});
            if (data.running && panel.open) poll = setTimeout(refresh, 2500);
        } catch { find('[data-jobs]').textContent = labels.error; }
    }
    panel.ontoggle = () => panel.open ? refresh() : clearTimeout(poll);
    find('[data-refresh]').onclick = refresh;
    find('[data-preview]').onclick = async () => {
        const days = document.getElementById('ACHIEVEMENT_RETENTION_DAYS');
        if (!days.reportValidity()) return;
        const volume = find('[data-volume]');
        volume.textContent = labels.loading;
        try {
            const data = await api(labels.storage+'?days='+encodeURIComponent(days.value));
            volume.innerHTML = data.html;
        } catch { volume.textContent = labels.error; }
    };
    find('[data-search-user]').oninput = () => {
        clear();
        clearTimeout(timer);
        request++;
        account.value = '';
        timer = setTimeout(refresh,300);
    };
    account.onchange = clear;
    async function history() {
        const seq = ++historyRequest;
        more.disabled = true;
        try {
            const data = await api(labels.history+'?uid='+encodeURIComponent(account.value)+'&page='+page);
            if (seq !== historyRequest) return;
            if (!data.rows.length && !page) records.textContent = labels.empty;
            for (const row of data.rows) {
                const line = node('div','','xp-inner-card bg-gray-50 dark:bg-gray-900/50');
                const heading = node('div','','flex gap-2 font-semibold');
                heading.append(achievementIcon(row.medal.replace(/_(bronze|silver|gold)$/, '')),
                    node('span',[row.name,row.title,row.date,row.manual && labels.manualLabel,
                        row.revoked && labels.revoked,row.reason].filter(Boolean).join(' · ')));
                line.append(heading);
                for (const value of row.details || []) {
                    const detail = document.createElement('p');
                    detail.className = 'xp-caption mt-1';
                    detail.textContent = value;
                    line.append(detail);
                }
                if (row.blocked) line.append(' · '+labels.blocked);
                if (account.value && row.uid === account.value) {
                    const button = document.createElement('button');
                    button.type = 'button';
                    button.className = 'btn xp-button mt-2 block';
                    button.dataset.operation = row.revoked ? 'restore_one' : 'revoke_one';
                    button.dataset.uid = row.uid;
                    button.dataset.occurrence = row.occurrence;
                    button.dataset.scope = row.scope;
                    button.dataset.code = row.medal;
                    button.textContent = row.revoked ? labels.restoreOne : labels.revokeOne;
                    line.append(button);
                }
                records.append(line);
            }
            page++;
            more.hidden = !data.more;
        } catch { msg.textContent = labels.error; }
        finally { more.disabled = false; }
    }
    find('[data-load-history]').onclick = () => { clear(); history(); };
    more.onclick = history;
    panel.addEventListener('click',async event => {
        const button = event.target.closest('[data-operation]');
        if (!button) return;
        const action = button.dataset.operation;
        const manual = !['simulate','recalculate'].includes(action);
        const all = !manual && find('[data-all]').checked;
        const reason = find('[data-reason]').value.trim();
        const pay = action==='recalculate' && find('[data-pay-xp]').checked;
        const uid = account.value;
        if ((!all && !uid) || (manual && !reason)) {
            msg.textContent = labels.missing;
            return;
        }
        if (all && !window.confirm(labels.confirm)) return;
        if (pay && !window.confirm(labels.pay)) return;
        const every = action.endsWith('_all');
        const single = action.endsWith('_one');
        if (single && button.dataset.uid !== uid) return;
        if (manual && !window.confirm(every ? labels.confirmAll : labels.manual)) return;
        button.disabled = true;
        msg.textContent = labels.loading;
        try {
            const data = await api(labels.url, {action,all,confirm:all || every,uid,pay,confirmXP:pay,
                ...(single ? {occurrence:Number(button.dataset.occurrence),scope:button.dataset.scope} : {}),
                ...(manual ? {reason,medal:button.dataset.code || find('[data-medal]').value} : {})});
            msg.textContent = data.message;
            find('[data-pay-xp]').checked = false;
            clear();
            await refresh();
            if (manual) { find('[data-reason]').value = ''; await history(); }
        } catch (error) { msg.textContent = error.message || labels.error; }
        finally { button.disabled = false; }
    });
}
