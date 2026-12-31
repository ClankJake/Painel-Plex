import { copyToClipboard, formatarDataHora } from '../utils.js';
import { monitorPayment } from './payment_monitor.js';
import { paymentState } from './payment_status.js';
import { cents, money } from './payment_summary.js';

const el = id => document.getElementById(id);
let monitor;

function planText(data) {
    const labels = el('pix-display').dataset;
    if (data.screens == null) return '';
    if (Number(data.screens) === 1) return labels.single;
    return Number(data.screens) ? labels.screens.replace('{n}', data.screens) : labels.plan;
}

export function pendingCard(data, open) {
    const panel = el('payment-pending');
    const state = paymentState(data);
    if (state !== 'pending') return open(data);
    panel.hidden = false;
    el('pending-plan').textContent = [planText(data), money(cents(data.value))].join(' · ');
    const date = Date.parse(data.expires_at);
    const labels = el('pix-display').dataset;
    el('pending-state').textContent = labels.pending + (Number.isFinite(date)
        ? ' · ' + labels.until.replace('{date}', formatarDataHora(date)) : '');
    el('continue-payment').onclick = el('verify-payment').onclick = () => open(data);
}

export function openPix(data, baseUrl, finish, retry) {
    monitor?.stop();
    const panel = el('pix-display');
    const labels = panel.dataset;
    const button = el('check-payment');
    const again = el('pix-retry');
    const tools = el('pix-tools');
    const field = el('pix-copy-paste');
    const image = el('pix-qr-code');
    const clock = el('pix-countdown');
    el('payment-pending').hidden = true;
    panel.classList.remove('hidden');
    el('pix-amount').textContent = money(cents(data.value));
    el('pix-plan').textContent = planText(data);
    el('copy-status').textContent = '';
    field.value = '';
    image.hidden = true;
    field.onclick = () => field.select();
    el('copy-pix-code').onclick = async event => {
        const copy = event.currentTarget;
        copy.disabled = true;
        const ok = await copyToClipboard(field.value).catch(() => false);
        copy.disabled = false;
        el('copy-status').textContent = ok ? labels.copied : labels.manual;
        if (!ok) {
            field.focus();
            field.select();
        }
    };
    function countdown(seconds) {
        clock.hidden = seconds == null;
        if (clock.hidden) return;
        const time = [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':');
        clock.textContent = labels.expiry.replace('{time}', time);
        clock.classList.toggle('text-amber-800', seconds <= 120);
        clock.classList.toggle('dark:text-amber-300', seconds <= 120);
    }
    function render(state, result, busy) {
        button.disabled = busy;
        button.setAttribute('aria-busy', String(busy));
        if (!state) return;
        tools.hidden = state !== 'pending';
        again.hidden = !(result.can_retry === true && ['EXPIRADA', 'CANCELADA', 'FALHOU'].includes(state));
        button.hidden = !again.hidden || state === 'done';
        if (state === 'done') return finish({ ...result, statusUrl: url });
        el('pix-title').textContent = tools.hidden ? labels.status : labels.title;
        el('polling-status').textContent = state === 'received' && result.integration_delayed
            ? labels.delayed : labels[state.toLowerCase()];
        if (tools.hidden || field.value === result.pix_copy_paste) return;
        field.value = result.pix_copy_paste;
        el('pix-image-error').hidden = Boolean(result.qr_code_image);
        image.onload = () => { image.hidden = false; };
        image.onerror = () => { image.hidden = true; el('pix-image-error').hidden = false; };
        if (result.qr_code_image) image.src = result.qr_code_image;
    }
    const url = baseUrl.replace('__TXID__', encodeURIComponent(data.payment_id || data.txid));
    monitor = monitorPayment(url, data, render, countdown);
    button.onclick = monitor.check;
    again.onclick = () => {
        monitor.stop();
        panel.classList.add('hidden');
        retry();
    };
    if (!panel.classList.contains('hidden')) el('pix-title').focus();
}
