import { bindPlexPopup } from './plex_popup.js';
import { openPix, pendingCard } from './payments/payment_card.js';
import { cents, paymentSummary } from './payments/payment_summary.js';
import { chooseProvider, operationKey } from './payments/payment_provider.js';
import { accessProgress } from './payments/payment_access.js';
import { iniciarTelegram } from './telegram.js';
import { initWatchHistory, loadDevices, loadPayments, loadSection, sectionData, offerRetry } from './account_lists.js';
import { fetchAPI, showToast, copyToClipboard, lerConfiguracaoDoScript, escapeHTML, formatarDataHora,
         soDigitos, separarCodigoDoPais, paisesComOPadrao, juntarTelefone } from './utils.js';

// ==========================================
// SEGURANÇA E UTILITÁRIOS
// ==========================================

// 🐛 Havia aqui uma CÓPIA local do `sanitizeHTML`, e ela divergia da do
// `utils.js`: esta passava por `textContent`, que não escapa aspas. A mesma
// armadilha das três cópias do `formatDateTime`. Quem escapa é o `escapeHTML`
// partilhado, no momento de ESCREVER HTML — nunca à entrada (ver abaixo).

// ==========================================
// CONFIGURAÇÃO, ESTADO E CACHE DOM
// ==========================================

const state = {
    currentUser: null,
    urls: {},
    i18n: {},
    config: {},
    paymentActive: false,
    requestVersion: 0,
    currentRequestFilter: 'all',

    // Plano atual do utilizador e cotação de upgrade pro-rata em curso.
    currentScreens: 0,
    requiresProrationForUpgrade: false,
    requestsSkip: 0
};

const dom = {};

const initializeConfigAndDOM = () => {
    // Cache de Elementos Principais
    Object.assign(dom, {
        loadingIndicator: document.getElementById('loadingIndicator'),
        container: document.getElementById('accountDetailsContainer'),
        errorContainer: document.getElementById('errorContainer'),
        errorMessage: document.getElementById('errorMessage'),
        statusBanner: document.getElementById('status-banner'),
        paymentSection: document.getElementById('payment-section'),
        pixDisplay: document.getElementById('pix-display'),
        privacyToggle: document.getElementById('hide-leaderboard-toggle'),
        accountContent: document.getElementById('main-account-content'),
        tabContainer: document.getElementById('account-tabs')
    });

    // Extração de URLs e Traduções injetados pelo backend no script tag
    document.getElementById('requests-container')?.addEventListener('error', event => {
        if (!event.target.matches('img[data-request-poster]')) return;
        event.target.nextElementSibling.style.display = 'flex';
        event.target.remove();
    }, true);
    const configuracao = lerConfiguracaoDoScript('account-script');
    Object.assign(state.i18n, configuracao.i18n);
    Object.assign(state.urls, configuracao.urls);
    Object.assign(state.config, configuracao.config);
};

// ==========================================
// RENDERIZADORES DE COMPONENTES (UI)
// ==========================================

const renderStatusBanner = (data, expiration) => {
    if (!dom.statusBanner) return;
    const { i18n } = state;
    let bannerHtml = '';

    if (data.reactivation_pending && (!data.is_blocked || ['expired','trial_expired'].includes(data.block_reason))) {
        bannerHtml = `<div class="bg-amber-100 dark:bg-amber-900/40 text-amber-900 dark:text-amber-200 p-4 rounded-lg">${escapeHTML(i18n.reactivationNote)}</div>`;
    } else if (data.is_blocked) {
        switch (data.block_reason) {
            case 'trial_expired':
                bannerHtml = `<div class="bg-orange-100 dark:bg-orange-900/30 border-l-4 border-orange-500 text-orange-700 dark:text-orange-300 p-4 rounded-lg shadow-md"><h3 class="font-bold">${i18n.testEnded}</h3><p>${i18n.testEndedMessage}</p></div>`;
                break;
            case 'expired':
                bannerHtml = `<div class="bg-red-100 dark:bg-red-900/30 border-l-4 border-red-500 text-red-700 dark:text-red-300 p-4 rounded-lg shadow-md"><h3 class="font-bold">${i18n.expiredSignature}</h3><p>${i18n.expiredSignatureMessage}</p></div>`;
                break;
            default: // Bloqueio manual
                bannerHtml = `<div class="bg-red-800/80 border-l-4 border-red-400 text-white p-6 rounded-lg shadow-lg"><h3 class="font-bold text-xl mb-2">${i18n.accessBlocked}</h3><p>${i18n.accessBlockedMessage}</p><p class="mt-2">${i18n.accessBlockedContact}</p></div>`;
                if (dom.accountContent) dom.accountContent.style.display = 'none';
                break;
        }
    } else if (data.is_on_trial) {
        const fim = data.trial_formatted || formatarDataHora(data.trial_end_date, { ausente: i18n.unavailable });
        bannerHtml = `<div class="bg-blue-100 dark:bg-blue-900/30 border-l-4 border-blue-500 text-blue-800 dark:text-blue-200 p-4 rounded-lg shadow-md">
            <h3 class="font-bold">${escapeHTML(i18n.trialActive)}</h3>
            <p>${escapeHTML(i18n.trialEndsAt.replace('{date}', fim))}</p>
        </div>`;
    } else if (expiration.status === 'expired') {
        bannerHtml = `<div class="bg-red-100 dark:bg-red-900/30 border-l-4 border-red-500 text-red-700 dark:text-red-300 p-4 rounded-lg shadow-md"><h3 class="font-bold">${i18n.expiredSignature}</h3><p>${i18n.expiredSignatureMessage}</p></div>`;
    } else if (expiration.status === 'expiring') {
        const expiringMessage = expiration.days_left === 0 
            ? i18n.expiresTodayMessage.replace('{date}', `<strong>${escapeHTML(expiration.date)}</strong>`)
            : expiration.days_left === 1 ? i18n.expiresTomorrow
            : i18n.expiringAccessMessage.replace('{days}', `<strong>${escapeHTML(expiration.days_left)}</strong>`).replace('{date}', `<strong>${escapeHTML(expiration.date)}</strong>`);
        bannerHtml = `<div class="bg-yellow-100 dark:bg-yellow-500/20 border-l-4 border-yellow-500 text-yellow-900 dark:text-yellow-300 p-4 rounded-lg shadow-md"><h3 class="font-bold">${i18n.expiringAccess}</h3><p>${expiringMessage}</p></div>`;
    }

    dom.statusBanner.innerHTML = bannerHtml;
    dom.statusBanner.classList.toggle('hidden', !bannerHtml);
};


// --- INDIQUE E GANHE ---

async function loadReferralCard() {
    const card = document.getElementById('referral-card');
    if (!card || !state.urls.referralInfoUrl) return;

    const target = document.getElementById('referral-state');
    return loadSection(target, state.urls.referralInfoUrl, state.i18n, data => {
        card.classList.add('hidden');
        if (!data.enabled) return;
        for (const id of ['referral-actions', 'referral-credit-box', 'referral-credit-reserved',
                          'referral-history', 'referral-limit']) document.getElementById(id).classList.add('hidden');
        document.getElementById('referral-empty').classList.remove('hidden');
        if (!data.pode_indicar) {
            card.classList.remove('hidden');
            return;
        }
        if (!data.link) return;

        document.getElementById('referral-link').value = data.link;

        const rewardEl = document.getElementById('referral-reward-text');
        if (data.reward_type === 'credit') {
            rewardEl.textContent = (state.i18n.referralRewardCredit || 'Ganhe R$ {credit} de crédito quando um amigo fizer a primeira assinatura paga pelo seu link.')
                .replace('{credit}', Number(data.reward_credit || 0).toLocaleString('pt-BR', { minimumFractionDigits: 2 }));
        } else {
            rewardEl.textContent = (state.i18n.referralRewardDays || 'Ganhe {days} dia(s) grátis quando um amigo fizer a primeira assinatura paga pelo seu link.')
                .replace('{days}', data.reward_days || 0);
        }

        document.getElementById('referral-pending').textContent = data.pending;
        const moeda = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
        if (data.reward_type === 'credit' || data.current_credit > 0) {
            document.getElementById('referral-credit-box').classList.remove('hidden');
            document.getElementById('referral-credit').textContent = moeda.format(data.available_credit);
            if (data.reserved_credit > 0) {
                const reservado = document.getElementById('referral-credit-reserved');
                reservado.textContent = state.i18n.referralCreditReserved.replace('{value}', moeda.format(data.reserved_credit));
                reservado.classList.remove('hidden');
            }
        }
        if (data.max_rewards > 0) {
            const limite = document.getElementById('referral-limit');
            limite.textContent = state.i18n.referralLimit.replace('{count}', data.total_confirmed).replace('{limit}', data.max_rewards);
            limite.classList.remove('hidden');
        }

        document.getElementById('referral-total').textContent = data.total_referred || 0;
        document.getElementById('referral-confirmed').textContent = data.total_confirmed || 0;

        const lista = document.getElementById('referral-list');
        lista.replaceChildren();
        const rotulos = {
            rewarded: state.i18n.referralConfirmedLabel,
            held: state.i18n.referralHeldLabel,
            limit_reached: state.i18n.referralLimitLabel,
            awaiting_payment: state.i18n.referralPendingLabel,
            awaiting_reward: state.i18n.referralProcessingLabel
        };
        for (const pessoa of data.referred_users) {
            const linha = document.createElement('li');
            linha.className = 'flex items-center justify-between gap-3 text-xs';
            const nome = document.createElement('strong');
            nome.className = 'break-all';
            nome.textContent = pessoa.username;
            const status = document.createElement('span');
            status.className = 'text-right text-gray-600 dark:text-gray-300';
            status.textContent = rotulos[pessoa.status];
            linha.append(nome, status);
            lista.append(linha);
        }
        if (lista.childElementCount) {
            document.getElementById('referral-empty').classList.add('hidden');
            document.getElementById('referral-history').classList.remove('hidden');
        }

        document.getElementById('copy-referral-link').onclick = async () => {
            const ok = await copyToClipboard(data.link);
            showToast(ok ? (state.i18n.referralLinkCopied || 'Link copiado!') : (state.i18n.error || 'Erro'), ok ? 'success' : 'error');
        };

        document.getElementById('referral-actions').classList.remove('hidden');
        card.classList.remove('hidden');
    });
}

function renderAvatar(data) {
    const avatar = document.getElementById('user-thumb');
    if (data.thumb) {
        avatar.onerror = () => { avatar.hidden = true; };
        avatar.src = data.thumb;
        avatar.hidden = false;
    }
}

const renderProfileBaseInfo = (data, expiration) => {
    const { i18n } = state;
    document.getElementById('avatar-initial').textContent = Array.from(data.username || '?')[0].toUpperCase();
    if (!state.initialized) renderAvatar(data);
    document.getElementById('user-username').textContent = data.username;
    document.getElementById('user-email').textContent = data.email || '';
    if (!state.initialized) dom.privacyToggle.checked = Boolean(data.hide_from_leaderboard);
    if (data.deferred && !state.initialized) {
        loadExtra('avatar', 'account-avatar-state', renderAvatar);
        if (!data.is_admin) {
            loadExtra('libraries', 'library-list', renderLibraries);
            loadExtra('stats', 'account-stats-state', renderStats);
        }
    }
    if (data.is_admin) {
        const badge = document.getElementById('user-admin-badge');
        badge.classList.remove('hidden');
        badge.classList.add('inline-flex');
        document.getElementById('user-admin-note').classList.remove('hidden');
        return;
    }

    state.currentScreens = data.screens ?? (parseInt(data.screen_limit, 10) || 0);
    document.getElementById('user-join-date').textContent = data.join_date || i18n.unavailable;
    document.getElementById('user-screen-limit').textContent = data.effective_screens || state.currentScreens || data.screen_limit;
    const trial = data.trial_ended || data.is_on_trial || data.block_reason === 'trial_expired';
    const expired = data.trial_ended || data.is_blocked || data.inactive || (!trial && expiration.status === 'expired');
    const awaiting = data.reactivation_pending || data.invite_pending;
    const expiring = awaiting || expiration.status === 'expiring';
    const renew = document.getElementById('account-renew');
    renew.disabled = Boolean(data.reactivation_pending && !data.invite_pending);
    document.getElementById('renew-label').textContent = data.pending_payment || state.paymentActive ? i18n.track :
        data.invite_pending ? i18n.invitePending : awaiting ? i18n.reactivating :
        trial ? (expired ? i18n.activate : i18n.subscribe) : expired ? i18n.reactivate :
        expiration.days_left === 0 ? i18n.renewToday : expiring ? i18n.renewNow : i18n.managePlan;
    document.getElementById('user-plan').textContent = state.currentScreens
        ? state.currentScreens + ' ' + (state.currentScreens === 1 ? i18n.screenSingular : i18n.screenPlural)
        : i18n.unlimited;
    const plan = document.getElementById('user-screen-limit-note');
    plan.hidden = !(data.effective_screens > state.currentScreens);
    const extras = data.effective_screens - state.currentScreens;
    const temporary = extras === 1 ? i18n.extraScreen : i18n.extraScreens.replace('{n}', extras);
    plan.textContent = plan.hidden ? '' : document.getElementById('user-plan').textContent + ' + ' + temporary;
    const days = document.getElementById('user-expiration-note');
    days.hidden = awaiting || trial || expired || !(expiration.days_left > 0);
    days.textContent = days.hidden ? '' : expiration.days_left === 1 ? i18n.expiresTomorrow :
        i18n.daysLeft.replace('{days}',expiration.days_left);
    const status = document.getElementById('account-status');
    status.textContent = awaiting ? i18n.reactivating : expired ? i18n.inactive : trial ? i18n.trial : expiring ? i18n.expiresSoon : i18n.active;
    status.dataset.base ||= status.className;
    status.className = status.dataset.base;
    status.className += expired && !awaiting ? ' bg-red-100 text-red-800 dark:bg-red-900/40 dark:text-red-300'
        : trial || expiring ? ' bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-300'
            : ' bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-300';
    const caption = document.querySelector('#user-expiration-container dt');
    caption.dataset.label ||= caption.textContent;
    caption.textContent = trial ? i18n.trialUntil : caption.dataset.label;
    document.getElementById('user-expiration').textContent = trial
        ? data.trial_formatted || formatarDataHora(data.trial_end_date, { ausente: i18n.unavailable })
        : expiration.date || (expired ? i18n.unavailable : i18n.noExpiration);

    if (data.deferred && document.getElementById('xp-store')) {
        loadExtra('benefits', 'benefits', renderBenefits);
    }
    if (!data.deferred) {
        renderLibraries(data);
        renderStats(data);
    }
};

function renderBenefits({ coupons, screens }) {
    const target = document.getElementById('benefits');
    if (!coupons && !screens.length) return;
    const rows = screens.map(date => target.dataset.until.replace('{date}', date));
    if (coupons) rows.push(target.dataset.coupons.replace('{n}', coupons));
    for (const text of rows) {
        const line = document.createElement('p');
        line.textContent = text;
        target.append(line);
    }
    const link = document.createElement('button');
    link.className = 'font-semibold py-3 text-blue-700 dark:text-blue-300';
    link.textContent = target.dataset.link;
    link.onclick = () => {
        document.getElementById('account-overview-tab').click();
        const store = document.getElementById('xp-store');
        store.open = true;
        store.querySelector('summary').focus();
    };
    target.append(link);
}

function loadExtra(part, id, render) {
    const url = new URL(state.urls.getAccountDetailsUrl, location.href);
    url.searchParams.set('part', part);
    loadSection(document.getElementById(id), url.href, state.i18n, render);
}

function renderLibraries(data) {
    const { i18n } = state;
    const libraryList = document.getElementById('library-list');
    libraryList.innerHTML = (data.libraries || []).map(lib =>
        `<span class="break-all bg-blue-100 text-blue-800 text-xs font-medium px-2.5 py-1 rounded-lg dark:bg-blue-900/40 dark:text-blue-300">${escapeHTML(lib)}</span>`
    ).join('') || `<p class="text-gray-500 dark:text-gray-400 text-sm">${data.libraries_available === false ? i18n.noLibrariesData : i18n.noSharedLibrary}</p>`;

}

function renderStats(data) {
    // 🎮 Sistema de XP/Nível: reaproveita 'level_info' já calculado pelo backend
    // dentro de watch_stats (o mesmo objeto usado na página de Estatísticas).
    const levelInfo = data.watch_stats && data.watch_stats.level_info;
    const levelBadge = document.getElementById('user-level-badge');

    if (levelBadge) {
        const level = levelInfo?.level_number;
        levelBadge.classList.toggle('hidden', level == null);
        if (level == null) return;
        levelBadge.textContent = [levelInfo.level_icon, state.i18n.level, level].filter(Boolean).join(' ');
        levelBadge.title = levelInfo.level_name || '';
    }
};

// ==========================================
// LÓGICA DE PAGAMENTOS E PIX
// ==========================================


/**
 * Mostra (ou limpa) a caixa que explica o upgrade proporcional.
 * Passar 'null' remove a caixa — usado sempre que o utilizador troca de plano.
 */
function renderProrationBox(quote) {
    const existing = document.getElementById('proration-box');
    if (existing) existing.remove();
    if (!quote) return;

    const plansContainer = document.querySelector('input[name="payment-plan"]')?.closest('.space-y-3');
    if (!plansContainer) return;

    const box = document.createElement('div');
    box.id = 'proration-box';
    box.className = 'mt-4 p-4 rounded-xl bg-emerald-50 dark:bg-emerald-900/20 border border-emerald-200 dark:border-emerald-700/40';

    if (quote.is_free) {
        box.innerHTML = `
            <div class="flex items-start gap-3">
                <span class="text-2xl leading-none">🎉</span>
                <div>
                    <p class="font-bold text-emerald-800 dark:text-emerald-300 text-sm">${escapeHTML(state.i18n.upgradeFreeTitle || 'Upgrade sem custo!')}</p>
                    <p class="text-xs text-emerald-700/80 dark:text-emerald-400/80 mt-1">
                        ${escapeHTML((state.i18n.upgradeFreeDesc || 'Faltam {days} dia(s) para o vencimento — o valor proporcional é tão baixo que o upgrade é gratuito.').replace('{days}', quote.days_remaining))}
                    </p>
                </div>
            </div>`;
    } else {
        const valor = Number(quote.amount).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
        box.innerHTML = `
            <div class="flex items-start gap-3">
                <span class="text-2xl leading-none">🔼</span>
                <div class="flex-1">
                    <p class="font-bold text-emerald-800 dark:text-emerald-300 text-sm">${escapeHTML(state.i18n.upgradeNowTitle || 'Faça upgrade agora, pagando só a diferença')}</p>
                    <p class="text-xs text-emerald-700/80 dark:text-emerald-400/80 mt-1">
                        ${escapeHTML((state.i18n.upgradeNowDesc || 'Como faltam {days} dia(s) no seu plano atual, você paga apenas {price} e as telas ficam disponíveis imediatamente. O seu vencimento não muda.')
                            .replace('{days}', quote.days_remaining).replace('{price}', valor))}
                    </p>
                    ${state.requiresProrationForUpgrade ? `
                        <!-- Pro-rata obrigatório: o checkbox fica fixo (a renovação a preço
                             cheio com mais telas só é permitida perto do vencimento). -->
                        <input type="checkbox" id="proration-toggle" checked class="hidden">
                        <p class="text-xs text-emerald-700/70 dark:text-emerald-400/70 mt-3 italic">
                            ${escapeHTML(state.i18n.upgradeOnlyProration || 'A troca de plano em uma renovação completa fica disponível perto do vencimento.')}
                        </p>
                    ` : `
                        <label class="flex items-center gap-2 mt-3 cursor-pointer">
                            <input type="checkbox" id="proration-toggle" checked class="h-4 w-4 rounded text-emerald-600 focus:ring-emerald-500 border-gray-300 dark:border-gray-600">
                            <span class="text-xs font-semibold text-emerald-800 dark:text-emerald-300">${escapeHTML(state.i18n.upgradeUseProration || 'Pagar apenas a diferença')}</span>
                        </label>
                    `}
                </div>
            </div>`;
    }

    plansContainer.insertAdjacentElement('afterend', box);
}

// --- MEUS PEDIDOS (OVERSEERR) ---

const STATUS_STYLES = {
    green:  'bg-green-100 text-green-700 dark:bg-green-500/15 dark:text-green-400 ring-green-600/20',
    blue:   'bg-blue-100 text-blue-700 dark:bg-blue-500/15 dark:text-blue-400 ring-blue-600/20',
    yellow: 'bg-amber-100 text-amber-700 dark:bg-amber-500/15 dark:text-amber-400 ring-amber-600/20',
    teal:   'bg-teal-100 text-teal-700 dark:bg-teal-500/15 dark:text-teal-400 ring-teal-600/20',
    red:    'bg-red-100 text-red-700 dark:bg-red-500/15 dark:text-red-400 ring-red-600/20',
    gray:   'bg-gray-100 text-gray-600 dark:bg-gray-700/40 dark:text-gray-400 ring-gray-500/20',
};

/**
 * Esqueleto de carregamento. Mostrar a "forma" do conteúdo enquanto ele chega
 * transmite progresso muito melhor do que um texto "a carregar...", sobretudo
 * porque estes pedidos dependem de uma API externa e podem demorar.
 */
function renderRequestsSkeleton(n = 3) {
    const container = document.getElementById('requests-container');
    if (!container) return;
    container.innerHTML = Array.from({ length: n }).map(() => `
        <div class="flex gap-4 p-3 rounded-xl bg-gray-50 dark:bg-gray-900/40 animate-pulse">
            <div class="w-14 h-20 rounded-lg bg-gray-200 dark:bg-gray-700 flex-shrink-0"></div>
            <div class="flex-1 py-1 space-y-2">
                <div class="h-4 w-2/3 rounded bg-gray-200 dark:bg-gray-700"></div>
                <div class="h-3 w-1/3 rounded bg-gray-200 dark:bg-gray-700"></div>
                <div class="h-5 w-24 rounded-full bg-gray-200 dark:bg-gray-700 mt-3"></div>
            </div>
        </div>
    `).join('');
}

function renderEmptyRequests(mensagem, icone = '🎬') {
    const container = document.getElementById('requests-container');
    if (!container) return;
    // Sem resultados não faz sentido mostrar "0 de 0 pedidos".
    document.getElementById('requests-count')?.classList.add('hidden');
    container.innerHTML = `
        <div class="text-center py-12 px-4">
            <div class="text-5xl mb-3 opacity-60">${icone}</div>
            <p class="text-sm text-gray-500 dark:text-gray-400">${escapeHTML(mensagem)}</p>
        </div>
    `;
}

function buildRequestCard(req) {
    const badge = STATUS_STYLES[req.status_color] || STATUS_STYLES.gray;
    const isSerie = req.type === 'tv';

    // A data vem em ISO (UTC); mostramos no formato e idioma do utilizador.
    let dataPedido = '';
    if (req.requested_at) {
        try {
            dataPedido = new Date(req.requested_at).toLocaleDateString(
                document.documentElement.lang || undefined,
                { day: '2-digit', month: 'short', year: 'numeric' }
            );
        } catch { dataPedido = ''; }
    }

    const capa = req.poster_url
        ? `<img src="${escapeHTML(req.poster_url)}" alt="" loading="lazy"
                class="w-14 h-20 object-cover rounded-lg shadow-sm bg-gray-200 dark:bg-gray-700"
                data-request-poster>
           <div class="w-14 h-20 rounded-lg bg-gray-200 dark:bg-gray-700 items-center justify-center text-2xl" style="display:none">🎞️</div>`
        : `<div class="w-14 h-20 rounded-lg bg-gray-200 dark:bg-gray-700 flex items-center justify-center text-2xl">${isSerie ? '📺' : '🎬'}</div>`;

    return `
        <div class="group flex gap-4 p-3 rounded-xl border border-gray-200 dark:border-gray-700/60 bg-white dark:bg-gray-900/30 hover:border-purple-300 dark:hover:border-purple-700/60 hover:shadow-sm transition-all">
            <div class="flex-shrink-0 relative">${capa}</div>
            <div class="flex-1 min-w-0 flex flex-col justify-between py-0.5">
                <div>
                    <p class="font-semibold text-gray-900 dark:text-white leading-snug line-clamp-2" title="${escapeHTML(req.title)}">
                        ${escapeHTML(req.title)}
                    </p>
                    <p class="text-xs text-gray-500 dark:text-gray-400 mt-0.5 flex flex-wrap items-center gap-1.5">
                        <span>${isSerie ? '📺' : '🎬'}</span>
                        <span>${escapeHTML(req.year || '----')}</span>
                        ${dataPedido ? `<span class="text-gray-300 dark:text-gray-600">•</span><span>${escapeHTML(state.i18n.requestedOn || 'Pedido a')} ${escapeHTML(dataPedido)}</span>` : ''}
                    </p>
                </div>
                <div class="mt-2">
                    <span class="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold ring-1 ring-inset ${badge}">
                        <span class="w-1.5 h-1.5 rounded-full bg-current"></span>
                        ${escapeHTML(req.status_text)}
                    </span>
                </div>
            </div>
        </div>
    `;
}

async function fetchRequests(append = false) {
    const container = document.getElementById('requests-container');
    if (!container || !state.urls.getAccountRequestsUrl) return;

    const version = ++state.requestVersion;
    if (!append) {
        document.getElementById('requests-count').classList.add('hidden');
        state.requestsSkip = 0;
        renderRequestsSkeleton();
    }

    try {
        const url = `${state.urls.getAccountRequestsUrl}?filter=${encodeURIComponent(state.currentRequestFilter)}&skip=${state.requestsSkip}&limit=20`;
        const data = await sectionData(container, url);

        if (version !== state.requestVersion) return;
        if (data.overseerr_disabled) {
            renderEmptyRequests(state.i18n.overseerrDisabled || 'Módulo de pedidos desativado no servidor.', '🔌');
            return;
        }
        if (!data.success) {
            throw new Error(data.message || state.i18n.loadError);
        }

        const pedidos = data.requests || [];
        const cards = pedidos.map(buildRequestCard).join('');

        if (append) {
            document.getElementById('requests-load-more-wrapper')?.remove();
            container.insertAdjacentHTML('beforeend', cards);
        } else if (pedidos.length === 0) {
            renderEmptyRequests(state.i18n.noRequestsFound || 'Nenhum pedido condiz com este filtro.');
            return;
        } else {
            container.innerHTML = cards;
        }

        state.requestsSkip += pedidos.length;

        // Contador "X de Y pedidos": dá contexto de quantos ainda faltam ver.
        const contador = document.getElementById('requests-count');
        if (contador) {
            const total = data.pagination?.total ?? state.requestsSkip;
            if (total > 0) {
                contador.textContent = (state.i18n.requestsCount || '{shown} de {total} pedido(s)')
                    .replace('{shown}', state.requestsSkip).replace('{total}', total);
                contador.classList.remove('hidden');
            } else {
                contador.classList.add('hidden');
            }
        }

        // Botão "ver mais": só aparece quando há mesmo mais para mostrar.
        if (data.pagination?.has_more) {
            container.insertAdjacentHTML('beforeend', `
                <div id="requests-load-more-wrapper" class="pt-2">
                    <button id="requests-load-more" class="w-full py-2.5 rounded-xl text-sm font-semibold text-purple-600 dark:text-purple-400 border border-dashed border-purple-300 dark:border-purple-700/60 hover:bg-purple-50 dark:hover:bg-purple-900/20 transition-colors">
                        ${escapeHTML(state.i18n.loadMore || 'Ver mais pedidos')}
                    </button>
                </div>
            `);
            document.getElementById('requests-load-more')?.addEventListener('click', (e) => {
                e.target.disabled = true;
                e.target.textContent = state.i18n.loadingRequests || 'Carregando...';
                fetchRequests(true);
            });
        }
    } catch (error) {
        if (version !== state.requestVersion) return;
        const target = append ? document.getElementById('requests-load-more-wrapper') : container;
        offerRetry(target, state.i18n, () => fetchRequests(append), state.i18n.loadError);
    }
}

function initRequestsTab() {
    const filtros = document.getElementById('request-filters');
    if (!filtros) return;

    filtros.addEventListener('click', (e) => {
        const btn = e.target.closest('.filter-btn');
        if (!btn || btn.classList.contains('active')) return;

        filtros.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        state.currentRequestFilter = btn.dataset.filter || 'all';
        fetchRequests(false);
    });
}

const setupPaymentSection = (prices, providers, canDowngrade, credit) => {
    const paymentCard = document.getElementById('payment-card');
    if (!dom.paymentSection || !paymentCard) return;

    if (!prices || Object.keys(prices).length === 0) {
        dom.paymentSection.innerHTML = `<p class="text-gray-500 dark:text-gray-400">${state.i18n.noProvider}</p>`;
        return;
    }

    // Gerar Planos
    let optionsHtml = '<div class="space-y-3">';
    Object.keys(prices).sort((a,b) => parseInt(a) - parseInt(b)).forEach(screens => {
        const priceStr = parseFloat(prices[screens]).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
        const planText = screens === "0" ? state.i18n.defaultPlan : `${screens} ${parseInt(screens) > 1 ? state.i18n.screenPlural : state.i18n.screenSingular}`;

        optionsHtml += `
            <label class="flex items-center flex-wrap gap-2 justify-between p-3 sm:p-4 rounded-xl border-2 border-gray-200 dark:border-gray-700 bg-gray-50/50 dark:bg-gray-800/30 has-[:checked]:border-yellow-500 has-[:checked]:bg-yellow-50/30 dark:has-[:checked]:bg-yellow-900/10 has-[:checked]:ring-1 has-[:checked]:ring-yellow-500 cursor-pointer transition-all hover:border-yellow-400">
                <div class="flex items-center">
                    <input type="radio" name="payment-plan" value="${escapeHTML(screens)}" data-price="${Number(prices[screens])}" class="h-5 w-5 text-yellow-500 focus:ring-yellow-500 border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-700">
                    <span class="ml-3 font-bold text-gray-800 dark:text-gray-200">${escapeHTML(planText)}
                        ${Number(screens) === state.currentScreens ? `<small class="block text-xs text-blue-600 dark:text-blue-300">${state.i18n.currentPlan}</small>` : ''}
                    </span>
                </div>
                <span class="font-black text-lg text-gray-900 dark:text-white">${priceStr}</span>
            </label>
        `;
    });
    optionsHtml += '</div>';
    
    if (!canDowngrade && Object.keys(prices).length > 1) {
        optionsHtml += `<div class="mt-4 p-3 text-sm text-blue-800 bg-blue-50 rounded-lg dark:bg-blue-900/20 dark:text-blue-300 border border-blue-100 dark:border-blue-800/50 flex gap-2 items-start"><span class="text-lg leading-none">ℹ️</span> <span>A troca para um plano com menos telas só fica disponível perto da data de vencimento.</span></div>`;
    }

    // Injetar HTML Final
    dom.paymentSection.innerHTML = `
        ${optionsHtml}
        <div class="mt-6 pt-6 border-t border-gray-100 dark:border-gray-700">
            <label for="couponCodeInput" class="text-sm font-bold text-gray-700 dark:text-gray-300 uppercase tracking-wider">${escapeHTML(state.i18n.couponLabel)}</label>
            <div class="flex gap-2 mt-2">
                <input type="text" id="couponCodeInput" class="min-w-0 w-full p-3 text-sm font-mono uppercase tracking-wider rounded-lg border bg-white border-gray-300 text-gray-900 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white" placeholder="${escapeHTML(state.i18n.couponHint)}">
                <button id="applyCouponBtn" class="btn bg-gray-800 hover:bg-gray-700 dark:bg-gray-600 dark:hover:bg-gray-500 text-white px-6 font-semibold" disabled>${escapeHTML(state.i18n.applyCoupon)}</button>
            </div>
            <div id="coupon-status" role="status" class="text-xs font-medium mt-2 min-h-[20px]"></div>
        </div>
        <button id="initiatePixButton" class="w-full mt-6 btn bg-emerald-700 hover:bg-emerald-800 text-white text-lg py-3 shadow-lg shadow-green-500/30 disabled:opacity-50 disabled:shadow-none transition-all" disabled>${state.i18n.generatePix}</button>
    `;

    const summary = document.getElementById('account-summary');
    summary.hidden = true;
    dom.paymentSection.before(summary);
    bindPaymentEvents(providers || {}, credit);
};

const bindPaymentEvents = (providers, credit = 0) => {
    const { i18n, urls } = state;
    const pix = document.getElementById('initiatePixButton');
    const apply = document.getElementById('applyCouponBtn');
    const input = document.getElementById('couponCodeInput');
    const status = document.getElementById('coupon-status');
    const label = apply.textContent;
    let plan;
    let quote;
    let coupon;
    let version = 0;
    const generation = state.planVersion;
    let waiting = false;
    const prorata = () => Boolean(quote && document.getElementById('proration-toggle')?.checked !== false);
    const total = () => coupon?.price ?? (prorata()
        ? (quote.is_free ? 0 : Number(quote.amount))
        : Math.max(0, cents(plan.dataset.price) - cents(credit)) / 100);

    // O botão e o pedido usam a mesma escolha, inclusive após editar o cupom.
    function renderPrice() {
        const amount = total();
        const applied = coupon?.credit ?? (prorata() ? 0 : Math.min(credit, Number(plan.dataset.price)));
        const summary = document.getElementById('account-summary');
        pix.before(summary);
        summary.hidden = false;
        paymentSummary(cents(prorata() ? quote.amount : plan.dataset.price), cents(amount), cents(applied));
        const free = amount === 0;
        const text = prorata() ? i18n.upgradeButton : i18n.generatePixForPrice;
        pix.textContent = free ? (prorata() ? i18n.upgradeFreeButton : i18n.activateFreeSubscription)
            : text.replace('{price}', amount.toFixed(2).replace('.', ','));
        const unavailable = !free && !Object.values(providers).some(Boolean);
        if (unavailable) pix.textContent = i18n.noProvider;
        pix.disabled = unavailable || !Number.isFinite(amount);
        apply.disabled = !input.value.trim() || Boolean(prorata() && quote.is_free);
        apply.textContent = coupon ? i18n.removeCoupon : label;
    }

    function invalidateCoupon() {
        version++;
        coupon = null;
        status.textContent = '';
        if (plan && !waiting) renderPrice();
    }
    input.addEventListener('input', invalidateCoupon);
    input.addEventListener('keydown', event => {
        if (event.key === 'Enter') apply.click();
    });

    async function choose(radio) {
        plan = radio;
        const request = ++version;
        coupon = quote = null;
        status.textContent = input.value = '';
        document.getElementById('account-summary').hidden = true;
        renderProrationBox(null);
        waiting = false;
        input.disabled = false;
        apply.textContent = label;
        const screens = Number(radio.value);
        if (!urls.upgradeQuoteUrl || screens <= state.currentScreens) return renderPrice();
        waiting = input.disabled = pix.disabled = apply.disabled = true;
        pix.textContent = i18n.checkingPrice;
        try {
            const result = await sectionData(status, urls.upgradeQuoteUrl, 'POST', { screens });
            if (request !== version || generation !== state.planVersion) return;
            if (!result?.success) throw new Error(result?.message || i18n.loadError);
            if (result.eligible) {
                quote = result;
                renderProrationBox(quote);
                document.getElementById('proration-toggle')?.addEventListener('change', invalidateCoupon);
            }
        } catch (error) {
            if (request !== version || generation !== state.planVersion) return;
            if (state.requiresProrationForUpgrade) {
                pix.textContent = i18n.generatePix;
                offerRetry(status, i18n, () => choose(radio), error.status ? error.message : i18n.loadError);
                return;
            }
            status.textContent = i18n.fullPlanOnly;
        }
        waiting = input.disabled = false;
        renderPrice();
    }

    dom.paymentSection.querySelectorAll('input[name="payment-plan"]').forEach(radio => {
        radio.addEventListener('change', () => choose(radio));
    });

    apply.addEventListener('click', async () => {
        const code = input.value.trim().toUpperCase();
        if (!code || !plan || waiting) return;
        if (coupon) {
            input.value = '';
            invalidateCoupon();
            input.focus();
            return;
        }
        const request = ++version;
        apply.disabled = pix.disabled = true;
        apply.textContent = '…';
        coupon = null;
        try {
            const result = await sectionData(status, urls.validateCouponUrl, 'POST', {
                code, screens: plan.value, proration: prorata(), include_credit: true
            });
            if (request !== version || generation !== state.planVersion) return;
            if (!result?.success) throw new Error(result?.message || i18n.error);
            coupon = { code, price: Number(result.discounted_price), credit: Number(result.referral_credit_applied || 0) };
            status.innerHTML = `<span class="text-green-700 dark:text-green-400">${escapeHTML(result.message)}</span>`;
        } catch (error) {
            if (request === version && generation === state.planVersion) {
                const message = error.status && error.status < 500 ? error.message : i18n.loadError;
                status.innerHTML = `<span class="text-red-600 dark:text-red-400">${escapeHTML(message)}</span>`;
            }
        } finally {
            if (request === version && generation === state.planVersion) renderPrice();
        }
    });

    pix.addEventListener('click', () => {
        if (!plan || waiting || pix.disabled) return;
        handlePixGenerationRequest({
            screens: plan.value, coupon_code: coupon?.code || null, proration: prorata(),
            expected_cents: cents(total())
        }, providers, total() === 0);
    });
};

const handlePixGenerationRequest = (payload, providers, isFree) => {
    if (isFree) executePixGeneration(payload);
    else chooseProvider(providers, state.i18n, provider => executePixGeneration({ ...payload, provider }));
};

function showPix(result) {
    state.paymentActive = true;
    document.getElementById('renew-label').textContent = state.i18n.track;
    dom.paymentSection.hidden = true;
    openPix(result, state.urls.paymentStatusUrl, finishPayment, loadPlans);
}

function finishPayment(result) {
    state.paymentActive = false;
    dom.paymentSection.hidden = true;
    dom.pixDisplay.classList.add('hidden');
    const panel = document.getElementById('payment-result');
    panel.hidden = false;
    document.getElementById('result-title').textContent = result.resume_invite
        ? state.i18n.invitePending : result.message || state.i18n.paymentConfirmed;
    state.receipt = result;
    const { pending } = accessProgress(result, finishPayment);
    const plex = document.getElementById('reactivate-plex-login-btn');
    if (plex) plex.hidden = !result.invite_link;
    document.getElementById('back-to-plans').hidden = pending;
    const invite = document.getElementById('account-invite');
    invite.hidden = !/^https:\/\/([a-z0-9-]+\.)*plex\.tv\//i.test(result.invite_link);
    if (!invite.hidden) invite.href = result.invite_link;
    document.getElementById('back-to-plans').onclick = loadPlans;
    panel.focus();
    if (result.resume_invite) return;
    refreshAccount().catch(() => showToast(state.i18n.loadError, 'error'));
    loadReferralCard();
    loadPayments(state);
}

function loadPlans() {
    state.planVersion = (state.planVersion || 0) + 1;
    document.getElementById('providerChoiceModal').close();
    state.paymentActive = false;
    document.getElementById('payment-result').hidden = true;
    const summary = document.getElementById('account-summary');
    summary.hidden = true;
    dom.paymentSection.before(summary);
    dom.paymentSection.hidden = false;
    loadSection(dom.paymentSection, state.urls.getPaymentOptionsUrl, state.i18n, options => {
        if (options.reactivation) return finishPayment({ ...options.reactivation, resume_invite: true });
        if (options.pending) {
            state.paymentActive = true;
            dom.paymentSection.hidden = true;
            return pendingCard(options.pending, showPix);
        }
        state.quoteRevision = options.quote_revision;
        state.requiresProrationForUpgrade = !!options.requires_proration_for_upgrade;
        setupPaymentSection(options.prices, options.providers, options.can_downgrade, options.available_credit);
    });
}

const executePixGeneration = async (payload) => {
    const btn = document.getElementById('initiatePixButton');
    if (btn.disabled) return;
    const originalText = btn.textContent;
    const controls = [...dom.paymentSection.querySelectorAll('input:enabled,button:enabled')];
    controls.forEach(control => { control.disabled = true; });
    btn.textContent = state.i18n.wait;
    state.charging = true;
    const control = new AbortController();
    const timeout = setTimeout(() => control.abort(), 45000);
    const notice = document.getElementById('payment-notice');
    notice.textContent = '';
    try {
        const result = await fetchAPI(state.urls.createChargeUrl, 'POST',
            { ...payload, quote_revision: state.quoteRevision }, control.signal,
            { 'Idempotency-Key': operationKey() });
        if (result && result.success) {
            if (result.free_renewal || result.free_upgrade) finishPayment(result);
            else showPix({ value: payload.expected_cents / 100, screens: payload.screens, ...result });
        } else {
            notice.textContent = result?.message || state.i18n.loadError;
            controls.forEach(control => { control.disabled = false; });
            btn.textContent = originalText;
        }
    } catch (error) {
        if (error.pending) {
            state.paymentActive = true;
            dom.paymentSection.hidden = true;
            return pendingCard(error.pending, showPix);
        }
        if (['subscription_changed', 'reservation_changed'].includes(error.code)) {
            notice.textContent = error.message;
            refreshAccount().catch(() => showToast(state.i18n.loadError, 'error'));
            loadPlans();
            return;
        }
        if (error.priceChanged || !error.status || error.status >= 500) {
            notice.textContent = error.priceChanged ? state.i18n.priceChanged : state.i18n.checkCharge;
            loadPlans();
            loadReferralCard();
            return;
        }
        notice.textContent = error.message;
        controls.forEach(control => { control.disabled = false; });
        btn.textContent = originalText;
    } finally {
        clearTimeout(timeout);
        state.charging = false;
    }
};

// ==========================================
// FORMULÁRIO DE CONTACTOS
// ==========================================

// 📌 A lista de países, a separação do DDI e a junção dos dois campos vivem
// no `utils.js`: a página de convite pede o mesmo telefone no fim do resgate,
// e duas cópias da mesma regra divergem no primeiro ajuste — foi o que
// aconteceu às três do `formatDateTime` e às quatro do escapador.

const initContactForm = (details) => {
    if (!document.getElementById('contact-details-form')) return;

    // O padrão é o das Configurações de WhatsApp (`WHATSAPP_DEFAULT_COUNTRY_CODE`),
    // que é o mesmo que o envio usa — duas respostas diferentes para "de que país
    // é este número" no mesmo painel seria pedir outro bug como este.
    const ddiPadrao = soDigitos(state.config.defaultCountryCode) || '55';
    const countries = paisesComOPadrao(ddiPadrao);

    const select = document.getElementById('countryCode');
    select.innerHTML = countries.map(
        c => `<option value="${c.code}">${escapeHTML(c.name)} (+${c.code})</option>`
    ).join('');

    const phoneInput = document.getElementById('profilePhone');
    const codigosConhecidos = countries.map(c => c.code);

    if (details) {
        document.getElementById('profileName').value = details.name || '';
        document.getElementById('profileDiscord').value = details.discord_user_id || '';

        const separado = separarCodigoDoPais(details.phone_number, codigosConhecidos, ddiPadrao);
        select.value = separado.codigo;
        phoneInput.value = separado.numero;
    }

    const form = document.getElementById('contact-details-form');
    const btn = document.getElementById('saveContactDetails');
    const resultText = document.getElementById('contact-result');
    const fields = [...form.querySelectorAll('input:not([type=hidden]), select')].filter(
        field => !field.readOnly && !field.closest('#contact-details-form .hidden')
    );
    const original = new Map(fields.map(field => [field, field.value]));
    const dirty = field => original.get(field) !== field.value;
    const sync = () => {
        btn.disabled = !fields.some(dirty);
        resultText.textContent = btn.disabled ? '' : state.i18n.unsaved;
    };
    form.addEventListener('input', sync);
    form.addEventListener('change', sync);
    form.addEventListener('keydown', e => {
        if (e.key === 'Enter' && e.target.tagName === 'INPUT' && !e.isComposing) btn.click();
    });
    btn.addEventListener('click', async () => {
        const payload = {};
        const names = { profileName: 'name', profileDiscord: 'discord_user_id' };
        for (const field of fields.filter(dirty)) {
            if (names[field.id]) payload[names[field.id]] = field.value.trim();
        }
        const phoneChanged = fields.includes(phoneInput) && (dirty(select) || dirty(phoneInput));
        const { nacional, completo } = juntarTelefone(select.value, phoneInput.value, ddiPadrao);
        if (phoneChanged) payload.phone_number = completo;
        const origText = btn.textContent;
        btn.disabled = true;
        fields.forEach(field => { field.disabled = true; });
        btn.textContent = state.i18n.saving;
        try {
            const result = await fetchAPI(state.urls.updateAccountProfileUrl, 'POST', payload);
            if (!result.success) throw new Error(result.message || state.i18n.error);
            if (phoneChanged) phoneInput.value = nacional;
            fields.forEach(field => {
                if (names[field.id] in payload) field.value = payload[names[field.id]];
                original.set(field, field.value);
            });
            resultText.textContent = result.message || state.i18n.saved;
            showToast(resultText.textContent, 'success');
        } catch (error) {
            resultText.textContent = error.message;
            showToast(error.message, 'error');
        } finally {
            fields.forEach(field => { field.disabled = false; });
            btn.disabled = !fields.some(dirty);
            btn.textContent = origText;
        }
    });
};

// ==========================================
// HISTÓRICO E TABS DE NAVEGAÇÃO
// ==========================================

const initTabs = () => {
    if (!state.currentUser.is_admin && state.currentUser.profile_details?.overseerr_access) {
        dom.tabContainer.querySelector('[data-tab="requests"]')?.classList.remove('hidden');
    }
    const tabs = [...dom.tabContainer.querySelectorAll('.tab-button:not(.hidden)')];
    const loaded = new Set();
    state.invalidatePlans = () => {
        if (state.paymentActive || state.charging || !loaded.has('payment') ||
            !document.getElementById('payment-result').hidden) return;
        state.planVersion++;
        if (document.getElementById('tab-payment').classList.contains('active')) loadPlans();
        else loaded.delete('payment');
    };
    const activate = (tab, updateUrl = true) => {
        const key = tab.dataset.tab;
        for (const button of tabs) {
            const selected = button === tab;
            button.classList.toggle('active', selected);
            button.setAttribute('aria-selected', String(selected));
            button.tabIndex = selected ? 0 : -1;
            document.getElementById(button.getAttribute('aria-controls')).classList.toggle('active', selected);
        }
        if (dom.tabContainer.scrollWidth > dom.tabContainer.clientWidth) {
            dom.tabContainer.scrollLeft = tab.offsetLeft - dom.tabContainer.offsetLeft -
                (dom.tabContainer.clientWidth - tab.offsetWidth) / 2;
        }
        if (updateUrl) history.replaceState(history.state, '', '#' + key);
        if (loaded.has(key)) return;
        loaded.add(key);
        if (key === 'security') loadDevices(state);
        if (key === 'history') initWatchHistory(state);
        if (key === 'requests') fetchRequests();
        if (key === 'payment') {
            loadPayments(state);
            loadPlans();
        }
    };
    const fromUrl = () => activate(tabs.find(t => t.dataset.tab === location.hash.slice(1)) || tabs[0], false);
    window.addEventListener('hashchange', fromUrl);
    tabs.forEach((tab, index) => {
        tab.onclick = () => activate(tab);
        tab.onkeydown = event => {
            const target = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: tabs.length - 1 }[event.key];
            if (!Number.isInteger(target)) return;
            event.preventDefault();
            const next = tabs[(target + tabs.length) % tabs.length];
            next.focus();
            activate(next);
        };
    });
    document.getElementById('account-renew')?.addEventListener('click', () => {
        const tab = tabs.find(t => t.dataset.tab === 'payment');
        activate(tab);
        tab.focus({ preventScroll: true });
        dom.tabContainer.scrollIntoView({ block: 'start' });
    });
    fromUrl();
};

/**
 * Alterar a palavra-passe a partir da "Minha Conta".
 *
 * ⚠️ Não há duas palavras-passe: a que aqui se grava é a do próprio servidor de
 * média — a mesma que abre a aplicação dele E este painel. O painel não guarda
 * nenhuma, em sítio nenhum.
 *
 * O formulário só existe onde as contas são locais (ver o `{% if %}` no
 * template), por isso tudo aqui começa com um `?.` — num painel Plex não há
 * nada a ligar.
 */
const initPasswordChange = () => {
    const form = document.getElementById('change-password-form');
    if (!form) return;

    const botao = document.getElementById('change-password-submit');
    const textoBotao = document.getElementById('change-password-text');
    const spinner = document.getElementById('change-password-spinner');
    const resultado = document.getElementById('change-password-result');

    const mostrar = (mensagem, sucesso) => {
        resultado.textContent = mensagem;
        resultado.classList.toggle('text-green-500', !!sucesso);
        resultado.classList.toggle('text-red-500', !sucesso);
    };

    form.addEventListener('submit', async (evento) => {
        evento.preventDefault();

        const atual = document.getElementById('current-password').value;
        const nova = document.getElementById('new-password').value;
        const confirmacao = document.getElementById('confirm-password').value;

        if (!atual || !nova || !confirmacao) {
            mostrar(state.i18n.passwordRequired, false);
            return;
        }
        // Verificar aqui poupa uma viagem — e, sobretudo, poupa à pessoa gravar
        // uma palavra-passe que escreveu mal nos dois campos de uma vez só.
        if (nova.length < 6) {
            mostrar(state.i18n.passwordTooShort, false);
            return;
        }
        if (nova !== confirmacao) {
            mostrar(state.i18n.passwordMismatch, false);
            return;
        }

        botao.disabled = true;
        spinner?.classList.remove('hidden');
        if (textoBotao) textoBotao.textContent = state.i18n.passwordSaving;
        mostrar('', true);

        try {
            const resposta = await fetch(state.urls.changePasswordUrl, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ current_password: atual, new_password: nova }),
            });
            const dados = await resposta.json();

            mostrar(dados.message || '', dados.success);
            if (dados.success) {
                showToast(dados.message, 'success');
                form.reset();
            }
        } catch (e) {
            mostrar(state.i18n.error || 'Erro', false);
        } finally {
            spinner?.classList.add('hidden');
            botao.disabled = false;
            if (textoBotao) textoBotao.textContent = state.i18n.passwordSave;
        }
    });

    // Ver o que se escreveu, como no login e no convite.
    const alternar = document.getElementById('toggle-new-password');
    alternar?.addEventListener('click', () => {
        const campo = document.getElementById('new-password');
        const visivel = campo.type === 'text';

        campo.type = visivel ? 'password' : 'text';
        document.getElementById('new-icon-eye')?.classList.toggle('hidden', !visivel);
        document.getElementById('new-icon-eye-off')?.classList.toggle('hidden', visivel);
        alternar.setAttribute('aria-pressed', String(!visivel));
        alternar.setAttribute('aria-label', visivel ? state.i18n.showPassword : state.i18n.hidePassword);
        campo.focus();
    });
};

const initGlobalEventListeners = () => {
    bindPlexPopup({
        button: document.getElementById('reactivate-plex-login-btn'), urls: state.urls, i18n: state.i18n,
        onError(message) { document.getElementById('plex-error').textContent = message; },
        async onSuccess(data) {
            const result = await fetchAPI(state.urls.finalizeReactivation, 'POST', { account: true, plex_token: data.token });
            if (!result?.success) throw new Error(state.i18n.authCheckError);
            finishPayment({ ...state.receipt, invite_link: null, resume_invite: false, ...result });
        }
    });
    // Toggle de Privacidade (Leaderboard)
    dom.privacyToggle?.addEventListener('change', async (e) => {
        const isHidden = e.target.checked;
        dom.privacyToggle.disabled = true;
        try {
            const result = await fetchAPI(state.urls.updatePrivacyUrl, 'POST', { hide: isHidden });
            if (!result.success) throw new Error(result.message || state.i18n.error);
            showToast(result.message || state.i18n.saved, 'success');
        } catch (error) {
            showToast(error.message, 'error');
            e.target.checked = !isHidden; // Reverte visualmente
        } finally {
            dom.privacyToggle.disabled = false;
        }
    });
};

// ==========================================
// INICIALIZAÇÃO PRINCIPAL (ORQUESTRADOR)
// ==========================================

let accountRevision = 0;
async function refreshAccount() {
    const version = ++accountRevision;
    state.profileRequest?.abort();
    const controller = new AbortController();
    state.profileRequest = controller;
    const timeout = setTimeout(()=>controller.abort(),15000);
    try {
        const data = await fetchAPI(state.urls.getAccountDetailsUrl,'GET',null,controller.signal);
        if (version !== accountRevision) return;
        if (!data?.success) throw new Error(data?.message || state.i18n.loadError);
        state.currentUser = data;
        const expiration = data.expiration_info || {};
        if (!data.is_admin) renderStatusBanner(data, expiration);
        if (dom.accountContent.style.display !== 'none') renderProfileBaseInfo(data, expiration);
        return data;
    } finally {
        clearTimeout(timeout);
    }
}

document.addEventListener('DOMContentLoaded', async () => {
    initializeConfigAndDOM();
    for (const summary of document.querySelectorAll('#main-account-content summary[aria-controls]')) {
        const detail = summary.parentElement;
        const sync = () => summary.setAttribute('aria-expanded', String(detail.open));
        detail.addEventListener('toggle', sync);
        sync();
    }
    try {
        let initializing = true, requested = false;
        let refreshTimer;
        const afterRedemption = () => {
            clearTimeout(refreshTimer);
            refreshTimer = setTimeout(async () => {
                try {
                    if (await refreshAccount()) {
                        state.invalidatePlans?.();
                        loadReferralCard();
                    }
                } catch (error) {
                    if (error.name !== 'AbortError') showToast(state.i18n.loadError, 'error');
                }
            }, 80);
        };
        document.addEventListener('xp:account',()=>{
            if (initializing) requested = true;
            else afterRedemption();
        });
        const data = await refreshAccount();
        state.initialized = true;
        initializing = false;
        if (requested) {
            afterRedemption();
        }
        if (dom.accountContent.style.display !== 'none') {
            if (!data.is_admin) {
                loadReferralCard();
                initContactForm(data.profile_details);
                initRequestsTab();
            }
            dom.container.classList.remove('hidden');
            initTabs();
            initGlobalEventListeners();
            initPasswordChange();
        }

        // Reveal Interface
        if (dom.loadingIndicator) dom.loadingIndicator.style.display = 'none';
        if (dom.container) dom.container.classList.remove('hidden');

    } catch (error) {
        if (dom.loadingIndicator) dom.loadingIndicator.style.display = 'none';
        if (dom.errorMessage) dom.errorMessage.textContent = error.message;
        if (dom.errorContainer) dom.errorContainer.classList.remove('hidden');
        showToast(error.message, 'error');
    }
});

iniciarTelegram(document.querySelector("[data-telegram]"));
