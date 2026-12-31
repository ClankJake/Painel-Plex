import { paymentState } from './payment_status.js';

const currency = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
export const money = cents => currency.format(cents / 100);
export const cents = value => Math.round(Number(value) * 100);

export function paymentSummary(price, amount, credit) {
    for (const [id, value] of [['coupon-line', Math.max(0, price - credit - amount)], ['credit-line', credit]]) {
        const line = document.getElementById(id);
        line.classList.toggle('hidden', value <= 0);
        line.querySelector('dd').textContent = '− ' + money(value);
    }
    document.getElementById('payment-total').textContent = money(amount);
    document.getElementById('original-price').textContent = money(price);
}

export function chooseProvider(providers, i18n, generate) {
    const names = { EFI: i18n.payWithEfi, MERCADOPAGO: i18n.payWithMp, GATES2B: i18n.payWithGates2b };
    const keys = Object.keys(names).filter(key => providers?.[key.toLowerCase()]);
    if (keys.length === 1) return generate(keys[0]);
    if (!keys.length) return;
    const dialog = document.getElementById('providerChoiceModal');
    document.getElementById('provider-options').replaceChildren(...keys.map(provider => {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.provider = provider;
        button.textContent = names[provider];
        button.className = 'w-full rounded-xl px-4 py-3 bg-emerald-700 hover:bg-emerald-800 text-white font-semibold';
        button.onclick = () => { dialog.close(); generate(provider); };
        return button;
    }));
    dialog.showModal();
}

export const operationKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, '0')).join('');

export function accessProgress(data, refresh) {
    const el = id => document.getElementById('access-' + id);
    const invite = Boolean(data.invite_link || (data.user_status === 'inactive' && data.invite_link === undefined));
    const pending = data.user_status !== 'active' || invite || data.access_pending === true;
    const upgrade = data.free_upgrade || data.is_proration;
    el('paid').hidden = Boolean(data.free_renewal || data.free_upgrade || data.resume_invite);
    el('plan').hidden = Boolean(upgrade || data.resume_invite);
    el('upgrade').hidden = !upgrade;
    el('invite').hidden = !invite || !document.getElementById('reactivate-plex-login-btn');
    el('wait').hidden = !pending;
    el('ready').hidden = pending;
    const end = el('end');
    end.hidden = !data.expiration_date_formatted;
    if (!end.hidden) end.textContent = end.dataset.date.replace('{date}', data.expiration_date_formatted);
    const screens = el('screens');
    screens.hidden = data.effective_screens == null;
    if (!screens.hidden) screens.textContent = data.effective_screens
        ? screens.dataset.screens.replace('{n}', data.effective_screens) : screens.dataset.unlimited;
    const check = document.getElementById('check-access');
    const error = el('error');
    check.hidden = !pending || !data.statusUrl;
    check.disabled = false;
    error.textContent = '';
    const handler = async () => {
        if (check.disabled) return;
        check.disabled = true;
        error.textContent = '';
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000);
        try {
            const response = await fetch(data.statusUrl, { cache: 'no-store', signal: controller.signal });
            const status = await response.json();
            if (!response.ok || !status.success || paymentState(status) !== 'done') throw new Error();
            if (check.onclick === handler) refresh({ ...data, ...status });
        } catch {
            if (check.onclick === handler) error.textContent = check.dataset.error;
        } finally {
            clearTimeout(timeout);
            if (check.onclick === handler) check.disabled = false;
        }
    };
    check.onclick = handler;
    return { pending, invite };
}
