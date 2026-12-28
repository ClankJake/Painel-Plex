// app/static/js/users_modules/api.js

import { fetchAPI } from '../utils.js';
import { urls } from './config.js';

/**
 * Módulo da API
 * * Agrupa todas as funções que fazem chamadas à API do backend.
 * Cada função corresponde a um endpoint, tornando o código mais limpo
 * e fácil de entender onde e como a comunicação com o servidor acontece.
 */

// Os registros antigos sem fuso são UTC. A lista, o perfil e a renovação
// rápida precisam interpretar o mesmo instante no navegador do administrador.
function normalizeDates(user) {
    for (const key of ['expiration_date', 'trial_end_date']) {
        if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(user[key])) {
            user[key] = user[key].replace(' ', 'T') + 'Z';
        }
    }
}

export async function fetchStatus(force = false) {
    const data = await fetchAPI(`${urls.apiStatus}?force=${force}`);
    data?.users?.forEach(normalizeDates);
    return data;
}

export const listInvites = (estado, pagina, porPagina = 20) =>
    fetchAPI(`${urls.apiInvitesList}?estado=${encodeURIComponent(estado)}`
             + `&pagina=${pagina}&por_pagina=${porPagina}`);
// ⚡ O polling de dez em dez segundos pergunta só a contagem. Trazia a tabela
// inteira, com o histórico de resgates de cada convite, para responder a "já
// foi usado algum?".
export const inviteSummary = () => fetchAPI(urls.apiInvitesSummary);
export const deleteInvite = (code) => fetchAPI(urls.apiInvitesDelete, 'POST', { code });
export const reactivateInvite = (code) => fetchAPI(urls.apiInvitesReactivate, 'POST', { code }); 
export const createInvite = (payload) => fetchAPI(urls.apiInvitesCreate, 'POST', payload);
export const updateUserLimit = (plexUserId, screens, version) => fetchAPI(urls.apiUsersUpdateLimit, 'POST', { media_user_id: plexUserId, screens, version });
export const renewSubscription = (plexUserId, payload) => fetchAPI(urls.apiUsersRenewBase.replace('0', plexUserId), 'POST', payload);
export async function fetchUserProfile(plexUserId, consultarPolitica = false) {
    const url = urls.apiUsersProfileBase.replace('0', plexUserId);
    const data = await fetchAPI(consultarPolitica ? url + '?limit_policy=true' : url);
    if (data?.profile) normalizeDates(data.profile);
    return data;
}
export const updateUserProfile = (plexUserId, payload) => fetchAPI(urls.apiUsersProfileSetBase.replace('0', plexUserId), 'POST', payload);
export const extendTrial = (plexUserId, payload) => fetchAPI(urls.apiUsersExtendTrialBase.replace('0', plexUserId), 'POST', payload);
export const notifyUser = (plexUserId) => fetchAPI(urls.apiUsersNotifyBase.replace('0', plexUserId), 'POST');
export const fetchUserLibraries = (plexUserId) => fetchAPI(urls.apiUsersLibrariesBase.replace('0', plexUserId));
// `allowSync` só é enviado quando definido: o backend distingue "não mexer" (undefined)
// de "ativar/desativar downloads" (true/false).
export const updateUserLibraries = (plexUserId, libraries, allowSync, reconcile, version) => fetchAPI(
    urls.apiUsersUpdateLibraries, 'POST',
    { media_user_id: plexUserId, libraries, allow_sync: allowSync, reconcile, version }
);
export const removeUser = (plexUserId) => fetchAPI(urls.apiUsersRemove, 'POST', { media_user_id: plexUserId });
export const blockUser = (plexUserId) => fetchAPI(urls.apiUsersBlock, 'POST', { media_user_id: plexUserId });
export const unblockUser = (plexUserId) => fetchAPI(urls.apiUsersUnblock, 'POST', { media_user_id: plexUserId });
export const reactivateUser = (plexUserId, libraries) => fetchAPI(urls.apiUsersReactivate, 'POST', { media_user_id: plexUserId, libraries: libraries });
export const deleteUserPermanently = (plexUserId) => fetchAPI(urls.apiUsersDeletePermanently, 'POST', { media_user_id: plexUserId });
export const toggleOverseerr = (plexUserId, access) => fetchAPI(urls.apiUsersToggleOverseerr, 'POST', { media_user_id: plexUserId, access });
export const updateAllLimits = (screens, options) => fetchAPI(urls.apiUsersUpdateAllLimits, 'POST', { screens, ...options });
export const fetchPaymentHistory = (plexUserId) => fetchAPI(urls.apiUsersPaymentsBase.replace('0', plexUserId));
export const updateAllLibraries = (libraries, options) => fetchAPI(urls.apiUsersUpdateAllLibraries, 'POST', { libraries, ...options });
export const paymentLink = id => fetchAPI(
    urls.apiPaymentLink.replace('__USER_ID__', encodeURIComponent(id)), 'POST'
);

export const administrarTelegram = (id, acao, telegram_revisao, telegram_versao) =>
    fetchAPI(urls.apiTelegramAdmin.replace('__ID__', encodeURIComponent(id)), 'POST', { acao, telegram_revisao, telegram_versao });
