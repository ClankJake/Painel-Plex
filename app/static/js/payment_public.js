import { openPix, pendingCard } from './payments/payment_card.js';
import { cents, money, paymentSummary } from './payments/payment_summary.js';
import { chooseProvider, operationKey } from './payments/payment_provider.js';
import { accessProgress } from './payments/payment_access.js';
import { lerConfiguracaoDoScript } from './utils.js';
import { bindPlexPopup } from './plex_popup.js';

const { urls, i18n } = lerConfiguracaoDoScript('payment-public-script');
const byId = id => document.getElementById(id);
const container = byId('paymentContainer');
const reactivation = container.dataset.isReactivation === 'true';
const token = urls.token;
const pix = byId('initiatePixButton');
const input = byId('couponCodeInput');
const apply = byId('applyCouponBtn');
const couponStatus = byId('coupon-status');
let providers, quoteRevision;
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
            headers: { 'Content-Type': 'application/json',
                ...(url === urls.createChargeUrl ? { 'Idempotency-Key': operationKey() } : {}) },
            body: body ? JSON.stringify(body) : undefined
        });
        result = await response.json();
    } catch {
        throw Object.assign(new Error(fallback), { uncertain: true });
    } finally {
        clearTimeout(timer);
    }
    if (!response.ok || !result?.success) {
        const error = new Error(response.status >= 500 ? fallback : result?.message || fallback);
        error.priceChanged = response.status === 409 && result?.price_changed === true;
        error.pending = result?.pending;
        error.refresh = ['subscription_changed', 'reservation_changed'].includes(result?.code);
        error.uncertain = response.status >= 500;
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

let loadVersion = 0;
async function loadAvatar(profile, id) {
    const retry = byId('retry-avatar');
    retry.hidden = true;
    const url = new URL(urls.getPublicProfileUrl, location.href);
    url.searchParams.set('part', 'avatar');
    try {
        const result = await request(url);
        if (id === loadVersion) showAccount({ ...profile, thumb: result.profile.thumb });
    } catch {
        if (id !== loadVersion) return;
        retry.hidden = false;
        retry.onclick = () => loadAvatar(profile, id);
    }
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
    const days = profile.expiration_info?.days_left;
    const contract = profile.screens == null ? '' : profile.screens === 1 ? i18n.oneScreen : profile.screens
        ? i18n.currentPlan.replace('{n}', profile.screens) : i18n.unlimited;
    byId('contract').textContent = [contract, days === 0 ? i18n.today : days === 1 ? i18n.tomorrow :
        days > 0 ? i18n.remaining.replace('{n}', days) : ''].filter(Boolean).join(' · ');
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
    paymentSummary(plan.price, amount, credit);
    const label = reactivation ? i18n.reactivateForPrice : i18n.generatePixForPrice;
    byId('btn-text-content').textContent = charging ? i18n.wait : amount === 0 ? i18n.activateFreeSubscription
        : label.replace('{price}', (amount / 100).toFixed(2).replace('.', ','));
    pix.disabled = charging || validating || !byId('refresh-prices').hidden;
    if (amount > 0 && !Object.values(providers).some(Boolean)) {
        pix.disabled = true;
        byId('btn-text-content').textContent = i18n.noProvider;
    }
    byId('remove-coupon').hidden = !coupon;
    byId('remove-coupon').disabled = charging;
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
    providers = options.providers || {};
    quoteRevision = options.quote_revision;
    if (!plans.length) throw new Error(i18n.noProvider);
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
}

const disclosure = byId('coupon-disclosure');
disclosure.ontoggle = () => {
    if (coupon || couponStatus.textContent) disclosure.open = true;
    disclosure.querySelector('summary').setAttribute('aria-expanded', String(disclosure.open));
};
byId('remove-coupon').onclick = () => {
    input.value = '';
    clearCoupon();
    input.focus();
};
input.addEventListener('input', clearCoupon);
byId('coupon-form').addEventListener('submit', async event => {
    event.preventDefault();
    const code = input.value.trim().toUpperCase();
    if (!code || apply.disabled) return;
    disclosure.open = true;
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
    if (total() === 0) generate();
    else chooseProvider(providers, i18n, generate);
};

function showPix(result) {
    step(1);
    openPix(result, urls.getPaymentStatusBaseUrl, finish, load);
}

async function generate(provider) {
    if (charging || validating) return;
    charging = true;
    byId('charge-error').textContent = '';
    updateSummary();
    try {
        const result = await request(urls.createChargeUrl, {
            token, screens: plan.screens, provider, quote_revision: quoteRevision, coupon_code: coupon?.code || null, expected_cents: total()
        }, i18n.chargeError);
        if (result.free_renewal) return finish(result);
        if (!result.txid && !result.payment_id) throw new Error(i18n.chargeError);
        showPix({ value: total() / 100, screens: plan.screens, ...result });
    } catch (error) {
        charging = false;
        if (error.pending) {
            byId('payment-section').classList.add('hidden');
            return pendingCard(error.pending, showPix);
        }
        byId('refresh-prices').hidden = !error.priceChanged && !error.uncertain && !error.refresh;
        updateSummary();
        byId('charge-error').textContent = error.uncertain ? i18n.unconfirmed : error.message;
    }
}

let receipt;
function finish(data) {
    receipt = data;
    const { invite_link } = data;
    const { pending, invite } = accessProgress(data, finish);
    const plex = byId('reactivate-plex-login-btn');
    byId('reactivation-action-area').classList.toggle('hidden', !pending || Boolean(plex && !invite));
    byId('default-login-btn-container').classList.toggle('hidden', Boolean(pending && plex && invite));
    byId('success-title').textContent = data.resume_invite ? i18n.invitePending : data.free_renewal ? i18n.freeConfirmed :
        pending ? i18n.reactivationCheckEmailTitle : reactivation ? i18n.reactivationSuccessTitle : i18n.renewalSuccessTitle;
    byId('success-message').textContent = pending ? (plex && invite ? i18n.reactivationCheckEmailMessage : i18n.pendingAccess) :
        reactivation && !data.free_renewal ? i18n.reactivationSuccessMessage : i18n.renewalSuccessMessage;
    byId('reactivation-invite-link-area')?.classList.add('hidden');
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
        const updated = await request(urls.finalizeReactivation, { plex_token: data.token, payment_token: token }, i18n.authCheckError);
        finish({ ...receipt, user_status: 'unknown', invite_link: null, resume_invite: false, ...updated });
    }
});

async function load() {
    const id = ++loadVersion;
    container.classList.add('hidden');
    byId('loadingIndicator').classList.remove('hidden');
    byId('errorContainer').classList.add('hidden');
    try {
        const [profile, options] = await Promise.all([
            request(urls.getPublicProfileUrl),
            request(urls.getPaymentOptionsUrl + '?' + new URLSearchParams({ token }))
        ]);
        if (id !== loadVersion) return;
        byId('refresh-prices').hidden = true;
        if (profile.profile.deferred_avatar) loadAvatar(profile.profile, id);
        showAccount(profile.profile);
        charging = false;
        step(0);
        container.classList.remove('hidden');
        if (options.reactivation) return finish({ ...options.reactivation, resume_invite: true });
        if (options.pending) {
            byId('payment-section').classList.add('hidden');
            pendingCard(options.pending, showPix);
        } else setupOptions(options);
    } catch (error) {
        if (id !== loadVersion) return;
        container.classList.add('hidden');
        byId('errorMessage').textContent = error.message;
        byId('errorContainer').classList.remove('hidden');
    } finally {
        if (id === loadVersion) byId('loadingIndicator').classList.add('hidden');
    }
}

byId('refresh-prices').onclick = () => {
    container.classList.add('hidden');
    load();
};
byId('retry-load').onclick = load;
load();
