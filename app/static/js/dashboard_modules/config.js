import { lerConfiguracaoDoScript } from '../utils.js';
// Armazena referências do DOM, estado e dados de configuração (URLs, i18n)

// Estado e Configuração
export const state = {
    urls: {},
    i18n: {},
    monthlyRevenueChart: null,
    userStatusChart: null,
    activeTimers: Object.create(null), // Relógios de reprodução das sessões ativas (ver stream_timers.js)
    streamCount: undefined,
    allUsersForSelection: [], // Cache para lista de usuários
    selectedUserIds: new Set(), // Estado para armazenar IDs selecionados
    safetyTimeout: null, // **NOVO**: Temporizador de segurança para o envio em massa
};

// Referências do DOM
export const dom = {
    loadingIndicator: null,
    dashboardContainer: null,
    errorContainer: null,
    errorMessage: null,
    realtimeStatus: null,
    sendBulkNotificationBtn: null,
    sendBulkBtnText: null,
    clearAllLogsBtn: null,
    targetOptionsDiv: null,
    openUserSelectionBtn: null,
    progressContainer: null,
    progressBar: null,
    progressText: null,
    progressPercent: null,
    auditLogContainer: null,
    summaryCardsContainer: null,
    revenueCanvas: null,
    userStatusCanvas: null,
    systemHealthContainer: null,
    streamCount: null,
    streamUpdated: null,
    streamRefresh: null,
    streamFilters: null,
    streamSearch: null,
    streamFilter: null,
    streamEmpty: null,
    streamError: null,
    auditSearch: null,
    auditReason: null,
    auditRefresh: null,
    auditReset: null,
    auditResults: null,
    auditPagination: null,
    auditPrev: null,
    auditNext: null,
    auditPage: null,
    auditError: null,
    activeStreamsContainer: null,
    userSelectionModal: null, 
};

/**
 * Preenche os objetos de configuração `urls`, `i18n` e `dom`
 * lendo os dados do script tag e obtendo elementos do DOM.
 */
export function initConfig() {
    const configuracao = lerConfiguracaoDoScript('dashboard-script');
    Object.assign(state.i18n, configuracao.i18n);
    Object.assign(state.urls, configuracao.urls);

    // Preenche as referências do DOM
    dom.loadingIndicator = document.getElementById('loadingIndicator');
    dom.dashboardContainer = document.getElementById('dashboardContainer');
    dom.errorContainer = document.getElementById('errorContainer');
    dom.errorMessage = document.getElementById('errorMessage');
    dom.realtimeStatus = document.getElementById('realtime-status');
    dom.sendBulkNotificationBtn = document.getElementById('send-bulk-notification-btn');
    dom.sendBulkBtnText = document.getElementById('send-bulk-btn-text');
    dom.clearAllLogsBtn = document.getElementById('clear-all-logs-btn');
    dom.targetOptionsDiv = document.getElementById('target-options');
    dom.openUserSelectionBtn = document.getElementById('open-user-selection-modal-btn');
    dom.progressContainer = document.getElementById('bulk-progress-container');
    dom.progressBar = document.getElementById('bulk-progress-bar');
    dom.progressText = document.getElementById('bulk-progress-text');
    dom.progressPercent = document.getElementById('bulk-progress-percent');
    dom.auditLogContainer = document.getElementById('auditLogContainer');
    dom.summaryCardsContainer = document.getElementById('summaryCards');
    dom.revenueCanvas = document.getElementById('monthlyRevenueChart');
    dom.userStatusCanvas = document.getElementById('userStatusChart');
    dom.systemHealthContainer = document.getElementById('systemHealthContainer');
    dom.streamCount = document.getElementById('streamCount');
    dom.streamUpdated = document.getElementById('streamUpdated');
    dom.streamRefresh = document.getElementById('streamRefresh');
    dom.streamFilters = document.getElementById('streamFilters');
    dom.streamSearch = document.getElementById('streamSearch');
    dom.streamFilter = document.getElementById('streamFilter');
    dom.streamEmpty = document.getElementById('streamEmpty');
    dom.streamError = document.getElementById('streamError');
    dom.auditSearch = document.getElementById('auditSearch');
    dom.auditReason = document.getElementById('auditReason');
    dom.auditRefresh = document.getElementById('auditRefresh');
    dom.auditReset = document.getElementById('auditReset');
    dom.auditResults = document.getElementById('auditResults');
    dom.auditPagination = document.getElementById('auditPagination');
    dom.auditPrev = document.getElementById('auditPrev');
    dom.auditNext = document.getElementById('auditNext');
    dom.auditPage = document.getElementById('auditPage');
    dom.auditError = document.getElementById('auditError');
    dom.activeStreamsContainer = document.getElementById('activeStreamsContainer');
    dom.userSelectionModal = document.getElementById('userSelectionModal');
}

