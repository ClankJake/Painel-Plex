// app/static/js/settings_modules/gamification.js
//
// Lógica exclusiva da aba "Gamificação": alternância entre as sub-abas
// (Conquistas / Sistema de XP e Níveis), o editor dinâmico de níveis de XP
// e a grade de seleção dos meses de reset periódico.

import { i18n } from './config.js';
import {setupMonitor} from './xp_monitor.js';
import { setButtonLoading, restoreButton, fetchAPI, showToast, formatarDataHora } from '../utils.js';

const MONTH_NAMES_PT = [
    'Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun',
    'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez'
];

// Nível padrão de segurança, usado apenas se o editor ficar vazio
// (nunca deixamos o admin salvar uma lista de níveis totalmente vazia).
const FALLBACK_LEVEL = { threshold: 0, name: 'Espectador Casual', icon: '🍿' };

let levelRowCounter = 0;

export function atualizarCamposDeRecompensa() {
    const tipo = document.getElementById('REFERRAL_REWARD_TYPE');
    if (!tipo) return;
    for (const grupo of document.querySelectorAll('[data-modalidade-indicacao]')) {
        grupo.hidden = grupo.dataset.modalidadeIndicacao !== tipo.value;
        grupo.querySelector('input').disabled = grupo.hidden;
    }
}

export function initGamificationSubtabs() {
    document.getElementById('REFERRAL_REWARD_TYPE')?.addEventListener('change', atualizarCamposDeRecompensa);
    const nav = document.getElementById('gam-subtabs-nav');
    if (!nav) return;

    nav.addEventListener('click', (e) => {
        const btn = e.target.closest('.gam-subtab-button');
        if (!btn) return;

        nav.querySelectorAll('.gam-subtab-button').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');

        document.querySelectorAll('.gam-subtab-content').forEach(c => c.classList.add('hidden'));
        document.getElementById(`gam-subtab-content-${btn.dataset.subtab}`)?.classList.remove('hidden');

        // 📱 Em ecrãs pequenos a barra faz scroll horizontal, por isso a aba tocada
        // pode estar apenas meio visível na borda. Trazemo-la para o centro, para
        // que fique claro qual está selecionada.
        if (typeof btn.scrollIntoView === 'function') {
            btn.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
        }
    });
}

// --- Editor de Níveis ---

function createLevelRow(level, index, isOnly) {
    const row = document.createElement('div');
    row.className = 'flex items-center gap-2 xp-level-row';
    row.dataset.rowId = String(levelRowCounter++);

    const isFirst = index === 0;

    row.innerHTML = `
        <span class="text-xs font-mono text-gray-400 w-6 text-center flex-shrink-0" data-role="level-number">${index + 1}</span>
        <input type="text" data-role="icon" maxlength="16" aria-label="Ícone"
            class="w-14 text-center p-2 text-lg rounded-lg border border-gray-300 bg-white dark:bg-gray-900/50 dark:border-gray-600 flex-shrink-0">
        <input type="text" data-role="name" aria-label="Nome" maxlength="80" placeholder="${i18n.levelName || 'Nome do nível'}"
            class="min-w-0 flex-1 p-2 text-sm rounded-lg border border-gray-300 bg-white text-gray-900 dark:bg-gray-900/50 dark:border-gray-600 dark:text-white">
        <div class="flex items-center gap-1 flex-shrink-0">
            <input type="number" data-role="threshold" aria-label="XP" value="${level.threshold || 0}" min="0" ${isFirst ? 'disabled' : ''}
                title="${isFirst ? (i18n.firstLevelAlwaysZero || 'O primeiro nível começa sempre em 0 XP') : ''}"
                class="w-24 p-2 text-sm rounded-lg border border-gray-300 bg-white text-gray-900 dark:bg-gray-900/50 dark:border-gray-600 dark:text-white ${isFirst ? 'opacity-50 cursor-not-allowed' : ''}">
            <span class="text-xs text-gray-400">XP</span>
        </div>
        <button type="button" data-role="delete" ${isOnly ? 'disabled' : ''} title="${i18n.removeLevel || 'Remover nível'}"
            class="p-2 rounded-full text-gray-400 hover:text-red-500 hover:bg-red-50 dark:hover:bg-red-900/20 transition-colors flex-shrink-0 ${isOnly ? 'opacity-30 cursor-not-allowed' : ''}">
            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
        </button>
    `;

    row.querySelector('[data-role="icon"]').value = level.icon || '🎬';
    row.querySelector('[data-role="name"]').value = level.name || '';
    row.querySelector('[data-role="delete"]')?.addEventListener('click', () => {
        const container = row.parentElement;
        if (container && container.children.length > 1) {
            row.remove();
            renumberLevelRows(container);
            container.dispatchEvent(new Event('change', { bubbles: true }));
        }
    });

    return row;
}

function renumberLevelRows(container) {
    if (!container) return;
    const rows = Array.from(container.children);
    rows.forEach((row, index) => {
        row.querySelector('[data-role="level-number"]').textContent = String(index + 1);
        const thresholdInput = row.querySelector('[data-role="threshold"]');
        const isFirst = index === 0;
        thresholdInput.disabled = isFirst;
        thresholdInput.classList.toggle('opacity-50', isFirst);
        thresholdInput.classList.toggle('cursor-not-allowed', isFirst);
        if (isFirst) thresholdInput.value = '0';
        const deleteBtn = row.querySelector('[data-role="delete"]');
        const isOnly = rows.length === 1;
        deleteBtn.disabled = isOnly;
        deleteBtn.classList.toggle('opacity-30', isOnly);
        deleteBtn.classList.toggle('cursor-not-allowed', isOnly);
    });
}

export function renderLevelEditor(levels, seasonal = false) {
    const container = document.getElementById(seasonal === true ? 'season-level-editor-rows' : 'xp-level-editor-rows');
    if (!container) return;
    container.innerHTML = '';

    const safeLevels = (Array.isArray(levels) && levels.length > 0) ? levels : [FALLBACK_LEVEL];
    // Garante que aparece já ordenado por XP, do mais baixo para o mais alto.
    const sorted = [...safeLevels].sort((a, b) => (a.threshold || 0) - (b.threshold || 0));

    sorted.forEach((level, index) => {
        const row = createLevelRow(level, index, sorted.length === 1);
        if (seasonal) row.classList.replace('xp-level-row', 'season-level-row');
        container.appendChild(row);
    });
}

export function addLevelRow(seasonal = false) {
    const container = document.getElementById(seasonal === true ? 'season-level-editor-rows' : 'xp-level-editor-rows');
    if (!container) return;
    const rowCount = container.children.length;
    // Sugere um XP maior que o último nível, para facilitar o preenchimento.
    const lastThresholdInput = container.querySelector(':scope > div:last-child [data-role="threshold"]');
    const suggestedThreshold = lastThresholdInput ? (Number(lastThresholdInput.value) || 0) + 1000 : 1000;

    container.appendChild(createLevelRow(
        { threshold: suggestedThreshold, name: (i18n.level || 'Nível') + ' ' + (rowCount+1), icon: '⭐' },
        rowCount,
        false
    ));
    if (seasonal === true) container.lastElementChild.classList.replace('xp-level-row', 'season-level-row');
    renumberLevelRows(container);
    container.dispatchEvent(new Event('change', { bubbles: true }));
}

export function collectLevelsFromEditor(seasonal = false) {
    const container = document.getElementById(seasonal === true ? 'season-level-editor-rows' : 'xp-level-editor-rows');
    // A simulação e o salvamento enviam a mesma tabela. O backend precisa
    // receber também os erros, como um requisito repetido ou um nome vazio.
    return Array.from(container.children, row => ({
        threshold: row.querySelector('[data-role="threshold"]').valueAsNumber,
        name: row.querySelector('[data-role="name"]').value.trim(),
        icon: row.querySelector('[data-role="icon"]').value.trim()
    })).sort((a, b) => a.threshold - b.threshold);
}

// --- Grade de meses de reset ---

export function renderResetMonthsGrid(selectedMonths) {
    const grid = document.getElementById('xp-reset-months-grid');
    if (!grid) return;
    grid.innerHTML = '';

    const selected = new Set((selectedMonths || []).map(m => parseInt(m, 10)));

    MONTH_NAMES_PT.forEach((label, i) => {
        const monthNumber = i + 1;
        const wrapper = document.createElement('label');
        wrapper.className = 'flex items-center justify-center gap-1.5 p-2 text-xs font-semibold rounded-lg border cursor-pointer transition-colors select-none ' +
            (selected.has(monthNumber)
                ? 'bg-red-500 border-red-500 text-white'
                : 'bg-white dark:bg-gray-900/50 border-gray-300 dark:border-gray-600 text-gray-600 dark:text-gray-300 hover:border-red-400');
        wrapper.dataset.month = String(monthNumber);
        wrapper.innerHTML = `<input type="checkbox" class="hidden" data-role="reset-month" value="${monthNumber}" ${selected.has(monthNumber) ? 'checked' : ''}>${label}`;

        wrapper.addEventListener('click', (e) => {
            e.preventDefault();
            const checkbox = wrapper.querySelector('input');
            checkbox.checked = !checkbox.checked;
            checkbox.dispatchEvent(new Event('change', { bubbles: true }));
            wrapper.classList.toggle('bg-red-500', checkbox.checked);
            wrapper.classList.toggle('border-red-500', checkbox.checked);
            wrapper.classList.toggle('text-white', checkbox.checked);
            wrapper.classList.toggle('bg-white', !checkbox.checked);
            wrapper.classList.toggle('dark:bg-gray-900/50', !checkbox.checked);
            wrapper.classList.toggle('text-gray-600', !checkbox.checked);
            wrapper.classList.toggle('dark:text-gray-300', !checkbox.checked);
        });

        grid.appendChild(wrapper);
    });
}

export function collectResetMonths() {
    const grid = document.getElementById('xp-reset-months-grid');
    if (!grid) return [];
    return Array.from(grid.querySelectorAll('input[data-role="reset-month"]:checked')).map(cb => parseInt(cb.value, 10));
}

// --- Estado da temporada e reset manual ---

export async function loadSeasonStatus(urls, fetchAPI) {
    const el = document.getElementById('xp-season-status');
    if (!el || !urls.xpSeason) return;
    try {
        const result = await fetchAPI(urls.xpSeason);
        const season = result.season;
        if (!season) {
            el.textContent = i18n.seasonDisabled || 'Reset periódico desativado — o XP acumula indefinidamente.';
            return;
        }
        if (season.days_remaining == null) {
            el.textContent = season.name+' · '+season.next_reset_display;
            return;
        }
        const template = i18n.seasonNextReset || 'Próximo reset: {date} (em {days} dias).';
        el.textContent = template.replace('{date}', season.next_reset_display).replace('{days}', season.days_remaining);
    } catch {
        el.textContent = '';
    }
}

export async function handleManualSeasonReset(urls, fetchAPI, showToast) {
    // ⚠️ Ação destrutiva: dupla confirmação, tal como no restauro de backups.
    let active;
    try {
        ({active} = await fetchAPI(document.getElementById('xp-admin').dataset.url));
    } catch (error) { showToast(error.message, 'error'); return; }
    const msg = i18n.confirmSeasonReset ||
        'ATENÇÃO: isto vai zerar o XP da temporada atual de TODOS os usuários e reiniciar o ranking.\n\nO XP acumulado de sempre (vitalício) será preservado.\n\nDeseja continuar?';
    if (!confirm(msg)) return;

    const word = (i18n.resetConfirmationWord || 'ZERAR').toUpperCase();
    const typed = prompt((i18n.confirmSeasonResetType || 'Para confirmar, digite "{word}":').replace('{word}', word));
    if ((typed || '').trim().toUpperCase() !== word) {
        showToast(i18n.actionCancelled || 'Ação cancelada.', 'info');
        return;
    }

    const btn = document.getElementById('xp-season-reset-btn');
    setButtonLoading(btn, i18n.resetting || 'Zerando...');

    try {
        const result = await fetchAPI(urls.xpSeasonReset, 'POST', { action:'close', confirm:true, expected:active });
        showToast(result.message || (i18n.seasonResetDone || 'XP reposto com sucesso.'), 'success');
        await loadSeasonStatus(urls, fetchAPI);
    } catch (error) {
        showToast(`${i18n.errorGeneric || 'Erro'}: ${error.message}`, 'error');
    } finally {
        restoreButton(btn);
    }
}

function setupLibraries() {
    const root = document.getElementById('xp-libraries');
    const warning = root.querySelector('[role="status"]');
    const groups = [...root.querySelectorAll('[data-field]')];
    const field = group => document.getElementById(group.dataset.field);
    const tokens = input => input.value.split(',').map(x => x.trim()).filter(Boolean);
    const fold = s => s.normalize('NFC').toLowerCase();
    const matches = (row, token) => [fold(row.id), fold(row.name)].includes(fold(token));
    let libraries = [];
    function update() {
        const missing = new Set();
        for (const group of groups) {
            const current = tokens(field(group));
            for (const value of current) {
                if (!libraries.some(row => matches(row, value))) missing.add(value);
            }
            group.querySelectorAll('input').forEach((box, i) => {
                box.checked = current.some(v => matches(libraries[i], v));
            });
        }
        warning.textContent = !libraries.length ? root.dataset.unavailable :
            missing.size ? root.dataset.unknown+' · '+[...missing].join(', ') : '';
    }
    for (const group of groups) field(group).addEventListener('input', update);
    document.querySelector('[data-subtab="xp"]').addEventListener('click', async () => {
        try {
            libraries = (await fetchAPI(root.dataset.url)).rows || [];
        } catch { libraries = []; }
        for (const group of groups) {
            const input = field(group);
            group.replaceChildren();
            for (const row of libraries) {
                const label = document.createElement('label');
                label.className = 'block break-words text-sm py-1';
                const box = document.createElement('input');
                box.type = 'checkbox';
                box.onchange = () => {
                    const values = tokens(input).filter(v => !matches(row, v));
                    if (box.checked) values.push(row.id);
                    input.value = values.join(', ');
                    input.dispatchEvent(new Event('input', {bubbles:true}));
                };
                label.append(box, ' '+row.name+' ('+row.id+')');
                group.append(label);
            }
        }
        update();
    });
}

export function setupXP(config, fields) {
    const panel = document.getElementById('xp-admin');
    if (!panel) return;
    for (const el of document.querySelectorAll('[data-xp-field]')) {
        fields[el.id] = {type: el.type, default: el.type === 'checkbox' ? false : ''};
    }
    setupLibraries();
    setupMonitor();
    document.getElementById('saveButton').addEventListener('click', event => {
        for (const el of document.querySelectorAll('[data-xp-field][max]')) {
            if (!el.checkValidity() || el.value === '') {
                event.preventDefault();
                event.stopImmediatePropagation();
                el.closest('details')?.setAttribute('open', '');
                el.required = true;
                el.reportValidity();
                return;
            }
        }
    }, true);
    renderLevelEditor(config.XP_SEASON_LEVEL_TABLE, true);
    document.getElementById('season-level-add').onclick = () => addLevelRow(true);
    const changed = el => el.dispatchEvent(new Event('change', {bubbles:true}));
    for (const button of document.querySelectorAll('[data-cycle]')) {
        button.onclick = () => {
            document.getElementById('XP_SEASON_MODE').value = 'months';
            renderResetMonthsGrid(Array.from({length:12/Number(button.dataset.cycle)}, (_, i) => 1+i*Number(button.dataset.cycle)));
            changed(button);
        };
    }
    for (const editor of document.querySelectorAll('[data-editor]')) {
        const seasonal = editor.dataset.editor === 'season';
        for (const button of editor.querySelectorAll('[data-model]')) {
            button.onclick = () => {
                if (!confirm(panel.dataset.confirm)) return;
                renderLevelEditor(config.xp_presets[button.dataset.model], seasonal);
                changed(button);
            };
        }
        editor.querySelector('[data-simulate]').onclick = async () => {
            try {
                const result = await fetchAPI(panel.dataset.impact, 'POST', {
                    xp: editor.querySelector('input').value, seasonal, levels: collectLevelsFromEditor(seasonal)
                });
                const l = result.level;
                editor.querySelector('output').textContent = [l.level_icon, l.level_name, l.progress_percent+'%',
                    '·', panel.dataset.impactLabel, result.changed].join(' ');
            } catch (error) { showToast(error.message, 'error'); }
        };
    }
    const user = panel.querySelector('select');
    let page = 1;
    function renderClosing(items) {
        const root = document.getElementById('xp-closing');
        const labels = root.dataset;
        root.replaceChildren();
        for (const item of items) {
            const box = document.createElement('section');
            box.className = 'rounded-lg border p-3 space-y-2';
            const title = document.createElement('p');
            title.textContent = [labels.title, item.name, formatarDataHora(item.end),
                labels.due+' '+formatarDataHora(item.due), labels.list+' ('+item.pending+')',
                panel.dataset.errors+' '+item.failed].join(' · ');
            const list = document.createElement('ul');
            const more = document.createElement('button');
            const force = document.createElement('button');
            more.type = force.type = 'button';
            more.className = 'btn';
            more.textContent = labels.list;
            more.hidden = !item.pending;
            let current = 1;
            more.onclick = async () => {
                more.disabled = true;
                try {
                    const url = labels.url.replace(/0$/, String(item.id));
                    const data = await fetchAPI(url+'?page='+current);
                    for (const row of data.rows) {
                        const li = document.createElement('li');
                        li.textContent = [row.name, labels.attempts+' '+row.attempts,
                            row.failure === 'active' ? labels.active : row.failure && panel.dataset.failed,
                            labels.retry+' '+formatarDataHora(row.retry)].filter(Boolean).join(' · ');
                        list.append(li);
                    }
                    current++;
                    more.hidden = !data.more;
                    more.textContent = labels.more;
                } catch (error) { showToast(error.message, 'error'); }
                finally { more.disabled = false; }
            };
            force.className = 'btn bg-red-700 text-white ml-2';
            force.textContent = labels.force;
            force.onclick = async () => {
                if (!confirm(labels.warning+'\n'+title.textContent)) return;
                force.disabled = true;
                try {
                    const result = await fetchAPI(panel.dataset.url, 'POST', {
                        action:'finalize', season:item.id, pending:item.pending, force:true, confirm:true
                    });
                    showToast(result.message, 'success');
                    await refresh();
                } catch (error) { showToast(error.message, 'error'); }
                finally { force.disabled = false; }
            };
            box.append(title, more, force, list);
            root.append(box);
        }
    }
    async function refresh() {
        try {
            const data = await fetchAPI(panel.dataset.url+'?page='+page);
            renderClosing(data.closing || []);
            const selected = user.value;
            const previous = user.selectedOptions[0];
            user.replaceChildren(user.firstElementChild);
            for (const row of data.users || []) {
                const label = [row.username, row.xp+' XP', row.synced && formatarDataHora(row.synced), row.failure].filter(Boolean);
                const option = document.createElement('option');
                option.textContent = label.join(' · ');
                option.value = row.id;
                user.append(option);
            }
            user.value = selected;
            if (user.selectedIndex < 0 && previous && selected) {
                user.append(previous);
                user.value = selected;
            }
            panel.querySelector('[data-users="-1"]').disabled = page === 1;
            panel.querySelector('[data-users="1"]').disabled = !data.more;
            const task = data.task;
            if (task) {
                const r = task.result;
                panel.querySelector('output').textContent = [panel.dataset[task.status], task.done+'/'+task.total,
                    r.failed != null ? panel.dataset.errors+' '+r.failed+' · '+panel.dataset.changes+' '+r.changed : '',
                    r.before != null ? r.before+' → '+r.after+' XP · '+r.previous_season+' → '+r.season+' XP' : ''].join(' ');
            }
            changed(user);
        } catch (error) { showToast(error.message, 'error'); }
    }
    panel.querySelector('[data-refresh]').onclick = refresh;
    for (const button of panel.querySelectorAll('[data-users]')) {
        button.onclick = () => { page += Number(button.dataset.users); refresh(); };
    }
    let token, lastPayload;
    for (const button of panel.querySelectorAll('[data-job]')) {
        button.onclick = async () => {
            const action = button.dataset.job;
            const reason = document.getElementById('xp-reason');
            const amount = document.getElementById('xp-delta');
            if (action === 'adjust' && (!user.value || !reason.value.trim() || !Number.isInteger(Number(amount.value)) || !Number(amount.value))) {
                showToast(reason.placeholder, 'error');
                return;
            }
            if (!confirm(panel.dataset.confirm+' '+button.textContent+' · '+user.selectedOptions[0].textContent)) return;
            button.disabled = true;
            try {
                const payload = JSON.stringify([action,user.value,amount.value,reason.value]);
                if (lastPayload !== payload) token = null;
                lastPayload = payload;
                token ||= Array.from(window.crypto.getRandomValues(new Uint8Array(16)), n=>n.toString(16).padStart(2,'0')).join('');
                const result = await fetchAPI(panel.dataset.url, 'POST', {action, user:user.value, confirm:true,
                    amount:Number(amount.value), reason:reason.value, token});
                token = null;
                if (action === 'adjust') amount.value = reason.value = '';
                document.getElementById("xp-monitor").dispatchEvent(new Event("xp:update"));
                showToast(result.message, 'success');
                await refresh();
            } catch (error) { showToast(error.message, 'error'); }
            finally { button.disabled = false; }
        };
    }
    document.querySelector('[data-subtab="xp"]').addEventListener('click', refresh);
}
