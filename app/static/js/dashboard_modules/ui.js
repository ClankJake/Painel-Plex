// Funções para renderizar e atualizar elementos do DOM
import { dom, state } from './config.js';
import { getChartColors, formatCurrency, escapeHtml } from './formatters.js';
import { getUsersForSelection } from './api.js';
import { focarDialogo, selecionados } from './campanhas.js';

// ==========================================
// CONSTANTES E ÍCONES SVG
// ==========================================

const ICONS = {
    activeStreams: '<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z" /></svg>',
    totalUsers: '<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0zm6 3a2 2 0 11-4 0 2 2 0 014 0zM7 10a2 2 0 11-4 0 2 2 0 014 0z" /></svg>',
    revenue: '<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8c-1.657 0-3 .895-3 2s1.343 2 3 2 3 .895 3 2-1.343 2-3 2m0-8c1.11 0 2.08.402 2.599 1M12 8V7m0 1v.01" /></svg>',
    renewals: '<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" /></svg>',
    search: '<svg class="h-4 w-4 text-gray-400" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M8 4a4 4 0 100 8 4 4 0 000-8zM2 8a6 6 0 1110.89 3.476l4.817 4.817a1 1 0 01-1.414 1.414l-4.816-4.816A6 6 0 012 8z" clip-rule="evenodd" /></svg>',
};

// ==========================================
// CARDS DE RESUMO (DASHBOARD)
// ==========================================

function _createSummaryCard(id, icon, label, value, colorClass) {
    return `
        <div id="${id}" class="p-4 rounded-xl flex items-center gap-4 ${colorClass} text-white shadow-lg">
            <div class="p-3 bg-white/20 rounded-lg">${icon}</div>
            <div class="min-w-0">
                <p class="text-sm font-medium opacity-80">${label}</p>
                <p data-card-value class="text-2xl font-bold truncate">${value}</p>
            </div>
        </div>
    `;
}

/**
 * Devolve os quatro cartões na ordem em que são desenhados.
 */
function _summaryCardValues(summary) {
    const { i18n } = state;
    return [
        { id: 'active-streams-card', icon: ICONS.activeStreams, label: i18n.activeStreams, value: state.streamCount ?? summary.active_streams ?? "—", color: 'bg-blue-500' },
        { id: 'total-users-card', icon: ICONS.totalUsers, label: i18n.totalUsers, value: summary.total_users, color: 'bg-purple-500' },
        { id: 'monthly-revenue-card', icon: ICONS.revenue, label: i18n.monthlyRevenue, value: formatCurrency(summary.monthly_revenue), color: 'bg-green-500' },
        { id: 'upcoming-renewals-card', icon: ICONS.renewals, label: i18n.upcomingRenewals, value: summary.upcoming_renewals, color: 'bg-yellow-500' }
    ];
}

export function renderSummaryCards(summary) {
    if (!dom.summaryCardsContainer || !summary) return;

    const cards = _summaryCardValues(summary);

    // Esta função é chamada pelo tempo real sempre que o servidor manda um
    // resumo novo. Refazer o innerHTML de todos os cartões de cada vez destruía
    // e recriava os nós do DOM (e cortava qualquer seleção de texto ou
    // transição em curso) só para mudar quatro números: quando os cartões já
    // existem, escreve-se apenas o valor que mudou.
    const existing = cards.map(card => document.getElementById(card.id)?.querySelector('[data-card-value]'));

    if (existing.every(Boolean)) {
        cards.forEach((card, i) => {
            const text = String(card.value);
            if (existing[i].textContent !== text) existing[i].textContent = text;
        });
        return;
    }

    dom.summaryCardsContainer.innerHTML = cards
        .map(card => _createSummaryCard(card.id, card.icon, card.label, card.value, card.color))
        .join('');
}

/**
 * Esqueleto dos cartões de resumo, mostrado enquanto o pedido não chega. Mantém
 * a altura final da grelha para a página não "saltar" quando os dados entram.
 */
export function renderSummaryCardsSkeleton() {
    if (!dom.summaryCardsContainer || dom.summaryCardsContainer.children.length) return;

    dom.summaryCardsContainer.innerHTML = Array.from({ length: 4 }, () => `
        <div class="p-4 rounded-xl flex items-center gap-4 bg-gray-200 dark:bg-gray-800 animate-pulse">
            <div class="p-3 rounded-lg bg-gray-300 dark:bg-gray-700 w-12 h-12"></div>
            <div class="space-y-2 flex-1">
                <div class="h-3 w-24 rounded bg-gray-300 dark:bg-gray-700"></div>
                <div class="h-6 w-16 rounded bg-gray-300 dark:bg-gray-700"></div>
            </div>
        </div>
    `).join('');
}

// ==========================================
// GRÁFICOS (CHART.JS)
// ==========================================

// Se o ResizeObserver disparar no último quadro da animação, o Chart.js pode
// adiar o resize até um desenho que não acontece. Confira o pai ao terminar.
function ajustarGrafico({ chart }) {
    const largura = chart.canvas?.parentElement?.clientWidth;
    if (chart.attached && largura && Math.abs(chart.width - largura) > 1) {
        chart.resize();
    }
}

export function renderCharts(summary) {
    const colors = getChartColors();
    const { i18n } = state;

    if (dom.revenueCanvas) {
        const dailyData = summary.daily_revenue || {};
        const daysInMonth = new Date(new Date().getFullYear(), new Date().getMonth() + 1, 0).getDate();
        const labels = Array.from({ length: daysInMonth }, (_, i) => i + 1);
        const data = labels.map(day => dailyData[day] || 0);

        if (state.monthlyRevenueChart) {
            state.monthlyRevenueChart.data.labels = labels;
            state.monthlyRevenueChart.data.datasets[0].data = data;
            state.monthlyRevenueChart.update('none'); 
        } else {
             state.monthlyRevenueChart = new Chart(dom.revenueCanvas.getContext('2d'), {
                type: 'bar',
                data: {
                    labels: labels,
                    datasets: [{
                        label: i18n.revenueLabel, data: data,
                        backgroundColor: colors.barColor, borderColor: colors.barBorderColor,
                        borderWidth: 1, borderRadius: 4,
                    }]
                },
                options: {
                    responsive: true, maintainAspectRatio: false,
                    animation: { onComplete: ajustarGrafico },
                    plugins: { legend: { display: false } },
                    scales: {
                        y: { beginAtZero: true, ticks: { color: colors.textColor, callback: val => formatCurrency(val) }, grid: { color: colors.gridColor } },
                        x: { ticks: { color: colors.textColor }, grid: { display: false } }
                    }
                }
            });
        }
    }

    if (dom.userStatusCanvas) {
        const data = [summary.active_users, summary.blocked_users];
        if (state.userStatusChart) {
            state.userStatusChart.data.datasets[0].data = data;
            state.userStatusChart.update('none'); 
        } else {
             state.userStatusChart = new Chart(dom.userStatusCanvas.getContext('2d'), {
                type: 'doughnut',
                data: {
                    labels: [i18n.activeUsersLabel, i18n.blockedUsersLabel],
                    datasets: [{
                        data: data, backgroundColor: colors.doughnutColors,
                        borderColor: colors.tooltipBg, borderWidth: 4,
                    }]
                },
                options: {
                    responsive: true, maintainAspectRatio: false,
                    animation: { onComplete: ajustarGrafico },
                    plugins: { legend: { position: 'bottom', labels: { color: colors.textColor, font: { size: 14 } } } }
                }
            });
        }
    }
}

// ==========================================
// MODAL DE SELEÇÃO DE UTILIZADORES (BULK)
// ==========================================

export function updateSpecificUserLabel(count) {
    const { i18n } = state;
    const countSpan = document.getElementById('target-specific-count');
    if (countSpan) countSpan.textContent = (count > 0) ? ` (${count} ${i18n.selected})` : '';
}

function _getModalHtmlParts(i18n) {
    const searchId = 'bulk-notify-search-input';
    const listId = 'bulk-notify-selection-list';
    
    const body = `
        <div class="relative mb-3">
            <input type="search" aria-label="${i18n.searchUsers}" id="${searchId}" placeholder="${i18n.searchUsers}" class="w-full p-2 pl-8 text-sm rounded-lg border bg-gray-50 border-gray-300 text-gray-900 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-700 dark:border-gray-600 dark:text-white">
            <div class="absolute inset-y-0 left-0 pl-2 flex items-center pointer-events-none">${ICONS.search}</div>
        </div>
        <div id="${listId}" class="overflow-y-auto bg-gray-100 dark:bg-gray-900/50 p-2 rounded-lg border border-gray-300 dark:border-gray-600 max-h-[40vh]">
            <p class="text-gray-400 text-sm p-2">${i18n.loadingUsers}</p>
        </div>
        <div class="flex flex-wrap gap-2 justify-between items-center text-xs mt-2 px-1">
            <button type="button" id="bulk-notify-select-all" class="text-blue-500 hover:underline">${i18n.selectAll}</button>
            <span aria-live="polite" id="bulk-notify-selected-count">0 ${i18n.selected}</span>
            <button type="button" id="bulk-notify-deselect-all" class="text-blue-500 hover:underline">${i18n.deselectAll}</button>
        </div>
    `;
    const footer = `
        <button id="bulk-notify-confirm" class="btn bg-yellow-500 text-white">${i18n.confirmSelection}</button>
        <button id="bulk-notify-cancel" class="btn bg-gray-200 dark:bg-gray-600">${i18n.cancel}</button>
    `;
    return { body, footer };
}

export function openUserSelectionModal() {
    const { i18n } = state;
    const modal = dom.userSelectionModal;
    if (!modal) return;

    const modalBody = modal.querySelector('.modal-body');
    const modalFooter = modal.querySelector('.modal-footer');
    if (!modalBody || !modalFooter) return;

    const parts = _getModalHtmlParts(i18n);
    modal.querySelector('.modal-title').textContent = i18n.selectUsers;
    modalBody.innerHTML = parts.body;
    modalFooter.innerHTML = parts.footer;

    const tempSelectedIds = new Set(state.selectedUserIds);
    
    const $ = id => modal.querySelector(`#${id}`);
    const userList = $('bulk-notify-selection-list');
    const countSpan = $('bulk-notify-selected-count');

    const updateModalCount = () => countSpan && (countSpan.textContent = `${tempSelectedIds.size} ${i18n.selected}`);

    const renderUserList = (users) => {
        if (!userList) return;
        if (users.length === 0) {
            userList.innerHTML = `<p class="text-gray-400 text-sm p-2">${i18n.noUsersToSelect}</p>`;
            return;
        }
        userList.innerHTML = users.map(user => `
            <label class="flex items-center p-2 rounded cursor-pointer gap-2 hover:bg-gray-200 dark:hover:bg-gray-700">
                <input type="checkbox" value="${escapeHtml(user.id)}" class="h-4 w-4 rounded border-gray-300 text-yellow-600 focus:ring-yellow-500" ${tempSelectedIds.has(user.id) ? 'checked' : ''}>
                <span class="text-sm text-gray-700 dark:text-gray-300 break-all">${escapeHtml(user.username)}</span>
            </label>
        `).join('');
        updateModalCount();
    };

    // Fechar a lista não pode trocar a seleção específica por todos os ativos.
    const closeModal = () => modal.classList.add('hidden');

    $('bulk-notify-confirm').onclick = () => {
        state.selectedUserIds = tempSelectedIds;
        updateSpecificUserLabel(state.selectedUserIds.size);
        closeModal();
    };
    
    $('bulk-notify-cancel').onclick = closeModal;
    modal.querySelector('.modal-close').onclick = closeModal;

    getUsersForSelection(selecionados()).then(allUsers => {
        if (!userList.isConnected) return;
        renderUserList(allUsers);
        updateModalCount();
        
        $('bulk-notify-search-input')?.addEventListener('input', (e) => {
            const term = e.target.value.toLowerCase();
            renderUserList(allUsers.filter(u => u.username.toLowerCase().includes(term) || (u.email && u.email.toLowerCase().includes(term))));
        });

        $('bulk-notify-select-all')?.addEventListener('click', () => {
            userList.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = true; tempSelectedIds.add(cb.value); });
            updateModalCount();
        });

        $('bulk-notify-deselect-all')?.addEventListener('click', () => {
            userList.querySelectorAll('input[type="checkbox"]').forEach(cb => { cb.checked = false; tempSelectedIds.delete(cb.value); });
            updateModalCount();
        });
        
    }).catch(err => userList && (userList.innerHTML = `<p class="text-red-400 text-sm p-2">${escapeHtml(err.message)}</p>`));

    userList?.addEventListener('change', (e) => {
        if (e.target.type === 'checkbox') {
            const id = e.target.value;
            e.target.checked ? tempSelectedIds.add(id) : tempSelectedIds.delete(id);
            updateModalCount();
        }
    });

    modal.classList.remove('hidden');
    focarDialogo(modal, closeModal);
}
