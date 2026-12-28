// app/static/js/users_modules/dom.js

/**
 * Módulo DOM
 * * Centraliza a obtenção de referências para os elementos do DOM.
 * Isto evita a repetição de `document.getElementById` e facilita a manutenção
 * se os IDs dos elementos mudarem no futuro.
 */

export const userGrid = document.getElementById('userGrid');
export const inviteListDiv = document.getElementById('inviteList');
export const invitePagination = document.getElementById('invitePagination');
export const invitePrev = document.getElementById('invitePrev');
export const inviteNext = document.getElementById('inviteNext');
export const invitePageLabel = document.getElementById('invitePageLabel');
export const createInviteButton = document.getElementById('createInviteButton');
export const refreshButton = document.getElementById('refreshButton');
export const searchInput = document.getElementById('searchInput');
export const sortSelect = document.getElementById('sortSelect');
export const userTabs = document.getElementById('userTabs');
export const bulkActionsButton = document.getElementById('bulkActionsButton');

// Contadores nas abas
export const tabCounts = {
    all: document.getElementById('count-all'),
    active: document.getElementById('count-active'),
    trial: document.getElementById('count-trial'),
    blocked: document.getElementById('count-blocked'),
    inactive: document.getElementById('count-inactive')
};

// Abas de convites
export const inviteTabActive = document.getElementById('tab-invites-active');
export const inviteTabHistory = document.getElementById('tab-invites-history');
export const expiryFilter = document.getElementById('expiryFilter');
export const userResults = document.getElementById('userResults');
export const resultCount = document.getElementById('resultCount');
export const resetUsers = document.getElementById('resetUsers');
export const userPagination = document.getElementById('userPagination');
export const userPrev = document.getElementById('userPrev');
export const userNext = document.getElementById('userNext');
export const userPageLabel = document.getElementById('userPageLabel');
export const usersPerPage = document.getElementById('usersPerPage');
export const usersSection = document.getElementById('usersSection');
export const userLoadError = document.getElementById('userLoadError');
export const retryUsers = document.getElementById('retryUsers');
export const invitePanel = document.getElementById('invitePanel');
export const toggleInvites = document.getElementById('toggleInvites');
export const inviteCount = document.getElementById('inviteCount');
export const screenFilter = document.getElementById('screenFilter');
export const telegramFilter = document.getElementById('telegramFilter');
export const lastSync = document.getElementById('lastSync');
export const syncIndicator = document.getElementById('syncIndicator');
