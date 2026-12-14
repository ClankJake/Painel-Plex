import { form, mainTabs } from './dom.js';
import { fieldMap } from './config.js';

const search = document.getElementById('settings-search');
const results = document.getElementById('settings-results');
const norm = text => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase().replace(/[_-]/g, ' ');
const text = el => el?.textContent.trim().replace(/\s+/g, ' ') || '';
const tabButtons = [...mainTabs.querySelectorAll('[data-tab]')];

// Busca, revisão e validação seguem a mesma rota até o campo, inclusive
// quando ele está em uma subaba de mensagens dentro de um canal.
function path(el) {
    const tab = el.closest('.tab-content');
    const subtab = el.closest('.sub-tab-content, .gam-subtab-content');
    const group = el.closest('[data-msg-panel]');
    const main = tabButtons.find(button => tab?.id === 'tab-' + button.dataset.tab);
    const sub = subtab && tab.querySelector('[data-subtab="' + subtab.id.replace(/^(gam-subtab-content-|subtab-)/, '') + '"]');
    const msg = group && tab.querySelector('nav[data-msg-group="' + group.dataset.msgGroup + '"] [data-msg-tab="' + group.dataset.msgPanel + '"]');
    return [main, sub, msg].filter(Boolean);
}

export function reveal(el) {
    for (const button of path(el)) {
        if (!button.classList.contains('active')) button.click();
    }
    // A busca precisa da altura final do painel para posicionar o campo.
    const panels = [];
    for (let node = el; node; node = node.parentElement) {
        if (node.tagName !== 'DETAILS') continue;
        panels.push(node);
        node.dataset.instant = '';
        node.open = true;
    }
    // Um controle condicional pode estar oculto até a opção correspondente ser ligada.
    if (!el.getClientRects().length) {
        const parent = el.closest('#whatsapp-custom-payload-wrapper, #whatsapp-auto-campos, [data-modalidade-indicacao], #efi-hmac-section');
        if (parent) el = document.getElementById(parent.id === 'efi-hmac-section' ? 'EFI_USE_MTLS' :
            parent.hasAttribute('data-modalidade-indicacao') ? 'REFERRAL_REWARD_TYPE' : 'WHATSAPP_PROVIDER');
    }
    const target = el.type === 'hidden' ? el.parentElement : el;
    target.scrollIntoView({ block: 'center', behavior: 'instant' });
    target.focus({ preventScroll: true });
    for (const panel of panels) delete panel.dataset.instant;
    const mark = target.closest('label') || target;
    mark.classList.add('settings-match');
    setTimeout(() => mark.classList.remove('settings-match'), 1800);
}

function entry(el) {
    const labelNode = el.labels?.[0];
    const label = el.getAttribute('aria-label') || text(labelNode?.querySelector('span.font-semibold')) ||
        text(labelNode) || text(el.closest('fieldset')?.querySelector('legend')) || el.id.replaceAll('_', ' ');
    const headingId = el.closest('section[aria-labelledby]')?.getAttribute('aria-labelledby');
    const headings = path(el).map(text);
    if (headingId) headings.push(text(document.getElementById(headingId)));
    const section = headings.filter(Boolean).join(' › ');
    return { label, section, key: norm([label, section, el.id].join(' ')), el };
}

function show(matches) {
    results.replaceChildren();
    for (const { label, section, el } of matches) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'block w-full text-left px-3 py-2 rounded-lg hover:bg-yellow-50 dark:hover:bg-gray-700 focus:ring-2 focus:ring-yellow-500';
        const title = document.createElement('span');
        title.className = 'block text-sm font-semibold text-gray-900 dark:text-gray-100';
        title.textContent = label;
        const detail = document.createElement('span');
        detail.className = 'block text-xs text-gray-600 dark:text-gray-300';
        detail.textContent = section;
        button.append(title, detail);
        button.onclick = () => {
            results.hidden = true;
            search.value = '';
            if (el.matches('[data-tab]')) el.click();
            else reveal(el);
        };
        results.append(button);
    }
    if (!matches.length) {
        const empty = document.createElement('p');
        empty.className = 'p-3 text-sm';
        empty.textContent = 'Nenhuma configuração encontrada.';
        results.append(empty);
    }
    results.hidden = false;
}

export function initSearch() {
    const sections = tabButtons.map(el => ({ el, label: text(el), section: 'Seção', key: norm(text(el)) }));
    const fields = Object.keys(fieldMap).map(id => document.getElementById(id)).filter(Boolean).map(entry);
    // Campos auxiliares, como o telefone de teste do boletim, não são salvos pelo fieldMap.
    const extras = form.querySelectorAll('[data-mensagem-bot], [data-mensagem-whatsapp], [data-search-field]');
    const index = [...sections, ...fields, ...Array.from(extras, entry)];
    function filter() {
        const terms = norm(search.value.trim()).split(/\s+/);
        if (!terms[0]) results.hidden = true;
        else show(index.filter(item => terms.every(term => item.key.includes(term))));
    }
    search.addEventListener('input', filter);
    search.addEventListener('focus', filter);
    const finder = document.getElementById('settings-finder');
    finder.addEventListener('keydown', event => {
        if (event.key === 'Escape') {
            search.focus();
            results.hidden = true;
        } else if (event.key === 'Enter' && event.target === search) {
            event.preventDefault();
            if (!results.hidden) results.querySelector('button')?.click();
        } else if (['ArrowUp', 'ArrowDown'].includes(event.key) && !results.hidden) {
            event.preventDefault();
            const next = event.key === 'ArrowDown' ? event.target.nextElementSibling : event.target.previousElementSibling;
            if (event.target === search) results.querySelector('button')?.focus();
            else (next || search).focus();
        }
    });
    document.addEventListener('pointerdown', e => {
        if (!finder.contains(e.target)) results.hidden = true;
    });
    form.addEventListener('focusin', e => {
        if (!finder.contains(e.target)) results.hidden = true;
    });
}

export function review(elements) {
    search.value = '';
    search.focus({ preventScroll: true });
    search.scrollIntoView({ block: 'center' });
    show(elements.map(entry));
}
