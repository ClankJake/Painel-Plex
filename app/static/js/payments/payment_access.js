import { paymentState } from './payment_status.js';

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
