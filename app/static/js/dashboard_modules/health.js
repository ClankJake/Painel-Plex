import { dom, state } from './config.js';
import { escapeHtml } from './formatters.js';
import { fetchAPI } from '../utils.js';

const groups = {
    issue: {
        card: 'border-rose-200 bg-rose-50/60 dark:border-rose-500/50 dark:bg-rose-900/10',
        text: 'text-rose-700 dark:text-rose-300',
        icon: 'M12 8v5m0 3h.01'
    },
    ok: {
        card: 'border-gray-200 bg-white dark:border-gray-700 dark:bg-gray-800/60',
        text: 'text-emerald-700 dark:text-emerald-400',
        icon: 'm8 12 3 3 5-6'
    },
    disabled: {
        card: 'border-gray-200 bg-gray-100/60 dark:border-gray-700 dark:bg-gray-900/30',
        text: 'text-gray-600 dark:text-gray-400',
        icon: 'M8 12h8'
    }
};

function renderSystemHealth(health) {
    const { i18n } = state;
    const labels = {
        media_server: i18n.mediaServer, tautulli: i18n.tautulli, efi: i18n.paymentEfi,
        mercado_pago: i18n.paymentMp, gates2b: i18n.paymentGates2b, scheduler: i18n.scheduler
    };
    const statuses = {
        ONLINE: i18n.online, RUNNING: i18n.running, DISABLED: i18n.disabled,
        STOPPED: i18n.stopped, OFFLINE: i18n.offline
    };
    const entries = Object.entries(health).map(([key, value]) => {
        const status = value?.status;
        const group = status === 'DISABLED' ? 'disabled' : ['ONLINE', 'RUNNING'].includes(status) ? 'ok' : 'issue';
        // Os gateways conferem credenciais locais, sem testar a rede do provedor.
        const payment = ['efi', 'mercado_pago', 'gates2b'].includes(key);
        const text = payment && status === 'ONLINE' ? i18n.configured : statuses[status] || i18n.unknown;
        return { group, label: labels[key] || key, text, message: value?.message };
    });
    const order = ['issue', 'ok', 'disabled'];
    entries.sort((a, b) => order.indexOf(a.group) - order.indexOf(b.group));

    dom.systemHealthContainer.innerHTML = entries.map(({ group, label, text, message }) => {
        const style = groups[group];
        return `
            <article data-group="${group}" class="min-w-0 p-4 border rounded-xl ${style.card}">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <h4 class="font-semibold text-sm text-gray-900 dark:text-gray-100">${escapeHtml(label)}</h4>
                    <span class="flex items-center gap-1 text-xs font-semibold ${style.text}">
                        <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="${style.icon}"/></svg>
                        ${escapeHtml(text)}
                    </span>
                </div>
                <p class="mt-2 text-sm break-words text-gray-600 dark:text-gray-300">${escapeHtml(message)}</p>
            </article>`;
    }).join('');
}

export function setupSystemHealth(initialRequest) {
    const { i18n, urls } = state;
    const container = dom.systemHealthContainer;
    const refresh = document.getElementById('healthRefresh');
    const filters = document.getElementById('healthFilters');
    const updated = document.getElementById('healthUpdated');
    const error = document.getElementById('healthError');
    let selected = 'all';
    let lastUpdate = '';

    function filter(group) {
        const cards = [...container.querySelectorAll('[data-group]')];
        selected = cards.some(card => card.dataset.group === group) ? group : 'all';
        for (const button of filters.querySelectorAll('button')) {
            const key = button.dataset.filter;
            const count = key === 'all' ? cards.length : cards.filter(card => card.dataset.group === key).length;
            button.querySelector('strong').textContent = count;
            button.disabled = !count;
            button.setAttribute('aria-pressed', String(selected === key));
        }
        cards.forEach(card => card.classList.toggle('hidden', selected !== 'all' && card.dataset.group !== selected));
        filters.classList.remove('hidden');
    }

    async function update(request) {
        refresh.disabled = true;
        refresh.querySelector('svg').classList.add('animate-spin');
        container.setAttribute('aria-busy', 'true');
        error.classList.add('hidden');
        updated.textContent = i18n.checking;
        try {
            const data = await request;
            if (!data?.success || !data.health || !Object.keys(data.health).length) throw new Error(i18n.healthError);
            renderSystemHealth(data.health);
            filter(selected);
            lastUpdate = i18n.updatedAt.replace('{time}', new Date().toLocaleTimeString(document.documentElement.lang || 'pt-BR'));
            return true;
        } catch {
            if (!lastUpdate) container.replaceChildren();
            error.textContent = lastUpdate ? i18n.healthStale : i18n.healthError;
            error.classList.remove('hidden');
            return false;
        } finally {
            updated.textContent = lastUpdate;
            container.setAttribute('aria-busy', 'false');
            refresh.querySelector('svg').classList.remove('animate-spin');
            refresh.disabled = false;
        }
    }

    filters.addEventListener('click', event => {
        const button = event.target.closest('button[data-filter]');
        if (button) filter(button.dataset.filter);
    });
    refresh.addEventListener('click', () => update(fetchAPI(urls.healthUrl)));
    container.innerHTML = '<div class="h-24 rounded-xl bg-gray-100 dark:bg-gray-900/50 animate-pulse"></div>'.repeat(6);
    return update(initialRequest);
}
