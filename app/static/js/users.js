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
import { i18n } from './users_modules/config.js';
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
            screens: dom.screenFilter.value,
            telegram: dom.telegramFilter.value,
            pageSize: dom.usersPerPage.value,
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
            dom.refreshButton.addEventListener('click', () => { ui.loadStatus(true); ui.loadInvites(); });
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
        dom.screenFilter.addEventListener('change', applyFilters);
        dom.telegramFilter.addEventListener('change', applyFilters);
        dom.usersPerPage.addEventListener('change', applyFilters);
        dom.userPrev.addEventListener('click', () => ui.changeUserPage(-1));
        dom.userNext.addEventListener('click', () => ui.changeUserPage(1));
        dom.resetUsers.addEventListener('click', () => {
            dom.searchInput.value = '';
            dom.expiryFilter.value = dom.screenFilter.value = dom.telegramFilter.value = 'all';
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

        dom.invitePanel.querySelector('[role="tablist"]').addEventListener('keydown', event => {
            const abas = [dom.inviteTabActive, dom.inviteTabHistory];
            const outra = abas.find(b => b !== event.target);
            const alvo = { ArrowRight: outra, ArrowLeft: outra, Home: abas[0], End: abas[1] }[event.key];
            if (!alvo) return;
            event.preventDefault();
            alvo.focus();
            alvo.click();
        });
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
        document.addEventListener('data-refresh-requested', solicitarAtualizacao);
    }

    /**
     * Configura a visualização inicial com base no estado guardado.
     */
    function initializeView() {
        dom.expiryFilter.value = state.viewState.expiry;
        dom.screenFilter.value = state.viewState.screens;
        dom.telegramFilter.value = state.viewState.telegram;
        dom.usersPerPage.value = state.viewState.pageSize;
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

    // Um relógio para todos os cartões, separado da consulta leve de convites.
    let relogio, atualizacao;
    function parar() {
        clearInterval(relogio);
        relogio = null;
        state.setInviteCheckInterval(null);
    }
    function iniciar() {
        if (document.hidden || relogio) return;
        ui.atualizarHorarios();
        relogio = setInterval(ui.atualizarHorarios, 60000);
        state.setInviteCheckInterval(setInterval(ui.verificarConvites, INVITE_POLL_INTERVAL_MS));
    }
    function retomar() {
        if (document.hidden || relogio) return;
        iniciar();
        ui.verificarConvites();
    }
    document.addEventListener('visibilitychange', () => document.hidden ? parar() : retomar());
    window.addEventListener('pagehide', parar);
    window.addEventListener('pageshow', retomar);

    function solicitarAtualizacao() {
        clearTimeout(atualizacao);
        atualizacao = setTimeout(() => ui.loadStatus(true), 120);
    }

    function setupWebSocket() {
        const socket = io('/dashboard', { reconnectionAttempts: 5, transports: ['websocket'] });
        let conectado = false;
        socket.on('connect', () => {
            if (conectado) {
                solicitarAtualizacao();
                ui.loadInvites();
            }
            conectado = true;
        });
        socket.on('user_list_updated', data => {
            showToast(data?.message || i18n.autoUpdate, 'info');
            solicitarAtualizacao();
        });
    }

    // --- Ponto de Entrada ---
    initializeView();
    initializeEventListeners();
    ui.loadStatus(); // Carrega os dados iniciais

    ui.loadInvites();
    iniciar();

    // Inicia a escuta por atualizações em tempo real
    setupWebSocket();
});
