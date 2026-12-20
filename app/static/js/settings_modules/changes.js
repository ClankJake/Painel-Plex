import { trackGoals, validateGoal } from './achievements.js';
import * as dom from './dom.js';
import { fieldMap } from './config.js';
import { collectLevelsFromEditor, collectResetMonths } from './gamification.js';
import { collectOnlineMediaSources } from './online_media.js';
import { review, reveal } from './navigation.js';

const byId = id => document.getElementById(id);
const status = byId('save-status');
const reviewButton = byId('review-changes');
const fields = new Map();
const prices = {};
let busy = false;
let ready = false;
const money = new Set(['RENEWAL_PRICE', 'PRORATION_MIN_CHARGE', 'MERCADOPAGO_MIN_AMOUNT', 'GATES2B_MIN_AMOUNT']);

function register(key, el, read) {
    if (el) fields.set(key, { key, el, read, saved: read() });
}

function messages(key, property, selector) {
    const inputs = [...dom.form.querySelectorAll(selector)];
    register(key, inputs[0], () => Object.fromEntries(inputs.filter(input => input.value.trim())
        .map(input => [input.dataset[property], input.value.trim()])));
}

function pending() {
    return [...fields.values()].filter(({ el, read, saved }) => {
        if (el.disabled && !el.dataset.agente) return false;
        return JSON.stringify(read()) !== JSON.stringify(saved);
    });
}

function refresh() {
    const changes = pending();
    const tabs = new Set(changes.map(({ el }) => el.closest('.tab-content')?.id));
    for (const tab of dom.mainTabs.querySelectorAll('[data-tab]')) {
        tab.toggleAttribute('data-pending', tabs.has('tab-' + tab.dataset.tab));
    }
    const count = changes.length;
    dom.saveBar.toggleAttribute('data-pending', busy || count > 0);
    reviewButton.hidden = !count;
    dom.saveButton.disabled = !count || busy;
    if (dom.saveBulkTemplatesButton) dom.saveBulkTemplatesButton.disabled = busy || !changes.some(item => bulk(item.key));
    status.textContent = busy ? 'Salvando alterações…' : !count ? 'Sem alterações pendentes' :
        count === 1 ? '1 alteração pendente' : count + ' alterações pendentes';
}

export function trackSettings(config) {
    Object.assign(prices, config.SCREEN_PRICES);
    for (const [id, field] of Object.entries(fieldMap)) {
        const el = byId(id);
        if (!el || field.readonly) continue;
        if (field.type === 'price' || money.has(id)) el.inputMode = 'decimal';
        register(id, el, () => field.type === 'checkbox' ? el.checked : el.value);
    }
    trackGoals(register);
    messages('AUTO_BOT_MESSAGES', 'mensagemBot', '[data-mensagem-bot]');
    messages('WHATSAPP_AUTO_MESSAGES', 'mensagemWhatsapp', '[data-mensagem-whatsapp]');
    register('XP_LEVEL_TABLE', byId('xp-level-editor-rows'), () =>
        [...dom.form.querySelectorAll('.xp-level-row input')].map(el => el.value));
    register('XP_SEASON_LEVEL_TABLE', byId('season-level-editor-rows'), () =>
        [...dom.form.querySelectorAll('#season-level-editor-rows input')].map(el => el.value));
    register('XP_RESET_MONTHS', byId('xp-reset-months-grid'), collectResetMonths);
    ready = true;
    refresh();
}

export function trackOnlineMedia() {
    if (collectOnlineMediaSources() !== null) {
        register('ONLINE_MEDIA_SOURCES_TO_DISABLE', byId('online-media-sources-list'), collectOnlineMediaSources);
    }
}

export function channelChanged(prefix) {
    return busy || pending().some(({ key }) => key.startsWith(prefix) && !key.endsWith('_TEMPLATE'));
}

export function watchChanges() {
    for (const event of ['input', 'change']) {
        dom.form.addEventListener(event, e => {
            e.target.setCustomValidity?.('');
            if (e.target.closest('#gam-subtab-content-achievements')) {
                for (const input of dom.form.querySelectorAll('[data-ach-field]')) input.setCustomValidity('');
            }
            if (ready) refresh();
        });
    }
    reviewButton.onclick = () => review(pending().map(item => item.el));
    window.addEventListener('beforeunload', event => {
        if (!ready || (!busy && !pending().length)) return;
        event.preventDefault();
        event.returnValue = true;
    });
}

const bulk = key => key === 'BULK_SEND_INTERVAL_SECONDS' || (key.endsWith('_BULK_MESSAGE_TEMPLATE') && !key.startsWith('PUSH_'));

function inScope(key, scope) {
    if (scope === 'bulk') return bulk(key);
    if (scope === 'telegram') return key.startsWith('AUTO_BOT_') ||
        ['APP_BASE_URL', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_ENABLED', 'TELEGRAM_CHAT_ID'].includes(key);
    if (scope === 'whatsapp') return key === 'APP_BASE_URL' || key.startsWith('WHATSAPP_');
    return true;
}

function invalid(el, message) {
    reveal(el);
    el.setCustomValidity(message);
    el.reportValidity();
    throw new Error(message);
}

function serialize(item, value, body) {
    const { key, el } = item;
    if (key.startsWith('ACHIEVEMENT_')) validateGoal(el,invalid);
    const type = fieldMap[key]?.type;
    if (key === 'XP_LEVEL_TABLE' || key === 'XP_SEASON_LEVEL_TABLE') {
        for (const input of el.querySelectorAll('[data-role="name"], [data-role="icon"]')) {
            if (!input.value.trim() || /[<>]/.test(input.value)) invalid(input, 'Informe um nome e um ícone válidos.');
        }
        const seen = new Set();
        for (const input of el.querySelectorAll('[data-role="threshold"]')) {
            const xp = Number(input.value);
            if (!input.value || !Number.isSafeInteger(xp) || xp < 0 || seen.has(xp)) {
                invalid(input, 'Cada nível precisa de uma quantidade de XP inteira, não negativa e única.');
            }
            seen.add(xp);
        }
        if (!seen.has(0)) invalid(el.querySelector('input'), 'O primeiro nível deve começar em zero.');
        body[key] = collectLevelsFromEditor(key === 'XP_SEASON_LEVEL_TABLE');
        return;
    }
    if (el.validity && !el.validity.valid) invalid(el, el.validationMessage);
    if (el.type === 'time' && !value) invalid(el, 'Informe um horário válido.');
    if (type === 'price' || money.has(key)) {
        const amount = value.trim().replace(',', '.');
        if (amount && (!/^\d+(\.\d{1,2})?$/.test(amount) || !Number.isFinite(Number(amount)))) {
            invalid(el, 'Informe um valor como 19,90.');
        }
        if (type === 'price') {
            const plan = fieldMap[key].key;
            body.SCREEN_PRICES ??= { ...prices };
            if (Number(amount) > 0) body.SCREEN_PRICES[plan] = Number(amount).toFixed(2);
            else delete body.SCREEN_PRICES[plan];
            return;
        }
        value = amount;
    }
    if (type === 'decimal' || type === 'number') {
        if (value === '' && /^(AUTO_BOT|WHATSAPP_AUTO)_(SCREENS|VALIDITY)$/.test(key)) value = fieldMap[key].default;
        if (value === '' || !Number.isFinite(Number(value))) invalid(el, 'Informe um número válido.');
        value = Number(value);
    }
    body[key] = value;
}

// Confirma apenas a versão enviada. O usuário pode continuar editando durante o POST.
export function prepare(scope) {
    if (!ready || busy) return null;
    const body = {};
    const sent = [];
    for (const item of pending()) {
        if (!inScope(item.key, scope)) continue;
        const value = item.read();
        serialize(item, value, body);
        sent.push({ item, value });
    }
    busy = true;
    refresh();
    return {
        body,
        confirm() {
            if (body.SCREEN_PRICES) {
                for (const key of Object.keys(prices)) delete prices[key];
                Object.assign(prices, body.SCREEN_PRICES);
            }
            for (const { item, value } of sent) {
                const { key, el } = item;
                item.saved = value;
                if (fieldMap[key]?.type === 'password') {
                    const length = key === 'TELEGRAM_BOT_TOKEN' ? value.trim().length : value.length;
                    el.dataset.originalLength = String(length);
                    item.saved = '*'.repeat(length);
                    if (el.value === value) {
                        el.type = 'password';
                        el.value = item.saved;
                        if (key === 'WHATSAPP_WEBHOOK_SECRET') byId('copiar-segredo-whatsapp').disabled = true;
                    }
                }
            }
        },
        finish() {
            busy = false;
            refresh();
        }
    };
}
