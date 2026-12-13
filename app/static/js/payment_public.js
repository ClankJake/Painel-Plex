import { copyToClipboard, lerConfiguracaoDoScript } from './utils.js';
import { bindPlexPopup } from './plex_popup.js';

const { urls, i18n } = lerConfiguracaoDoScript('payment-public-script');
const byId = id => document.getElementById(id);
const container = byId('paymentContainer');
const reactivation = container.dataset.isReactivation === 'true';
const token = urls.token;
const formatMoney = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
const money = cents => formatMoney.format(cents / 100);
const cents = value => Math.round(Number(value) * 100);
const providerNames = { EFI: i18n.payWithEfi, MERCADOPAGO: i18n.payWithMp, GATES2B: i18n.payWithGates2b };
const pix = byId('initiatePixButton');
const input = byId('couponCodeInput');
const apply = byId('applyCouponBtn');
const couponStatus = byId('coupon-status');
const dialog = byId('providerChoiceModal');
let providers;
let plan;
let coupon;
let version = 0;
let validating = false;
let charging = false;

// Um link público vencido precisa de uma mensagem nesta página. Redirecionar
// para o login ou repetir automaticamente a criação da cobrança não é seguro.
async function request(url, body, fallback = i18n.loadError) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), body ? 45000 : 15000);
    let response, result;
    try {
        response = await fetch(url, {
            method: body ? 'POST' : 'GET', cache: 'no-store', signal: controller.signal,
            headers: { 'Content-Type': 'application/json' },
            body: body ? JSON.stringify(body) : undefined
        });
        result = await response.json();
    } catch {
        throw new Error(fallback);
    } finally {
        clearTimeout(timer);
    }
    if (!response.ok || !result?.success) {
        const error = new Error(result?.message || fallback);
        error.priceChanged = result?.price_changed === true;
        throw error;
    }
    return result;
}

function step(index) {
    [...byId('payment-steps').children].forEach((item, i) => {
        if (i === index) item.setAttribute('aria-current', 'step');
        else item.removeAttribute('aria-current');
        item.firstElementChild.className = 'rounded-full h-1 mb-2 ' +
            (i < index || index === 2 ? 'bg-emerald-500' : i === index ? 'bg-yellow-400' : 'bg-gray-200 dark:bg-gray-700');
        item.className = 'flex-1 min-w-0 ' + (i === index ? 'text-gray-900 dark:text-gray-100' : 'text-gray-500 dark:text-gray-400');
    });
    ['payment-section', 'pix-display', 'success-display'].forEach((id, i) => byId(id).classList.toggle('hidden', i !== index));
    byId('user-info-header').classList.toggle('hidden', index === 2);
}

function showAccount(profile) {
    const name = profile.username || urls.username;
    byId('user-username').textContent = name;
    byId('avatar-initial').textContent = Array.from(name || '?')[0].toUpperCase();
    const avatar = byId('user-thumb');
    if (profile.thumb && !profile.thumb.includes('placehold.co')) {
        avatar.onload = () => { avatar.hidden = false; };
        avatar.onerror = () => { avatar.hidden = true; };
        avatar.src = profile.thumb;
    }
    const date = byId('user-expiration');
    if (date && profile.expiration_date_iso && profile.expiration_date_formatted) {
        const expired = Date.parse(profile.expiration_date_iso) <= Date.now();
        if (expired) {
            const badge = byId('access-badge');
            badge.textContent = i18n.expired;
            badge.className = 'inline-flex px-2 py-1 rounded-md text-xs font-semibold bg-amber-100 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200';
        }
        date.textContent = [expired ? i18n.expiredOn : i18n.expiresOn, profile.expiration_date_formatted].join(' ');
    }
}

const total = () => coupon?.amount ?? plan.amount;

function updateSummary() {
    const amount = total();
    const credit = coupon?.credit ?? plan.price - plan.amount;
    const discount = Math.max(0, plan.price - credit - amount);
    for (const [id, value] of [['coupon-line', discount], ['credit-line', credit]]) {
        const line = byId(id);
        line.classList.toggle('hidden', value <= 0);
        line.querySelector('dd').textContent = '− ' + money(value);
    }
    byId('payment-total').textContent = money(amount);
    const label = reactivation ? i18n.reactivateForPrice : i18n.generatePixForPrice;
    byId('btn-text-content').textContent = charging ? i18n.wait : amount === 0 ? i18n.activateFreeSubscription
        : label.replace('{price}', (amount / 100).toFixed(2).replace('.', ','));
    pix.disabled = charging || validating || !byId('refresh-prices').hidden;
    input.disabled = charging;
    apply.disabled = charging || validating || !input.value.trim() || Boolean(coupon);
    byId('plan-options').querySelectorAll('input').forEach(radio => { radio.disabled = charging; });
    byId('coupon-form').setAttribute('aria-busy', String(validating));
}

function clearCoupon() {
    version++;
    validating = false;
    coupon = null;
    couponStatus.textContent = '';
    byId('charge-error').textContent = '';
    updateSummary();
}

function setupOptions(options) {
    const plans = Object.entries(options.prices || {}).map(([screens, price]) => ({
        screens, price: cents(price), amount: cents(options.payable_prices?.[screens] ?? price)
    })).filter(p => /^\d+$/.test(p.screens) && p.price > 0 && Number.isSafeInteger(p.amount) && p.amount >= 0);
    providers = Object.keys(providerNames).filter(key => options.providers?.[key.toLowerCase()]);
    if (!plans.length || !providers.length) throw new Error(i18n.noProvider);
    const list = byId('plan-options');
    list.replaceChildren();
    plans.forEach((option, index) => {
        const row = document.createElement('label');
        row.className = 'flex items-center gap-3 flex-wrap rounded-xl p-3 border border-gray-200 dark:border-gray-700 has-[:checked]:border-yellow-500 has-[:checked]:bg-yellow-50 dark:has-[:checked]:bg-yellow-900/20 cursor-pointer';
        const radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'payment-plan';
        radio.value = option.screens;
        radio.checked = index === 0;
        radio.className = 'w-5 h-5 shrink-0 accent-yellow-500';
        radio.onchange = () => {
            plan = option;
            input.value = '';
            clearCoupon();
        };
        const title = document.createElement('span');
        title.className = 'flex-1 font-semibold';
        title.textContent = option.screens === '0' ? i18n.defaultPlan :
            [option.screens, option.screens === '1' ? i18n.screenSingular : i18n.screenPlural].join(' ');
        const price = document.createElement('strong');
        price.textContent = money(option.price);
        row.append(radio, title, price);
        list.append(row);
    });
    plan = plans[0];
    input.value = '';
    clearCoupon();
    byId('provider-options').replaceChildren(...providers.map(provider => {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.provider = provider;
        button.textContent = providerNames[provider];
        button.className = 'w-full rounded-xl px-4 py-3 bg-emerald-700 hover:bg-emerald-800 text-white font-semibold';
        button.onclick = () => { dialog.close(); generate(provider); };
        return button;
    }));
}

input.addEventListener('input', clearCoupon);
byId('coupon-form').addEventListener('submit', async event => {
    event.preventDefault();
    const code = input.value.trim().toUpperCase();
    if (!code || apply.disabled) return;
    const id = ++version;
    validating = true;
    couponStatus.className = 'text-sm mt-2 text-gray-600 dark:text-gray-300';
    couponStatus.textContent = i18n.wait;
    updateSummary();
    try {
        const result = await request(urls.validateCouponUrl, { token, code, screens: plan.screens, include_credit: true });
        if (version !== id) return;
        const amount = cents(result.discounted_price);
        if (!Number.isSafeInteger(amount) || amount < 0 || amount > plan.price) throw new Error(i18n.loadError);
        coupon = { code, amount, credit: cents(result.referral_credit_applied || 0) };
        couponStatus.className = 'text-sm mt-2 text-emerald-700 dark:text-emerald-300';
        couponStatus.textContent = result.message;
    } catch (error) {
        if (version !== id) return;
        couponStatus.className = 'text-sm mt-2 text-red-700 dark:text-red-300';
        couponStatus.textContent = error.message;
    } finally {
        if (version === id) {
            validating = false;
            updateSummary();
        }
    }
});

pix.onclick = () => {
    if (total() > 0 && providers.length > 1) dialog.showModal();
    else generate(total() > 0 ? providers[0] : undefined);
};

async function generate(provider) {
    if (charging || validating) return;
    charging = true;
    byId('charge-error').textContent = '';
    updateSummary();
    try {
        const result = await request(urls.createChargeUrl, {
            token, screens: plan.screens, provider, coupon_code: coupon?.code || null, expected_cents: total()
        }, i18n.chargeError);
        if (result.free_renewal) return finish(result);
        const txid = result.payment_id || result.txid;
        if (!txid || !result.pix_copy_paste) throw new Error(i18n.chargeError);
        byId('pix-amount').textContent = money(total());
        byId('pix-copy-paste').value = result.pix_copy_paste;
        const qr = byId('pix-qr-code');
        if (result.qr_code_image) {
            qr.onload = () => { qr.hidden = false; };
            qr.src = result.qr_code_image;
        }
        step(1);
        byId('pix-title').focus();
        monitorPayment(txid);
    } catch (error) {
        charging = false;
        byId('refresh-prices').hidden = !error.priceChanged;
        updateSummary();
        byId('charge-error').textContent = error.message;
    }
}

byId('copy-pix-code').onclick = async () => {
    const field = byId('pix-copy-paste');
    const ok = await copyToClipboard(field.value);
    byId('copy-status').textContent = ok ? i18n.codeCopied : i18n.copyFailed;
    if (!ok) {
        field.focus();
        field.select();
    }
};

function monitorPayment(txid) {
    const url = urls.getPaymentStatusBaseUrl.replace('__TXID__', encodeURIComponent(txid));
    const button = byId('check-payment');
    const status = byId('polling-status');
    status.textContent = i18n.pending;
    let timer;
    let checking = false;
    let finished = false;
    let failures = 0;
    function stop() {
        finished = true;
        clearTimeout(timer);
        document.removeEventListener('visibilitychange', visibility);
        button.hidden = true;
    }
    function visibility() {
        clearTimeout(timer);
        if (!document.hidden) check();
    }
    async function check() {
        if (checking || finished || document.hidden) return;
        clearTimeout(timer);
        checking = button.disabled = true;
        status.textContent = i18n.wait;
        try {
            const result = await request(url);
            failures = 0;
            if (['PROCESSANDO', 'FALHOU', 'EXPIRADA', 'CANCELADA'].includes(result.status)) {
                byId('pix-tools').hidden = true;
                byId('pix-title').textContent = i18n.paymentStatus;
            }
            if (result.status === 'CONCLUIDA') {
                stop();
                finish(result);
            } else if (['FALHOU', 'EXPIRADA', 'CANCELADA'].includes(result.status)) {
                stop();
                status.textContent = i18n.paymentReview;
            } else {
                status.textContent = result.status === 'PROCESSANDO' ? i18n.processing : i18n.pending;
            }
        } catch {
            failures++;
            status.textContent = failures >= 3 ? i18n.unconfirmed : i18n.pollingError;
        } finally {
            checking = button.disabled = false;
            if (!finished && !document.hidden) timer = setTimeout(check, Math.min(30000, 5000 * (failures + 1)));
        }
    }
    button.onclick = check;
    document.addEventListener('visibilitychange', visibility);
    timer = setTimeout(check, 5000);
}

function finish({ user_status, invite_link }) {
    const pending = user_status === 'inactive' || (reactivation && user_status !== 'active');
    const plex = byId('reactivate-plex-login-btn');
    byId('reactivation-action-area').classList.toggle('hidden', !pending);
    byId('default-login-btn-container').classList.toggle('hidden', pending);
    byId('success-title').textContent = pending ? i18n.reactivationCheckEmailTitle :
        reactivation ? i18n.reactivationSuccessTitle : i18n.renewalSuccessTitle;
    byId('success-message').textContent = pending ? (plex ? i18n.reactivationCheckEmailMessage : i18n.pendingAccess) :
        reactivation ? i18n.reactivationSuccessMessage : i18n.renewalSuccessMessage;
    if (pending && plex && /^https:\/\/([a-z0-9-]+\.)*plex\.tv\//i.test(invite_link) && !invite_link.includes('app.plex.tv/desktop')) {
        byId('reactivation-invite-link-btn').href = invite_link;
        byId('reactivation-invite-link-area').classList.remove('hidden');
    }
    step(2);
    byId('success-title').focus();
}

bindPlexPopup({
    button: byId('reactivate-plex-login-btn'), urls, i18n,
    onError(message) { byId('plex-error').textContent = message; },
    async onSuccess(data) {
        if (!data.token) throw new Error(i18n.authCheckError);
        await request(urls.finalizeReactivation, { plex_token: data.token, payment_token: token }, i18n.authCheckError);
        finish({ user_status: 'active' });
    }
});

async function load() {
    byId('loadingIndicator').classList.remove('hidden');
    byId('errorContainer').classList.add('hidden');
    try {
        const [profile, options] = await Promise.all([
            request(urls.getPublicProfileUrl),
            request(urls.getPaymentOptionsUrl + '?' + new URLSearchParams({ token }))
        ]);
        byId('refresh-prices').hidden = true;
        showAccount(profile.profile);
        setupOptions(options);
        step(0);
        container.classList.remove('hidden');
    } catch (error) {
        byId('errorMessage').textContent = error.message;
        byId('errorContainer').classList.remove('hidden');
    } finally {
        byId('loadingIndicator').classList.add('hidden');
    }
}

byId('refresh-prices').onclick = () => {
    container.classList.add('hidden');
    load();
};
byId('retry-load').onclick = load;
load();
