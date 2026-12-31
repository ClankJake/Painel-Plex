import { paymentState } from './payment_status.js';

export function monitorPayment(url, initial, render, countdown) {
    let poll, tick, controller, stopped = false, failures = 0;
    let received = false, review = false, deadline = NaN, expired = false;
    let code = initial.pix_copy_paste;
    let image = initial.qr_code_image;
    let last;
    const valid = () => !stopped && !document.hidden;

    function stop() {
        stopped = true;
        pause();
        document.removeEventListener('visibilitychange', resume);
        window.removeEventListener('pagehide', hide);
        window.removeEventListener('pageshow', restore);
        window.removeEventListener('online', check);
    }
    function hide(event) {
        if (event.persisted) pause();
        else stop();
    }
    function restore(event) {
        if (event.persisted) resume();
    }
    function pause() {
        clearTimeout(poll);
        clearTimeout(tick);
        controller?.abort();
        controller = null;
    }
    function resume() {
        pause();
        if (valid()) {
            updateClock();
            check();
        }
    }
    function updateClock() {
        clearTimeout(tick);
        if (!valid() || last !== 'pending' || !Number.isFinite(deadline)) return;
        const ms = deadline - Date.now();
        countdown(Math.max(0, Math.ceil(ms / 1000)));
        if (ms > 0) tick = setTimeout(updateClock, Math.min(ms, 1000));
        else if (!expired) {
            expired = true;
            render('checking', {}, true);
            check();
        }
    }
    function show(data, busy = false) {
        const state = paymentState(data, received);
        if (state === 'review') review = true;
        if (state === 'received' || data.financial_confirmed) received = true;
        if (state === 'done') {
            stop();
            render(state, data, false);
            return;
        }
        if (data.expires_at && /(?:Z|[+-]\d\d:\d\d)$/.test(data.expires_at)) {
            const end = Date.parse(data.expires_at);
            if (end !== deadline) {
                deadline = end;
                expired = false;
            }
        }
        code ||= data.pix_copy_paste;
        image ||= data.qr_code_image;
        const terminal = ['EXPIRADA', 'CANCELADA', 'FALHOU'].includes(state);
        last = review ? 'review' : state;
        if (last === 'pending' && (expired || !code)) last = 'checking';
        clearTimeout(tick);
        countdown(null);
        if (terminal && !review && data.can_retry === true) stop();
        render(last, { ...data, pix_copy_paste: code, qr_code_image: image }, busy);
        updateClock();
    }
    async function check() {
        if (controller || !valid()) return;
        clearTimeout(poll);
        const active = controller = new AbortController();
        const timeout = setTimeout(() => active.abort(), 15000);
        render(null, {}, true);
        try {
            const response = await fetch(url, {
                cache: 'no-store', signal: active.signal,
                headers: code ? {} : { 'X-Resume-Pix': '1' }
            });
            const data = await response.json();
            if (controller !== active) return;
            if (!response.ok || !data.success || data.unavailable) throw new Error();
            failures = paymentState(data) === 'unknown' || data.uncertain ? failures + 1 : 0;
            show(data);
        } catch {
            if (controller !== active) return;
            failures++;
            render(review ? 'review' : received ? 'received' : 'unknown', {}, false);
        } finally {
            clearTimeout(timeout);
            if (controller === active) {
                controller = null;
                if (valid()) poll = setTimeout(check, Math.min(60000, 5000 * 2 ** Math.min(4, failures)));
            }
        }
    }

    document.addEventListener('visibilitychange', resume);
    window.addEventListener('online', check);
    window.addEventListener('pagehide', hide);
    window.addEventListener('pageshow', restore);
    show({ status: 'ATIVA', ...initial });
    if (!controller && valid()) {
        if (!code || initial.status === 'PROCESSANDO') check();
        else poll = setTimeout(check, 5000);
    }
    return { check, stop };
}
