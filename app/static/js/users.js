// app/static/js/users.js

/**
 * Ponto de Entrada Principal para a Página de Usuários
 * * Este ficheiro orquestra a inicialização da página. Ele importa os módulos
 * necessários, configura os manipuladores de eventos para os elementos estáticos
 * da página (como a barra de pesquisa e os botões principais) e inicia o
 * carregamento inicial dos dados.
 */

import * as dom from './users_modules/dom.js';
import * as state from './users_modules/state.js';
import * as ui from './users_modules/ui.js';
import { showToast } from './utils.js';

// Intervalo entre verificações automáticas de convites (ms).
const INVITE_POLL_INTERVAL_MS = 10000;

// Tempo de espera antes de filtrar a grelha enquanto se escreve (ms). Sem isto,
// cada tecla reconstruía todos os cartões — bem visível em servidores grandes.
const SEARCH_DEBOUNCE_MS = 200;

document.addEventListener('DOMContentLoaded', () => {

    let searchDebounceId;
    function applyFilters() {
        clearTimeout(searchDebounceId);
        state.setViewState({
            searchTerm: dom.searchInput.value,
            expiry: dom.expiryFilter.value,
            sortBy: dom.sortSelect.value
        });
        ui.renderUserGrid();
    }

    /**
     * Mantém os atributos ARIA das abas em sincronia com o estado visual, para
     * que um leitor de ecrã anuncie qual o filtro selecionado.
     */
    function markActiveTab(activeButton) {
        if (!dom.userTabs) return;
        dom.userTabs.querySelectorAll('.user-tab').forEach(tab => {
            const isActive = tab === activeButton;
            tab.classList.toggle('active', isActive);
            tab.setAttribute('aria-selected', String(isActive));
            tab.tabIndex = isActive ? 0 : -1;
            tab.id = `users-tab-${tab.dataset.filter}`;
            tab.setAttribute('aria-controls', 'userGrid');
            if (isActive) dom.userGrid.setAttribute('aria-labelledby', tab.id);
        });
    }

    /**
     * Inicializa todos os manipuladores de eventos para os elementos estáticos da página.
     */
    function initializeEventListeners() {
        if (dom.createInviteButton) {
            dom.createInviteButton.addEventListener('click', ui.showCreateInviteModal);
        }
        if (dom.refreshButton) {
            dom.refreshButton.addEventListener('click', () => ui.loadStatus(true));
        }
        if (dom.bulkActionsButton) {
            dom.bulkActionsButton.addEventListener('click', ui.showBulkActionsModal);
        }
        dom.retryUsers.addEventListener('click', () => ui.loadStatus(true));
        dom.searchInput.addEventListener('input', () => {
            clearTimeout(searchDebounceId);
            searchDebounceId = setTimeout(applyFilters, SEARCH_DEBOUNCE_MS);
        });
        dom.sortSelect.addEventListener('change', applyFilters);
        dom.expiryFilter.addEventListener('change', applyFilters);
        dom.usersPerPage.addEventListener('change', applyFilters);
        dom.userPrev.addEventListener('click', () => ui.changeUserPage(-1));
        dom.userNext.addEventListener('click', () => ui.changeUserPage(1));
        dom.resetUsers.addEventListener('click', () => {
            dom.searchInput.value = '';
            dom.expiryFilter.value = 'all';
            dom.userTabs.querySelector('[data-filter="all"]').click();
            dom.searchInput.focus();
        });
        dom.userTabs.addEventListener('click', event => {
            const button = event.target.closest('button[data-filter]');
            if (!button) return;
            markActiveTab(button);
            state.setViewState({ filter: button.dataset.filter });
            applyFilters();
        });
        dom.userTabs.addEventListener('keydown', event => {
            const tabs = [...dom.userTabs.querySelectorAll('.user-tab')];
            const current = tabs.indexOf(event.target);
            const target = {
                ArrowLeft: (current + tabs.length - 1) % tabs.length,
                ArrowRight: (current + 1) % tabs.length,
                Home: 0, End: tabs.length - 1
            }[event.key];
            if (target === undefined) return;
            event.preventDefault();
            tabs[target].focus();
            tabs[target].click();
        });

        function toggleInvites(open) {
            dom.invitePanel.inert = !open;
            dom.toggleInvites.setAttribute('aria-expanded', String(open));
            dom.toggleInvites.lastElementChild.classList.toggle('rotate-180', open);
        }
        toggleInvites(!window.matchMedia('(max-width: 639px)').matches);
        dom.invitePanel.classList.remove('hidden');
        dom.toggleInvites.addEventListener('click', () => toggleInvites(dom.invitePanel.inert));

        if (dom.inviteTabActive) {
            dom.inviteTabActive.addEventListener('click', () => ui.handleInviteTabChange('active'));
        }
        if (dom.invitePrev) {
            dom.invitePrev.addEventListener('click', () => ui.mudarPaginaDeConvites(-1));
        }
        if (dom.inviteNext) {
            dom.inviteNext.addEventListener('click', () => ui.mudarPaginaDeConvites(1));
        }
        if (dom.inviteTabHistory) {
            dom.inviteTabHistory.addEventListener('click', () => ui.handleInviteTabChange('history'));
        }

        // Listener para o evento de atualização de dados
        document.addEventListener('data-refresh-requested', () => {
            ui.loadStatus(true);
        });
    }

    /**
     * Configura a visualização inicial com base no estado guardado.
     */
    function initializeView() {
        dom.expiryFilter.value = state.viewState.expiry;
        if (dom.sortSelect) {
            dom.sortSelect.value = state.viewState.sortBy;
        }
        if (dom.userTabs) {
            const activeTab = dom.userTabs.querySelector(`.user-tab[data-filter="${state.viewState.filter}"]`);
            if (activeTab) markActiveTab(activeTab);
        }
        // CORREÇÃO: Garante que o campo de pesquisa visual reflete o estado guardado no carregamento da página.
        if (dom.searchInput) {
            dom.searchInput.value = state.viewState.searchTerm;
        }
    }

    /**
     * Verificação periódica de convites.
     *
     * 🐛 CORREÇÃO: o intervalo corria sempre, mesmo com o separador em segundo
     * plano, e nunca era cancelado. Isso mantinha um pedido a cada 10 s por cada
     * separador aberto e esquecido. Agora só sonda com a página visível, faz uma
     * verificação imediata ao voltar ao separador, e para ao sair da página.
     */
    function startInvitePolling() {
        // ⚡ `verificarConvites` pergunta dois números; era `loadInvites`, que
        // trazia a tabela inteira de convites — com o histórico de resgates de
        // cada um — 360 vezes por hora, para responder a "já foi usado algum?".
        const tick = () => {
            if (!document.hidden) ui.verificarConvites();
        };
        state.setInviteCheckInterval(setInterval(tick, INVITE_POLL_INTERVAL_MS));

        document.addEventListener('visibilitychange', () => {
            if (!document.hidden) ui.verificarConvites();
        });

        window.addEventListener('pagehide', () => state.setInviteCheckInterval(null));
    }

    /**
     * Configura a conexão WebSocket para receber atualizações em tempo real.
     */
    function setupWebSocket() {
        const socket = io('/dashboard', { reconnectionAttempts: 5, transports: ['websocket'] });

        socket.on('connect', () => {
            console.log('Conectado para atualizações em tempo real da lista de usuários.');
        });

        socket.on('user_list_updated', (data) => {
            console.log('Evento de atualização da lista de usuários recebido:', data);

            // Exibe uma notificação para o administrador com a mensagem do servidor
            const toastMessage = data.message || 'A lista de usuários foi atualizada automaticamente.';
            showToast(toastMessage, 'info');

            // Força a atualização da lista de usuários na UI
            ui.loadStatus(true);
        });

        socket.on('connect_error', (error) => {
            console.error('Erro de conexão com o WebSocket para atualizações de usuários:', error);
        });
    }

    // --- Ponto de Entrada ---
    initializeView();
    initializeEventListeners();
    ui.loadStatus(); // Carrega os dados iniciais

    startInvitePolling();

    // Inicia a escuta por atualizações em tempo real
    setupWebSocket();
});
