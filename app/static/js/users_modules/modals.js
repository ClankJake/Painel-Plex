import { confirmarTelegram } from '../confirmacao_telegram.js';
import { createModal, showToast, sanitizeHTML, copyToClipboard, formatarDataHora, comDeslocamentoLocal } from '../utils.js';
import { i18n } from './config.js';
import * as state from './state.js';
import * as api from './api.js';
import * as ui from './ui.js';

/**
 * Módulo de Modais
 * Contém todas as funções para criar e gerir os diálogos modais
 * na página de utilizadores.
 */

// ==========================================
// FUNÇÕES AUXILIARES E SEGURANÇA
// ==========================================

/**
 * Alterna a seleção de todas as checkboxes dentro de um contentor.
 */
function setupLibrarySelection(container, button) {
    const boxes = [...container.querySelectorAll('input[type="checkbox"]')];
    const allChecked = () => boxes.every(box => box.checked);
    const updateLabel = () => {
        button.textContent = boxes.length && allChecked() ? i18n.unselectAll : i18n.selectAll;
    };
    button.disabled = boxes.length === 0;
    button.onclick = () => {
        const checked = !allChecked();
        boxes.forEach(box => { box.checked = checked; });
        updateLabel();
    };
    container.addEventListener('change', updateLabel);
    updateLabel();
}

// Estilo padrão para o botão de Cancelar para manter a consistência em todos os modais
const btnCancelClass = "btn bg-gray-200 text-gray-800 dark:bg-gray-700 dark:text-gray-200 hover:bg-gray-300 dark:hover:bg-gray-600 transition-colors w-full sm:w-auto";

/**
 * Uma data/hora no idioma ativo, dizendo "Não disponível" quando não há.
 *
 * 📌 Passou a delegar em `utils.js`. A versão local fazia `toLocaleString()`,
 * que em pt-BR sai com vírgula e SEGUNDOS (`15/09/2026, 20:48:33`) — a mesma
 * data aparecia aqui de uma maneira e no painel principal de outra. O valor em
 * falta continua a ser tratado, porque a data de fim de teste e a de "membro
 * desde" podem mesmo não existir.
 */
const formatDateTime = (value) =>
    formatarDataHora(value, { ausente: i18n.notAvailable || 'Não disponível' });

// ==========================================
// MODAIS GENÉRICOS
// ==========================================

export function showConfirmationModal({ title, message, confirmText, confirmClass, onConfirm }) {
    const modal = createModal('usersConfirmationModal', title, `<p class="text-gray-700 dark:text-gray-300">${message}</p>`,
        `<button id="modalConfirm" class="btn ${confirmClass} w-full sm:w-auto transition-colors">${confirmText}</button>
         <button id="modalCancel" class="${btnCancelClass}">${i18n.cancel}</button>`
    );
    modal.querySelector('#modalConfirm').onclick = () => duranteEnvio(modal, async () => {
        if (await onConfirm(modal) !== false) modal.classList.add('hidden');
    });
    modal.querySelector('#modalCancel').onclick = () => modal.classList.add('hidden');
}

// ==========================================
// MODAIS DE CONVITES
// ==========================================

export function showInviteDetailsModal(details) {
    const {
        code, created_at, expires_at, claimed_at, claimed_by_users, use_count, max_uses,
        libraries, screen_limit, telegram_id, discord_id, whatsapp_numero, note, trial_duration_minutes,
        allow_downloads, overseerr_access,
    } = details;
    const claimedUsersList = claimed_by_users ? claimed_by_users : [];
    const safeCode = sanitizeHTML(code);

    const isExpired = expires_at && new Date(expires_at) < new Date();
    const isFull = use_count >= max_uses;
    const isActive = !isExpired && !isFull;

    // ⚠️ Tudo isto já estava gravado e nenhum destes campos aparecia: quem
    // abria os detalhes de um convite via metade do que tinha escolhido ao
    // criá-lo, e a única forma de confirmar a validade ou o período de teste
    // era gerar outro e comparar.
    const linha = (rotulo, valor, largura = '') => `
        <div class="${largura}">
            <span class="font-bold block text-gray-500 dark:text-gray-400">${rotulo}</span>
            <span class="block text-gray-900 dark:text-white">${valor}</span>
        </div>`;

    const sim = i18n.yes || 'Sim';
    const nao = i18n.no || 'Não';
    const marca = (ligado) => ligado
        ? `<span class="text-green-600 dark:text-green-400">${sim}</span>`
        : `<span class="text-gray-500">${nao}</span>`;

    const minutosPorExtenso = (minutos) => {
        if (!minutos) return i18n.noTrial || 'Sem teste';
        if (minutos % 1440 === 0) {
            const dias = minutos / 1440;
            return `${dias} ${dias === 1 ? (i18n.day || 'dia') : (i18n.days || 'dias')}`;
        }
        if (minutos % 60 === 0) {
            const horas = minutos / 60;
            return `${horas} ${horas === 1 ? (i18n.hour || 'hora') : (i18n.hours || 'horas')}`;
        }
        return `${minutos} ${i18n.minutes || 'minutos'}`;
    };

    let historyHtml = '';
    if (claimedUsersList.length > 0) {
        historyHtml = `
            <ul class="list-disc list-inside text-sm text-gray-700 dark:text-gray-300 bg-gray-50 dark:bg-gray-900/50 p-3 rounded-lg border border-gray-200 dark:border-gray-700 max-h-32 overflow-y-auto">
                ${claimedUsersList.map(user => `<li>${sanitizeHTML(user)}</li>`).join('')}
            </ul>
            ${claimed_at ? `<p class="text-xs text-gray-500 mt-1.5">${i18n.lastClaimAt || 'Último resgate em'}: ${sanitizeHTML(formatarDataHora(claimed_at))}</p>` : ''}`;
    } else {
        historyHtml = `<p class="text-sm text-gray-500 italic">${i18n.noUsesYet || 'Nenhum uso registrado.'}</p>`;
    }

    const libList = libraries && libraries.length > 0
        ? sanitizeHTML(libraries.join(', '))
        : sanitizeHTML(i18n.allLibraries || 'Todas');

    // ⚠️ `formatarDataHora` e não `toLocaleString`: o idioma vem do <html lang>
    // e não do navegador, senão quem tem o browser em inglês lê o mês antes do
    // dia. E `{ ausente: ... }` para o que pode não existir, em vez de um
    // espaço em branco que não explica nada.
    const semPrazo = i18n.never || 'Nunca';

    const body = `
        <div class="space-y-4">
            ${note ? `<div class="p-3 rounded-lg bg-yellow-50 dark:bg-yellow-900/20 border border-yellow-200 dark:border-yellow-800/50">
                <span class="font-bold block text-xs text-yellow-800 dark:text-yellow-500">${i18n.inviteNote || 'Para quem é'}</span>
                <span class="text-sm text-gray-900 dark:text-white">${sanitizeHTML(note)}</span>
            </div>` : ''}
            <div class="grid grid-cols-2 gap-3 text-sm bg-gray-50 dark:bg-gray-800/50 p-4 rounded-lg border border-gray-200 dark:border-gray-700">
                ${linha(i18n.createdAt || 'Criado em:', sanitizeHTML(formatarDataHora(created_at)))}
                ${linha(i18n.usage || 'Uso', `${use_count} / ${max_uses}`)}
                ${linha(i18n.inviteExpiresIn || 'Expira em:', sanitizeHTML(formatarDataHora(expires_at, { ausente: semPrazo })))}
                ${linha(i18n.trialDuration || 'Período de teste:', minutosPorExtenso(trial_duration_minutes))}
                ${linha(i18n.screenLimitShort || 'Limite Telas', sanitizeHTML(String(screen_limit || i18n.noLimit || 'Sem limite')))}
                ${linha(i18n.allowDownloads || 'Downloads', marca(allow_downloads))}
                ${linha(i18n.overseerrAccess || 'Acesso aos pedidos', marca(overseerr_access))}
                ${telegram_id ? linha(i18n.preassignedTelegramId || 'ID do Telegram pré-atribuído', `<span class="font-mono">${sanitizeHTML(telegram_id)}</span>`) : ''}
                ${whatsapp_numero ? linha(i18n.inviteWhatsapp || 'WhatsApp do convite', sanitizeHTML('+' + whatsapp_numero)) : ''}
                ${discord_id ? linha(i18n.preassignedDiscordId || 'ID do Discord pré-atribuído', `<span class="font-mono">${sanitizeHTML(discord_id)}</span>`) : ''}
                ${linha(i18n.libraries, `<span class="truncate block" title="${libList}">${libList}</span>`, 'col-span-2')}
            </div>
            <div class="pt-2">
                <h4 class="text-sm font-bold text-gray-900 dark:text-white mb-2">${i18n.usageHistory || 'Histórico de Uso'}:</h4>
                ${historyHtml}
            </div>
        </div>
    `;

    const reactivateButtonHtml = !isActive ? `
         <button id="btnReactivateInvite" class="btn bg-blue-600 hover:bg-blue-500 text-white flex-1 transition-colors">
            <svg class="w-4 h-4 mr-1 inline" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15"></path></svg>
            ${i18n.reactivate || 'Reativar'}
        </button>
    ` : '';

    const footer = `
        <div class="flex flex-col sm:flex-row justify-between w-full gap-2">
            <button id="btnDeleteInvite" class="btn bg-red-600 hover:bg-red-500 text-white flex-1 transition-colors">
                <svg class="w-4 h-4 mr-1 inline" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
                ${i18n.deleteInvite}
            </button>
            ${reactivateButtonHtml}
            <button id="btnCloseDetails" class="${btnCancelClass} flex-1">${i18n.close}</button>
        </div>
    `;

    const modal = createModal('inviteDetailsModal', `${sanitizeHTML(i18n.details || 'Detalhes')}: <span class="font-mono text-yellow-600 dark:text-yellow-500">${safeCode}</span>`, body, footer);
    
    modal.querySelector('#btnCloseDetails').onclick = () => modal.classList.add('hidden');
    
    modal.querySelector('#btnDeleteInvite').onclick = () => {
        showConfirmationModal({
            title: i18n.deleteInvite,
            message: `${i18n.confirmDeleteInvite} <strong>${safeCode}</strong>?`,
            confirmClass: 'bg-red-700 text-white', confirmText: i18n.confirmDeleteButton,
            onConfirm: async () => {
                const result = await api.deleteInvite(code);
                showToast(result.success ? result.message : i18n.operationError, result.success ? 'success' : 'error');
                if (result.success) {
                    modal.classList.add('hidden');
                    ui.loadInvites();
                }
            }
        });
    };

    const btnReactivate = modal.querySelector('#btnReactivateInvite');
    if (btnReactivate) {
        btnReactivate.onclick = () => duranteEnvio(modal, async () => {
            try {
                const result = await api.reactivateInvite(code);
                showToast(result.success ? result.message : i18n.operationError, result.success ? 'success' : 'error');
                if (result.success) {
                    modal.classList.add('hidden');
                    ui.loadInvites();
                }
            } catch (error) {
                showToast(i18n.operationError, 'error');
            }
        });
    }
}

export function showCreateInviteModal() {
    // O campo de cada canal só aparece se esse canal estiver ligado: pedir um
    // Discord ID num painel sem Discord configurado é pedir um dado que nunca
    // vai ser usado.
    const campoDeContacto = (id, rotulo, exemplo) => `
        <div>
            <label for="${id}" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${rotulo}</label>
            <input type="text" id="${id}" maxlength="64" class="w-full p-2.5 text-sm text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white" placeholder="${exemplo}">
        </div>`;

    const camposDeContacto = [
        state.telegramEnabled && campoDeContacto(
            'inviteTelegramId', i18n.telegramIdOptional || 'Telegram ID (opcional)', 'Ex: 123456789'),
        state.discordEnabled && campoDeContacto(
            'inviteDiscordId', i18n.discordIdOptional || 'Discord ID (opcional)', 'Ex: 987654321098765432'),
    ].filter(Boolean);

    const telegramIdField = camposDeContacto.length ? `
        <div>
            <div class="grid grid-cols-1 ${camposDeContacto.length > 1 ? 'md:grid-cols-2' : ''} gap-4">
                ${camposDeContacto.join('')}
            </div>
            <p class="text-xs text-gray-500 mt-1">${i18n.contactIdHint || 'Se preenchido, a conta fica vinculada assim que o convite for resgatado — é por aí que os avisos de vencimento chegam.'}</p>
        </div>
    ` : '';

    const body = `
        <div class="space-y-4">
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                    <label for="inviteCustomCode" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.customCode}</label>
                    <input type="text" id="inviteCustomCode" maxlength="64" class="w-full p-2.5 text-sm font-mono text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white" placeholder="${i18n.optional}">
                </div>
                <div>
                    <label for="inviteMaxUses" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.numberOfUses}</label>
                    <input type="number" id="inviteMaxUses" value="1" min="1" max="1000" class="w-full p-2.5 text-sm text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white">
                </div>
            </div>
            <div>
                <label for="inviteNote" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.inviteNote || 'Para quem é (opcional)'}</label>
                <input type="text" id="inviteNote" maxlength="200" class="w-full p-2.5 text-sm text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white" placeholder="${i18n.inviteNotePlaceholder || 'Ex.: João do grupo do WhatsApp'}">
                <p class="text-xs text-gray-500 mt-1">${i18n.inviteNoteHint || 'Só você vê. Serve para saber de quem era o código três meses depois.'}</p>
            </div>
            ${telegramIdField}
            <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div>
                    <label for="inviteScreenLimit" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.screenLimit}</label>
                    <select id="inviteScreenLimit" class="w-full p-2.5 text-sm text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white">
                        <option value="0">${i18n.noLimit}</option><option value="1">1 ${i18n.screenSingular}</option><option value="2">2 ${i18n.screenPlural}</option><option value="3">3 ${i18n.screenPlural}</option><option value="4">4 ${i18n.screenPlural}</option><option value="5">5 ${i18n.screenPlural}</option><option value="6">6 ${i18n.screenPlural}</option>
                    </select>
                </div>
                <div>
                    <label for="inviteTrialDuration" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.trialDuration}</label>
                    <select id="inviteTrialDuration" class="w-full p-2.5 text-sm text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white">
                        <option value="0">${i18n.noTrial}</option><option value="15">15 ${i18n.minutes}</option><option value="30">30 ${i18n.minutes}</option><option value="60">1 ${i18n.hour}</option><option value="120">2 ${i18n.hours}</option><option value="1440">24 ${i18n.hours}</option><option value="2880">48 ${i18n.hours}</option>
                    </select>
                </div>
            </div>
            <div>
                <label for="inviteExpiration" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.inviteExpiresIn}</label>
                <select id="inviteExpiration" class="w-full p-2.5 text-sm text-gray-900 bg-gray-50 rounded-lg border border-gray-300 focus:ring-yellow-500 focus:border-yellow-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white">
                    <option value="0">${i18n.never}</option><option value="15">15 ${i18n.minutes}</option><option value="30">30 ${i18n.minutes}</option><option value="60">1 ${i18n.hour}</option><option value="1440">1 ${i18n.day}</option><option value="10080">7 ${i18n.days}</option>
                </select>
            </div>
            <div>
                <div class="flex justify-between items-center mb-2">
                    <h3 class="text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.libraries}</h3>
                    <button type="button" id="inviteSelectAllLibs" class="text-xs bg-gray-200 dark:bg-gray-700 text-gray-800 dark:text-gray-200 hover:bg-gray-300 dark:hover:bg-gray-600 px-3 py-1 rounded-md transition-colors">${i18n.selectAll}</button>
                </div>
                <div id="inviteLibrariesList" class="max-h-40 overflow-y-auto bg-gray-50 dark:bg-gray-800 p-2 rounded-lg border border-gray-200 dark:border-gray-700 modal-body">
                    ${state.allLibraries.map(lib => `<label class="flex items-center space-x-3 p-1.5 hover:bg-gray-200 dark:hover:bg-gray-700 rounded transition-colors cursor-pointer"><input type="checkbox" class="form-checkbox h-4 w-4 bg-white dark:bg-gray-900 border-gray-300 dark:border-gray-500 rounded text-yellow-500 focus:ring-yellow-500 focus:ring-offset-0" value="${sanitizeHTML(lib.title)}"><span class="text-sm text-gray-800 dark:text-gray-200">${sanitizeHTML(lib.title)}</span></label>`).join('')}
                </div>
            </div>
            <div class="flex flex-col sm:flex-row gap-4 pt-4 border-t border-gray-200 dark:border-gray-700">
                <label class="flex items-center justify-between w-full p-2 border border-gray-200 dark:border-gray-700 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800 cursor-pointer transition-colors">
                    <span class="text-sm font-medium text-gray-700 dark:text-gray-300">${i18n.overseerrAccess}</span>
                    <input type="checkbox" id="inviteOverseerrAccess" class="form-checkbox h-5 w-5 rounded text-yellow-500 focus:ring-yellow-500">
                </label>
                <label class="flex items-center justify-between w-full p-2 border border-gray-200 dark:border-gray-700 rounded-lg hover:bg-gray-50 dark:hover:bg-gray-800 cursor-pointer transition-colors">
                    <span class="text-sm font-medium text-gray-700 dark:text-gray-300">${i18n.allowDownloads}</span>
                    <input type="checkbox" id="inviteAllowDownloads" class="form-checkbox h-5 w-5 rounded text-yellow-500 focus:ring-yellow-500">
                </label>
            </div>
        </div>`;
        
    const footer = `<button id="generateInviteButton" class="btn bg-green-600 hover:bg-green-500 text-white w-full sm:w-auto transition-colors">${i18n.generateInviteLink}</button>
                    <button id="modalCancel" class="${btnCancelClass}">${i18n.cancel}</button>`;
                    
    const modal = createModal('createInviteModal', i18n.createInvite, body, footer);

    setupLibrarySelection(modal.querySelector('#inviteLibrariesList'), modal.querySelector('#inviteSelectAllLibs'));
    modal.querySelector('#modalCancel').onclick = () => modal.classList.add('hidden');
    
    modal.querySelector('#generateInviteButton').onclick = async () => {
        const selectedLibraries = Array.from(modal.querySelectorAll('#inviteLibrariesList input:checked')).map(input => input.value);

        if (selectedLibraries.length === 0) {
            showToast(i18n.selectOneLibrary, 'error');
            return;
        }

        const button = modal.querySelector('#generateInviteButton');
        button.disabled = true;
        button.textContent = i18n.generating;

        const valorDoCampo = (id) => {
            const campo = modal.querySelector(id);
            return campo ? campo.value.trim() || null : null;
        };
        const telegramId = valorDoCampo('#inviteTelegramId');
        const discordId = valorDoCampo('#inviteDiscordId');

        try {
            const result = await api.createInvite({
                libraries: selectedLibraries,
                screens: parseInt(modal.querySelector('#inviteScreenLimit').value),
                allow_downloads: modal.querySelector('#inviteAllowDownloads').checked,
                expires_in_minutes: parseInt(modal.querySelector('#inviteExpiration').value),
                trial_duration_minutes: parseInt(modal.querySelector('#inviteTrialDuration').value),
                overseerr_access: modal.querySelector('#inviteOverseerrAccess').checked,
                custom_code: modal.querySelector('#inviteCustomCode').value.trim() || null,
                max_uses: parseInt(modal.querySelector('#inviteMaxUses').value) || 1,
                telegram_id: telegramId,
                discord_id: discordId,
                note: modal.querySelector('#inviteNote').value.trim() || null
            });

            if (result && result.success) {
                modal.classList.add('hidden');
                showToast(result.message, 'success');
                showInviteLinkModal(result.invite_url);
                ui.loadInvites();
            } else {
                throw new Error(result.message);
            }
        } catch (error) {
            showToast(i18n.operationError, 'error');
        } finally {
            button.disabled = false;
            button.textContent = i18n.generateInviteLink;
        }
    };
}

export function showInviteLinkModal(inviteUrl, title = i18n.inviteLinkGenerated, description = i18n.shareThisLink) {
    const body = `
        <p class="mb-4 text-gray-700 dark:text-gray-300">${sanitizeHTML(description)}</p>
        <div class="flex items-center relative">
            <input type="text" id="inviteLinkInput" readonly class="w-full pl-3 pr-24 py-3 text-sm font-mono text-gray-600 bg-gray-100 rounded-lg border border-gray-200 dark:bg-gray-800 dark:border-gray-700 dark:text-gray-300 focus:outline-none focus:ring-2 focus:ring-yellow-500/50">
            <button id="copyInviteLink" class="absolute right-1.5 px-4 py-1.5 rounded-md bg-blue-600 text-white text-sm font-bold hover:bg-blue-500 transition-colors">${i18n.copy}</button>
        </div>`;
        
    const footer = `<button id="modalClose" class="${btnCancelClass} w-full">${i18n.close}</button>`;
    const modal = createModal('showInviteLinkModal', sanitizeHTML(title), body, footer);

    // Atribuição de valor via JS previne XSS de injeção de atributo
    modal.querySelector('#inviteLinkInput').value = inviteUrl;

    modal.querySelector('#modalClose').onclick = () => modal.classList.add('hidden');
    // 🐛 CORREÇÃO: `copyToClipboard` devolve false quando falha (não lança), pelo
    // que o `catch` nunca corria e a mensagem de sucesso aparecia à mesma.
    modal.querySelector('#copyInviteLink').onclick = async () => {
        const copied = await copyToClipboard(inviteUrl).catch(() => false);
        showToast(
            copied ? i18n.linkCopied : (i18n.copyFailed || 'Falha ao copiar. Por favor, copie manualmente.'),
            copied ? 'success' : 'error'
        );
    };
}

// ==========================================
// MODAIS DE AÇÕES EM LOTE (BULK) E LIMITES
// ==========================================

function pedirRecarga(modal, recarregar, mensagem) {
    const corpo = modal.querySelector('.modal-body');
    const alerta = document.createElement('div');
    alerta.className = 'mb-3 rounded-xl p-3 bg-amber-50 text-amber-900 dark:bg-amber-900/40 dark:text-amber-200';
    alerta.setAttribute('role', 'alert');
    alerta.textContent = mensagem;
    const botao = document.createElement('button');
    botao.className = 'btn users-primary w-full mt-2';
    botao.textContent = i18n.reloadEdit;
    botao.onclick = recarregar;
    alerta.append(botao);
    corpo.prepend(alerta);
    modal.querySelectorAll('[data-screens], #saveLibraryBtn, #saveProfileButton, #confirm-renew, #renew-same-day, #modalConfirm')
        .forEach(c => { c.disabled = true; });
    // A confirmação de remoção pode estar terminando de devolver o foco.
    requestAnimationFrame(() => botao.focus());
}

function avisoAssinatura(erro, renovacao) {
    if (erro.status === 409 && erro.reason === 'profile_changed') return i18n.staleSubscription;
    if (!erro.status || erro.status >= 500 || erro.status === 408) {
        return renovacao ? i18n.renewUnknown : i18n.editUnknown;
    }
    return null;
}

async function duranteEnvio(modal, executar, recarregar, renovacao = false) {
    if (modal.getAttribute('aria-busy') === 'true') return;
    const controles = modal.querySelectorAll('button:enabled, input:enabled, select:enabled');
    const foco = document.activeElement;
    modal.setAttribute('aria-busy', 'true');
    controles.forEach(c => { c.disabled = true; });
    let aviso;
    try {
        await executar();
    } catch (erro) {
        if (recarregar && modal.id === 'userProfileModal') aviso = avisoAssinatura(erro, renovacao);
        else if (recarregar && erro.status === 409 && erro.reason === 'profile_changed') aviso = i18n.staleEdit;
        if (!aviso) showToast(erro.status === 409 ? i18n.userBusy : i18n.operationError, 'error');
    } finally {
        modal.removeAttribute('aria-busy');
        controles.forEach(c => { c.disabled = false; });
        if (aviso) pedirRecarga(modal, recarregar, aviso);
        else if (!modal.inert && modal.contains(foco) && !modal.classList.contains('hidden')) foco.focus({ preventScroll: true });
    }
}

function resultadoLote(resultado, enviar, valor, original) {
    const titulo = resultado.partial ? i18n.bulkPartial : resultado.success ? i18n.bulkSuccess : i18n.bulkFailed;
    const contagens = {
        total: i18n.total, eligible: i18n.eligible, processed: i18n.processed,
        updated: i18n.updated, skipped: i18n.skipped, conflicts: i18n.conflicts,
        failed: i18n.failed, pending: i18n.pending, not_started: i18n.notStarted
    };
    if (resultado.plugin_absent) contagens.plugin_absent = i18n.pluginAbsent;
    const resumo = Object.entries(contagens).map(([chave, rotulo]) =>
        `<div><dt>${rotulo}</dt><dd>${Number(resultado[chave] || 0)}</dd></div>`).join('');
    const motivos = {
        plugin_unreachable: i18n.pluginPending, persistence: i18n.persistenceError,
        missing_profile: i18n.profileMissing, timeout: i18n.bulkTimeout,
        busy: i18n.userBusy, rejected: i18n.bulkRejected, profile_changed: i18n.limitConflict,
        remote_unknown: i18n.remoteUnknown, local_pending: i18n.localPending,
        communication: i18n.readFailed, not_started: i18n.noTime
    };
    const problemas = resultado.issues || resultado.failures;
    const grupos = new Map();
    for (const {id, reason} of problemas) {
        if (!grupos.has(reason)) grupos.set(reason, []);
        const nome = resultado.usernames?.[id];
        grupos.get(reason).push(`<li>${nome ? sanitizeHTML(String(nome)) + ' · ' : ''}ID ${sanitizeHTML(String(id))}</li>`);
    }
    const detalhes = [...grupos].map(([motivo, itens]) =>
        `<details ${problemas.length <= 8 ? 'open' : ''}>
            <summary>${motivos[motivo] || i18n.operationError} (${itens.length})</summary>
            <ul>${itens.join('')}</ul></details>`).join('');
    const repetir = resultado.retry_ref && resultado.retry_ids?.length;
    const segundos = new Intl.NumberFormat(document.documentElement.lang || 'pt-BR', {
        maximumFractionDigits: 2
    }).format(Number(resultado.duration_ms || 0) / 1000);
    const relatorio = `<dl class="bulk-metrics">${resumo}<div><dt>${i18n.duration}</dt><dd>${segundos} s</dd></div></dl>
        ${detalhes}`;
    const modal = createModal('bulkResultModal', titulo,
        `<div id="retryNotice" role="status" tabindex="-1"></div>
        <p class="font-semibold mb-3">${sanitizeHTML(valor)}</p>${relatorio}
        ${original ? `<details><summary>${i18n.originalReport}</summary>${original}</details>` : ''}`,
        `${repetir ? `<button id="retryFailures" class="btn users-primary">${i18n.retryFailures}</button>` : ''}
        <button id="modalCancel" class="${btnCancelClass}">${i18n.close}</button>`);
    modal.querySelector('#modalCancel').onclick = () => modal.classList.add('hidden');
    if (repetir) {
        const origem = { retry_ids: resultado.retry_ids, retry_ref: resultado.retry_ref };
        modal.querySelector('#retryFailures').onclick = () => confirmarLote(modal, enviar, valor, origem, original || relatorio);
    }
}

function informarExclusoes(modal, mensagem, conflitos = []) {
    modal.querySelector('#retryFailures').remove();
    const aviso = modal.querySelector('#retryNotice');
    aviso.textContent = mensagem;
    if (conflitos.length) {
        const detalhe = document.createElement('details');
        const titulo = document.createElement('summary');
        titulo.textContent = i18n.limitConflict;
        const lista = document.createElement('ul');
        for (const { id } of conflitos) {
            const item = document.createElement('li');
            item.textContent = `ID ${id}`;
            lista.append(item);
        }
        detalhe.append(titulo, lista);
        aviso.append(detalhe);
    }
    const titulo = document.createElement('h4');
    titulo.textContent = i18n.originalReport;
    aviso.after(titulo);
    aviso.className = 'mb-3 font-semibold text-amber-900 dark:text-amber-200';
    requestAnimationFrame(() => aviso.focus());
}

function avisoPadrao(politica) {
    if (!politica || politica.plugin === false) return '';
    if (politica.default == null) return `<br>${i18n.limitUnknown}`;
    if (!politica.default) return '';
    return `<br>${i18n.serverDefaultWarning.replace('{limit}', ui.quantidadeTelas(politica.default))}`;
}

function confirmarLote(origem, enviar, valor, repeticao, original) {
    return duranteEnvio(origem, async () => {
        let previa;
        try {
            previa = await enviar({ preview: true, ...repeticao });
        } catch (erro) {
            if (repeticao && erro.reason === 'invalid_retry') return informarExclusoes(origem, i18n.retryExpired);
            throw erro;
        }
        if (!Number.isInteger(previa.eligible)) throw new Error();
        const alcance = repeticao ? i18n.retryScope
            .replace('{original}', repeticao.retry_ids.length)
            .replace('{excluded}', repeticao.retry_ids.length - previa.eligible)
            .replace('{changed}', Number(previa.conflicts || 0)) : i18n.bulkScope;
        const mensagem = alcance.replace('{count}', previa.eligible);
        if (!previa.eligible) {
            if (repeticao) return informarExclusoes(origem, mensagem + ' ' + i18n.noEligible, previa.issues);
            showToast(i18n.noEligible, 'info');
            return;
        }
        if (!previa.scope) throw new Error();
        showConfirmationModal({
            title: i18n.bulkActionsTitle,
            message: `${mensagem}<br><strong>${sanitizeHTML(valor)}</strong>${avisoPadrao(previa.stream_policy)}`,
            confirmText: i18n.confirm,
            confirmClass: 'bg-red-700 hover:bg-red-800 text-white',
            onConfirm: async () => {
                let resultado;
                try {
                    resultado = await enviar({ scope: previa.scope, ...repeticao });
                    if (!Array.isArray(resultado?.failures)) throw new Error();
                } catch (erro) {
                    // Não reapresentar o botão de envio de uma prévia já consumida.
                    if (repeticao && erro.reason === 'invalid_retry') return informarExclusoes(origem, i18n.retryExpired);
                    showToast(erro.status === 409 ? i18n.newPreview : i18n.batchUnknown, 'error');
                    return;
                }
                origem.classList.add('hidden');
                resultadoLote(resultado, enviar, valor, original);
                if (resultado.updated || resultado.pending) ui.loadStatus(true);
            }
        });
    });
}

export function showBulkActionsModal() {
    const body = `
        <p class="mb-5 text-gray-700 dark:text-gray-300">${i18n.bulkActionsDescription}</p>
        <div class="space-y-3">
            <button id="bulkUpdateLibs" class="btn users-primary w-full">${i18n.updateAllLibsButton}</button>
            <button id="bulkUpdateLimits" class="btn users-primary w-full">${i18n.updateAllLimitsButton}</button>
        </div>`;
    const footer = `<button id="modalCancel" class="${btnCancelClass} w-full">${i18n.cancel}</button>`;
    const modal = createModal('bulkActionsModal', i18n.bulkActionsTitle, body, footer);

    modal.querySelector('#modalCancel').onclick = () => modal.classList.add('hidden');
    modal.querySelector('#bulkUpdateLibs').onclick = () => {
        modal.classList.add('hidden');
        showLibraryManagementModal(null);
    };
    modal.querySelector('#bulkUpdateLimits').onclick = () => {
        modal.classList.add('hidden');
        showBulkScreenLimitModal();
    };
}

function botoesDeTelas() {
    return `<div class="grid grid-cols-2 gap-3">${[1, 2, 3, 4, 5, 6].map(n =>
        `<button type="button" data-screens="${n}" class="btn users-primary">${ui.quantidadeTelas(n)}</button>`
    ).join('')}</div>`;
}

export function showBulkScreenLimitModal() {
    const body = `
        <p class="text-gray-700 dark:text-gray-300 mb-4">${i18n.selectNewLimitForAll}.</p>
        ${botoesDeTelas()}
        <button data-screens="-1" class="btn w-full bg-red-700 hover:bg-red-800 mt-3 text-white transition-colors">${i18n.removeAllLimits}</button>`;
        
    const modal = createModal('bulkScreenLimitModal', i18n.bulkScreenLimitTitle, body, `<button id="limitCancel" class="${btnCancelClass} w-full">${i18n.cancel}</button>`);
    
    modal.querySelectorAll('button[data-screens]').forEach(button => {
        button.onclick = () => confirmarLote(modal,
            options => api.updateAllLimits(Number(button.dataset.screens), options),
            button.textContent.trim());
    });
    modal.querySelector('#limitCancel').onclick = () => modal.classList.add('hidden');
}

export async function showScreenLimitModal(user) {
    const safeName = sanitizeHTML(user.username);
    const body = `
        <p class="text-gray-700 dark:text-gray-300 mb-4">${i18n.selectNewLimitFor} <strong class="text-gray-900 dark:text-white">${safeName}</strong>.</p>
        ${botoesDeTelas()}
        <button data-screens="0" class="btn w-full bg-red-700 hover:bg-red-800 mt-3 text-white transition-colors">${i18n.removeLimit}</button>`;
        
    const modal = createModal('screenLimitModal', i18n.manageScreenLimitTitle, body, `<button id="limitCancel" class="${btnCancelClass} w-full">${i18n.cancel}</button>`);
    
    modal.querySelector('#limitCancel').onclick = () => modal.classList.add('hidden');
    const botoes = modal.querySelectorAll('button[data-screens]');
    const resumo = document.createElement('p');
    resumo.className = 'mb-3 font-semibold';
    resumo.setAttribute('role', 'status');
    resumo.textContent = i18n.loading;
    modal.querySelector('.modal-body p').after(resumo);
    botoes.forEach(b => { b.disabled = true; });
    let dados;
    try {
        dados = await api.fetchUserProfile(user.id, true);
        if (!resumo.isConnected) return;
        if (!dados?.profile || !dados.limit_version) throw new Error();
        const limite = dados.profile.screen_limit;
        resumo.textContent = i18n.limitConfigured.replace('{limit}', limite ? ui.quantidadeTelas(limite) : i18n.noPersonalLimit);
    } catch {
        if (resumo.isConnected) {
            resumo.remove();
            pedirRecarga(modal, () => showScreenLimitModal(user), i18n.operationError);
        }
        return;
    }
    botoes.forEach(button => {
        button.disabled = false;
        button.onclick = () => {
            const screens = Number(button.dataset.screens);
            const aplicar = () => duranteEnvio(modal, async () => {
                const versao = screens ? dados.limit_version : dados.removal_version;
                const result = await api.updateUserLimit(user.id, screens, versao);
                if (!result.success && !result.pending) throw new Error();
                showToast(result.message, result.pending ? 'info' : 'success');
                if (result.success) modal.classList.add('hidden');
                ui.loadStatus(true);
            }, () => showScreenLimitModal(user));
            if (screens) return aplicar();
            showConfirmationModal({
                title: i18n.removeLimit,
                message: safeName + avisoPadrao(dados.stream_policy),
                confirmText: i18n.confirm,
                confirmClass: 'bg-red-700 text-white', onConfirm: aplicar
            });
        };
    });
}

// ==========================================
// MODAIS DE PERFIL E EDIÇÃO DO UTILIZADOR
// ==========================================

export async function showLibraryManagementModal(user = null) {
    const isBulkUpdate = user === null;
    const title = isBulkUpdate ? i18n.updateLibsForAll : `${i18n.manageLibsFor} ${sanitizeHTML(user.username)}`;
    
    const body = `
        <div id="lib-modal-dynamic-body">
            <div class="flex flex-col justify-center items-center py-10">
                <div class="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-500 mb-4"></div>
                <span class="text-gray-500 dark:text-gray-400 font-medium">${i18n.loadingLibraries || i18n.loadingLibs || 'Carregando bibliotecas...'}</span>
            </div>
        </div>`;
        
    const footer = `<div id="lib-modal-dynamic-footer" class="w-full flex justify-end"></div>`;
        
    const modal = createModal('libraryManagementModal', title, body, footer);
    const modalBody = modal.querySelector('#lib-modal-dynamic-body');
    const modalFooter = modal.querySelector('#lib-modal-dynamic-footer');

    try {
        let versao;
        let userLibraries = [];
        let allowSync = false;

        // 🐛 CORREÇÃO: este bloco chamava `fetch('/api/users/libraries/...')` com o
        // caminho escrito à mão, ignorando os URLs gerados por `url_for` e o
        // helper `fetchAPI` — logo, sem redirecionamento para o login quando a
        // sessão expira e sem tratamento de respostas que não sejam JSON.
        if (!isBulkUpdate) {
            const responseData = await api.fetchUserLibraries(user.id);
            if (!responseData?.success || !responseData.version || responseData.stale || typeof responseData.allow_sync !== 'boolean') {
                throw new Error((responseData && responseData.message) || i18n.errorLoadingLibs || 'Erro ao carregar bibliotecas.');
            }
            versao = responseData.version;
            userLibraries = responseData.libraries || [];
            allowSync = responseData.allow_sync || false;
        }

        const allLibraries = state.allLibraries || [];
        
        let checkboxesHtml = allLibraries.map(lib => {
            const isChecked = userLibraries.includes(lib.title) ? 'checked' : '';
            return `
                <label class="flex items-center p-3 border border-gray-200 dark:border-gray-700 rounded-xl hover:bg-gray-50 dark:hover:bg-gray-700/50 cursor-pointer transition-colors">
                    <input type="checkbox" value="${sanitizeHTML(lib.title)}" class="library-checkbox w-5 h-5 text-blue-600 rounded focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600" ${isChecked}>
                    <span class="ml-3 text-gray-700 dark:text-gray-200 font-medium">${sanitizeHTML(lib.title)}</span>
                </label>
            `;
        }).join('');

        if (allLibraries.length === 0) {
            checkboxesHtml = `<p class="text-yellow-600 p-4 bg-yellow-50 dark:bg-yellow-900/30 rounded-xl text-center">${i18n.noLibrariesAvailable || 'Nenhuma biblioteca disponível para compartilhar no seu servidor.'}</p>`;
        }

        // 🛡️ CORREÇÃO: Toggle Switch Padronizado TailwindCSS
        const allowSyncHtml = isBulkUpdate ? '' : `
            <div class="mt-4 pt-4 border-t border-gray-200 dark:border-gray-700">
                <label class="flex items-center justify-between w-full p-3 border border-gray-200 dark:border-gray-700 rounded-xl hover:bg-gray-50 dark:hover:bg-gray-800 cursor-pointer transition-colors group">
                    <div class="pr-4">
                        <span class="text-sm font-bold text-gray-900 dark:text-white block group-hover:text-blue-600 transition-colors">${i18n.allowDownloadsShort || 'Permitir Downloads'}</span>
                        <span class="text-xs text-gray-500 dark:text-gray-400 block">${i18n.allowDownloadsHint || 'Permite que o usuário baixe filmes e séries (Offline)'}</span>
                    </div>
                    <div class="relative inline-flex items-center cursor-pointer flex-shrink-0">
                        <input type="checkbox" id="modalAllowSync" class="sr-only peer" ${allowSync ? 'checked' : ''}>
                        <div class="w-11 h-6 bg-gray-200 rounded-full peer dark:bg-gray-700 peer-checked:after:translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-5 after:w-5 after:transition-all dark:border-gray-600 peer-checked:bg-blue-600"></div>
                    </div>
                </label>
            </div>
        `;

        if (!modalBody.isConnected) return;
        
        modalBody.innerHTML = `
            <div class="flex justify-between items-center mb-4">
                <p class="text-sm text-gray-500 dark:text-gray-400">${i18n.selectAllowedAccess || 'Selecione o acesso permitido:'}</p>
                <button type="button" id="modalSelectAllLibs" class="text-xs bg-gray-200 dark:bg-gray-700 text-gray-800 dark:text-gray-200 hover:bg-gray-300 dark:hover:bg-gray-600 px-3 py-1.5 rounded-md transition-colors font-bold">${i18n.selectAll}</button>
            </div>
            <div id="libraryOptions" class="space-y-2 max-h-[40vh] overflow-y-auto custom-scrollbar pr-2">
                ${checkboxesHtml}
            </div>
            ${allowSyncHtml}
        `;

        modalFooter.className = "flex flex-col sm:flex-row justify-end gap-3 w-full";
        modalFooter.innerHTML = `
            <button id="saveLibraryBtn" class="btn bg-blue-600 hover:bg-blue-500 text-white shadow-lg shadow-blue-500/30 w-full sm:w-auto transition-transform transform hover:-translate-y-0.5">${i18n.saveChanges || 'Salvar Alterações'}</button>
            <button id="libMgmtCancel" class="${btnCancelClass}">${i18n.cancel}</button>
        `;

        const selectAllButton = modal.querySelector('#modalSelectAllLibs');
        const saveButton = modal.querySelector('#saveLibraryBtn');
        const libsContainer = modalBody.querySelector('#libraryOptions');

        setupLibrarySelection(libsContainer, selectAllButton);
        modal.querySelector('#libMgmtCancel').onclick = () => modal.classList.add('hidden');

        saveButton.onclick = async () => {
            const selectedLibs = Array.from(libsContainer.querySelectorAll('.library-checkbox:checked')).map(cb => cb.value);
            
            // Validação de segurança: Obriga a selecionar pelo menos uma biblioteca
            if (selectedLibs.length === 0) {
                showToast(i18n.selectOneLibrary || 'Pelo menos uma biblioteca deve ser selecionada.', 'error');
                return;
            }

            if (isBulkUpdate) {
                return confirmarLote(modal, options => api.updateAllLibraries(selectedLibs, options),
                    selectedLibs.join(', '));
            }
            const permitir = modal.querySelector('#modalAllowSync').checked;
            const salvar = () => duranteEnvio(modal, async () => {
                const iguais = permitir === allowSync && selectedLibs.length === userLibraries.length &&
                    selectedLibs.every(titulo => userLibraries.includes(titulo));
                const result = await api.updateUserLibraries(user.id, selectedLibs, permitir, iguais, versao);
                if (result.pending) {
                    modal.classList.add('hidden');
                    showToast(result.reason === 'local_pending' ? i18n.localPending : i18n.remoteUnknown, 'info');
                    return;
                }
                if (!result.success) throw new Error();
                showToast(result.message, 'success');
                modal.classList.add('hidden');
                ui.loadStatus(true);
            }, () => showLibraryManagementModal(user));
            if ((allowSync && !permitir) || userLibraries.some(lib => !selectedLibs.includes(lib))) {
                showConfirmationModal({
                    title, message: sanitizeHTML(selectedLibs.join(', ')) + '<br>' +
                        (permitir ? i18n.allowDownloadsShort : i18n.noDownloads),
                    confirmClass: 'bg-red-700 text-white', confirmText: i18n.confirm, onConfirm: salvar
                });
            } else await salvar();
        };
    } catch (e) {
        if (!modalBody.isConnected) return;
        
        modalBody.innerHTML = `
            <div class="text-center">
                <div class="inline-flex p-4 bg-red-100 dark:bg-red-900/30 text-red-500 rounded-full mb-4"><svg class="w-10 h-10" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"></path></svg></div>
                <p class="text-red-500 dark:text-red-400 font-medium">${i18n.errorLoadingLibs}</p>
            </div>`;
            
        modalFooter.className = "w-full flex justify-end";
        modalFooter.innerHTML = `<button id="libMgmtCancel" class="${btnCancelClass} w-full sm:w-auto">${i18n.close}</button>`;
        modal.querySelector('#libMgmtCancel').onclick = () => modal.classList.add('hidden');
    }
}

async function registrarRenovacao(user, pedido) {
    const resultado = await api.renewSubscription(user.id, pedido);
    if (!resultado?.success) throw new Error();
    showToast(resultado.message, resultado.pending ? 'info' : 'success');
    ui.loadStatus(true);
}

export function confirmarRenovacaoRapida(user) {
    showConfirmationModal({
        title: i18n.addOneMonth,
        message: `${i18n.confirmAddOneMonth} <strong>${sanitizeHTML(user.username)}</strong>?`,
        confirmText: i18n.confirm,
        confirmClass: 'bg-green-600 hover:bg-green-500 text-white',
        onConfirm: async modal => {
            try {
                modal.querySelector('#modalConfirm').textContent = i18n.renewProgress;
                await registrarRenovacao(user, { months: 1, base: 'expiry_date', version: user.renewal_version });
            } catch (erro) {
                const aviso = avisoAssinatura(erro, true);
                if (!aviso) {
                    modal.querySelector('#modalConfirm').textContent = i18n.confirm;
                    throw erro;
                }
                // Substitui o botão consumido, inclusive depois de um timeout.
                modal.querySelector('#modalConfirm').remove();
                pedirRecarga(modal, () => {
                    modal.classList.add('hidden');
                    showUserProfileModal(user);
                }, aviso);
                return false;
            }
        }
    });
}

export async function showUserProfileModal(user, rascunho = {}) {
    const footer = `
        <button id="saveProfileButton" class="btn bg-green-600 hover:bg-green-500 text-white transition-colors w-full sm:w-auto disabled:opacity-50">${i18n.save}</button>
        <button id="modalCancel" class="${btnCancelClass}">${i18n.cancel}</button>`;
        
    const modal = createModal('userProfileModal', `${i18n.manageProfileTitle} <span class="text-blue-600 dark:text-blue-500">${sanitizeHTML(user.username)}</span>`, 
        `<div id="profile-modal-dynamic-body"><div class="flex justify-center py-10"><div class="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500"></div></div></div>`, footer);
        
    const modalBody = modal.querySelector('#profile-modal-dynamic-body');
    modal.querySelector('#modalCancel').onclick = () => modal.classList.add('hidden');
    const saveButton = modal.querySelector('#saveProfileButton');
    saveButton.disabled = true;

    try {
        const data = await api.fetchUserProfile(user.id);
        if (!modalBody.isConnected) return;
        if (!data.success) throw new Error(data.message);

        const profile = data.profile || {};
        const notificationSettings = data.notification_settings || {};
        const universalExpiration = data.universal_expiration_settings || {};

        let expirationDateValue = '';
        let expirationTimeValue = '00:00';
        if (profile.expiration_date) {
            try {
                const expDate = new Date(profile.expiration_date);
                const year = expDate.getFullYear();
                const month = String(expDate.getMonth() + 1).padStart(2, '0');
                const day = String(expDate.getDate()).padStart(2, '0');
                expirationDateValue = `${year}-${month}-${day}`;
                // 🐛 CORREÇÃO: a hora vinha de `toLocaleTimeString('pt-BR', ...)`, mas
                // <input type="time"> exige sempre "HH:MM" em 24 horas. Noutro idioma
                // o resultado seria "11:30 PM" e o campo ficaria vazio. Construir a
                // partir dos getters locais (como a data, acima) é inequívoco em
                // qualquer idioma e evita as diferenças entre os ciclos h23/h24.
                const hours = String(expDate.getHours()).padStart(2, '0');
                const minutes = String(expDate.getMinutes()).padStart(2, '0');
                expirationTimeValue = `${hours}:${minutes}`;
            } catch (e) {}
        }

        // Criar estrutura de HTML limpa. Injeção de valores é feita por JS para evitar XSS de aspas.
        modalBody.innerHTML = `
            <div class="space-y-4">
                <div>
                    <label for="profileName" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.fullName}</label>
                    <input type="text" id="profileName" class="w-full p-2.5 text-sm bg-gray-50 border border-gray-300 text-gray-900 rounded-lg focus:ring-2 focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white transition-shadow">
                </div>
                <div id="telegram-field-container" class="${notificationSettings.telegram_enabled ? '' : 'hidden'}">
                    <label for="profileTelegram" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.telegramUser}</label>
                    <input type="text" id="profileTelegram" class="w-full p-2.5 text-sm bg-gray-50 border border-gray-300 text-gray-900 rounded-lg focus:ring-2 focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white transition-shadow">
                    <div class="flex flex-wrap gap-2 mt-2 text-xs">
                        ${data.telegram_confirmado_em ? `<span>${i18n.tgData} · ${formatarDataHora(data.telegram_confirmado_em)}</span>` : ''}
                        ${profile.telegram_user && user.telegram_estado !== 'vinculado' ? `<button type="button" class="btn tg-acao tg-secundaria w-full" data-telegram-admin="solicitar">${i18n.tgSolicitar}</button>` : ''}
                        ${profile.telegram_user || user.telegram_estado === 'pendente' ? `<button type="button" class="btn tg-acao tg-remover w-full" data-telegram-admin="remover">${i18n.tgRemover}</button>` : ''}
                    </div>
                </div>
                <div id="discord-field-container" class="${notificationSettings.discord_enabled ? '' : 'hidden'}">
                    <label for="profileDiscord" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.discordUserId}</label>
                    <input type="text" id="profileDiscord" class="w-full p-2.5 text-sm bg-gray-50 border border-gray-300 text-gray-900 rounded-lg focus:ring-2 focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white transition-shadow">
                </div>
                <!-- 🐛 CORREÇÃO: o número de telefone estava amarrado APENAS ao Webhook
                     genérico. Com a integração de WhatsApp, desligar o webhook escondia
                     o campo, impedindo o administrador de preencher o número — e sem
                     número não há notificação de WhatsApp nenhuma. O campo deve aparecer
                     se QUALQUER canal que use telefone estiver ativo. -->
                <div id="phone-field-container" class="${(notificationSettings.webhook_enabled || notificationSettings.whatsapp_enabled) ? '' : 'hidden'}">
                    <label for="profilePhone" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.phoneNumber}</label>
                    <input type="tel" id="profilePhone" class="w-full p-2.5 text-sm bg-gray-50 border border-gray-300 text-gray-900 rounded-lg focus:ring-2 focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white transition-shadow">
                </div>
                
                <div class="grid grid-cols-1 md:grid-cols-2 gap-4">
                    <div>
                        <label for="profileExpiration" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.expirationDate}</label>
                        <input type="date" id="profileExpiration" class="w-full p-2.5 text-sm bg-gray-50 border border-gray-300 text-gray-900 rounded-lg focus:ring-2 focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white transition-shadow">
                    </div>
                    <div id="expiration-time-container">
                        <label for="profileExpirationTime" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.blockTime}</label>
                        <input type="time" id="profileExpirationTime" class="w-full p-2.5 text-sm bg-gray-50 border border-gray-300 text-gray-900 rounded-lg focus:ring-2 focus:ring-blue-500 dark:bg-gray-800 dark:border-gray-600 dark:text-white disabled:opacity-50 transition-shadow" ${universalExpiration.enabled ? 'disabled' : ''}>
                        <p id="universal-time-notice" class="${universalExpiration.enabled ? '' : 'hidden'} text-xs font-semibold text-blue-600 dark:text-blue-500 mt-1">${i18n.universalTimeActive}: ${universalExpiration.time}</p>
                    </div>
                </div>
                
                <div class="flex items-center justify-between pt-4 border-t border-gray-200 dark:border-gray-700">
                    <label for="profileOverseerrAccess" class="text-sm font-bold text-gray-700 dark:text-gray-300 cursor-pointer">${i18n.overseerrAccess}</label>
                    <input type="checkbox" id="profileOverseerrAccess" class="form-checkbox h-5 w-5 rounded text-blue-500 focus:ring-blue-500" ${profile.overseerr_access ? 'checked' : ''}>
                </div>
                
                <div class="mt-4 pt-4 border-t border-gray-200 dark:border-gray-700/50">
                    <label class="block mb-2 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.renewSubscription}</label>
                    <div class="space-y-2">
                        <div class="flex items-center gap-2">
                            <input type="number" id="renew-months" aria-label="${i18n.renewMonths}" value="1" min="1" class="w-24 text-center bg-gray-50 border border-gray-300 dark:bg-gray-800 dark:border-gray-600 rounded-lg p-2 focus:ring-blue-500">
                            <button type="button" id="confirm-renew" class="btn bg-sky-600 hover:bg-sky-500 text-white flex-1 transition-colors">${i18n.addMonths}</button>
                        </div>
                        <button type="button" id="renew-same-day" class="btn bg-gray-600 hover:bg-gray-500 text-white w-full transition-colors">${i18n.renewSameDay}</button>
                    </div>
                </div>
                
                <div class="mt-4 pt-4 border-t border-gray-200 dark:border-gray-700/50">
                    <label class="block mb-2 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.manualActions}</label>
                    <button id="sendNotificationButton" class="btn users-primary w-full disabled:opacity-50 disabled:cursor-not-allowed" ${!profile.expiration_date ? 'disabled' : ''}>${i18n.sendExpirationNotification}</button>
                </div>
            </div>
        `;

        // Preenchimento seguro de valores para prevenir XSS
        modal.querySelector('#profileName').value = profile.name || '';
        modal.querySelector('#profileTelegram').value = profile.telegram_user || '';
        modal.querySelector('#profileDiscord').value = profile.discord_user_id || '';
        modal.querySelector('#profilePhone').value = profile.phone_number || '';
        modal.querySelector('#profileExpiration').value = expirationDateValue;
        modal.querySelector('#profileExpirationTime').value = expirationTimeValue;

        modal.querySelectorAll('[data-telegram-admin]').forEach(button => {
            button.onclick = async () => {
                const acao = button.dataset.telegramAdmin;
                if (!await confirmarTelegram(button, acao === 'remover' ? i18n.tgConfirmar : i18n.tgEnviar, i18n, acao === 'remover')) return;
                button.disabled = true;
                try {
                    const result = await api.administrarTelegram(user.id, acao, data.telegram_revisao, data.telegram_versao);
                    if (!result.success) throw new Error(i18n.syncError);
                    showToast(i18n.tgSucesso, 'success');
                    modal.classList.add('hidden');
                    document.dispatchEvent(new CustomEvent('data-refresh-requested'));
                } catch (error) {
                    showToast(i18n.syncError, 'error');
                } finally {
                    button.disabled = false;
                }
            };
        });
        const contatos = { name: '#profileName', phone_number: '#profilePhone', discord_user_id: '#profileDiscord' };
        for (const [campo, edicao] of Object.entries(rascunho)) {
            if (profile[campo] === edicao.antes) modal.querySelector(contatos[campo]).value = edicao.valor;
        }
        const recarregar = () => {
            const edicoes = {};
            for (const [campo, seletor] of Object.entries(contatos)) {
                const valor = modal.querySelector(seletor).value;
                if (valor !== (profile[campo] || '')) edicoes[campo] = { antes: profile[campo], valor };
            }
            showUserProfileModal(user, edicoes);
        };
        const expirationTimeInput = modal.querySelector('#profileExpirationTime');
        saveButton.disabled = false;
        saveButton.onclick = async () => {
            const dateValue = modal.querySelector('#profileExpiration').value;
            const timeValue = expirationTimeInput.value || '00:00';
            // 🐛 A data vai com o DESLOCAMENTO de quem está a escolhê-la.
            // Sem ele o servidor lia a hora de parede no fuso DELE — num
            // contentor sem `TZ` isso é UTC — e um administrador no Brasil que
            // escolhesse 23:59 gravava 20:59, via 20:59 ao reabrir e gravava
            // 17:59 à segunda vez. Três horas por gravação.
            const localDateTimeString = dateValue
                ? comDeslocamentoLocal(`${dateValue}T${timeValue}`)
                : null;
            
            const profileData = {};
            const fields = [
                ['name', '#profileName', true],
                ['telegram_user', '#profileTelegram', notificationSettings.telegram_enabled],
                ['discord_user_id', '#profileDiscord', notificationSettings.discord_enabled],
                ['phone_number', '#profilePhone', notificationSettings.webhook_enabled || notificationSettings.whatsapp_enabled]
            ];
            for (const [key, selector, enabled] of fields) {
                const value = modal.querySelector(selector).value.trim();
                if (enabled && value !== String(profile[key] || '').trim()) profileData[key] = value;
            }
            if (dateValue !== expirationDateValue || (dateValue && timeValue !== expirationTimeValue)) {
                profileData.expiration_datetime_local = localDateTimeString;
                profileData.version = data.expiration_version;
            }

            if ('telegram_user' in profileData && profile.telegram_user && !await confirmarTelegram(saveButton, i18n.tgConfirmar, i18n)) {
                saveButton.disabled = false;
                saveButton.focus();
                return;
            }
            const salvar = () => duranteEnvio(modal, async () => {
                if ('telegram_user' in profileData) {
                    profileData.telegram_revisao = data.telegram_revisao;
                    profileData.telegram_versao = data.telegram_versao;
                }
                const result = await api.updateUserProfile(user.id, profileData);
                showToast(result.success ? result.message : i18n.operationError, result.success ? 'success' : 'error');
                if (result.success) { 
                    modal.classList.add('hidden'); 
                    document.dispatchEvent(new CustomEvent('data-refresh-requested')); 
                }
            }, recarregar);
            if ('expiration_datetime_local' in profileData && profile.expiration_date) {
                showConfirmationModal({
                    title: i18n.expirationDate,
                    message: dateValue ? `${sanitizeHTML(dateValue)} · ${sanitizeHTML(timeValue)}<br>${i18n.replaceExpiry}` : i18n.clearExpiry,
                    confirmText: i18n.confirm, confirmClass: 'bg-red-700 text-white',
                    onConfirm: () => {
                        profileData.confirm_replace = true;
                        return salvar();
                    }
                });
            } else await salvar();
        };

        const acesso = modal.querySelector('#profileOverseerrAccess');
        acesso.onclick = event => {
            if (acesso.checked) return;
            event.preventDefault();
            showConfirmationModal({
                title: i18n.revokeRequests, message: sanitizeHTML(user.username),
                confirmClass: 'bg-red-700 text-white', confirmText: i18n.confirm,
                onConfirm: async () => {
                    acesso.checked = false;
                    await acesso.onchange({ target: acesso });
                }
            });
        };
        acesso.onchange = async (e) => {
            e.target.disabled = true;
            try {
                const result = await api.toggleOverseerr(user.id, e.target.checked);
                if (!result.success) throw new Error(result.message || i18n.syncError);
                showToast(result.message, 'success');
            } catch (error) {
                showToast(i18n.operationError, 'error');
                e.target.checked = !e.target.checked;
            } finally {
                e.target.disabled = false;
            }
        };

        const sendNotificationButton = modal.querySelector('#sendNotificationButton');
        if(sendNotificationButton) {
            sendNotificationButton.onclick = async () => {
                sendNotificationButton.disabled = true;
                const origText = sendNotificationButton.textContent;
                sendNotificationButton.textContent = i18n.sending || 'Enviando...';
                try {
                    const result = await api.notifyUser(user.id);
                    showToast(result.success ? result.message : i18n.operationError, result.success ? 'success' : 'error');
                } catch (error) {
                    showToast(i18n.operationError, 'error');
                } finally {
                    sendNotificationButton.textContent = origText;
                    sendNotificationButton.disabled = false;
                }
            };
        }

        const dataBase = modal.querySelector('#profileExpiration');
        const adicionar = modal.querySelector('#confirm-renew');
        const personalizada = () => dataBase.value && dataBase.value !== expirationDateValue;
        dataBase.oninput = () => { adicionar.textContent = personalizada() ? i18n.customMonths : i18n.addMonths; };

        const handleRenewal = (months, base) => {
            if (modal.inert || modal.getAttribute('aria-busy') === 'true') return;
            const pedido = { months, base, version: data.renewal_version };
            if (base === 'custom') pedido.base_date = dataBase.value;
            if (!expirationTimeInput.disabled && expirationTimeInput.value && expirationTimeInput.value !== expirationTimeValue) {
                pedido.expiration_time = expirationTimeInput.value;
            }
            const substituir = base !== 'expiry_date' && profile.expiration_date;
            const referencia = base === 'expiry_date' ? i18n.renewExpiry : pedido.base_date
                ? new Date(pedido.base_date + 'T12:00').toLocaleDateString(document.documentElement.lang || 'pt-BR')
                : i18n.renewToday;
            const resumo = i18n.renewSummary.replace('{months}', months).replace('{base}', sanitizeHTML(referencia));
            showConfirmationModal({
                title: i18n.renewSubscription,
                message: resumo + (substituir ? `<br><strong>${i18n.replaceExpiry}</strong>` : ''),
                confirmText: i18n.confirm,
                confirmClass: substituir ? 'bg-red-700 text-white' : 'bg-green-600 text-white',
                onConfirm: confirmacao => duranteEnvio(modal, async () => {
                    if (substituir) pedido.confirm_replace = true;
                    confirmacao.querySelector('#modalConfirm').textContent = i18n.renewProgress;
                    await registrarRenovacao(user, pedido);
                    modal.classList.add('hidden');
                }, recarregar, true)
            });
        };

        adicionar.onclick = () => {
            const meses = modal.querySelector('#renew-months');
            if (meses.reportValidity() && meses.value) handleRenewal(Number(meses.value), personalizada() ? 'custom' : 'today');
        };
        modal.querySelector('#renew-same-day').onclick = () => handleRenewal(1, 'expiry_date');

    } catch (error) {
        if (!modalBody.isConnected) return;
        modalBody.replaceChildren();
        pedirRecarga(modal, () => showUserProfileModal(user, rascunho), i18n.errorLoadingProfile);
    }
}

export function showExtendTrialModal(user) {
    const safeUsername = sanitizeHTML(user.username);
    let currentTrialEndDateFormatted = i18n.notAvailable || 'Não disponível';
    
    if (user.trial_end_date) {
        try {
            currentTrialEndDateFormatted = formatDateTime(user.trial_end_date);
        } catch (e) {}
    }

    const body = `
        <p class="mb-4 text-sm text-gray-600 dark:text-gray-400 bg-gray-50 dark:bg-gray-800/50 p-3 rounded-lg border border-gray-200 dark:border-gray-700">
            <span class="font-bold text-gray-800 dark:text-gray-200">${i18n.currentTrialEnds}:</span><br>
            ${currentTrialEndDateFormatted}
        </p>
        <div class="grid grid-cols-2 gap-4">
            <div>
                <label for="extend-trial-hours-modal" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.hours}</label>
                <input type="number" id="extend-trial-hours-modal" value="24" min="0" class="w-full text-center bg-gray-50 border border-gray-300 dark:bg-gray-800 dark:border-gray-600 rounded-lg p-2 focus:ring-blue-500">
            </div>
            <div>
                <label for="extend-trial-minutes-modal" class="block mb-1.5 text-sm font-bold text-gray-700 dark:text-gray-300">${i18n.minutes}</label>
                <input type="number" id="extend-trial-minutes-modal" value="0" min="0" step="15" class="w-full text-center bg-gray-50 border border-gray-300 dark:bg-gray-800 dark:border-gray-600 rounded-lg p-2 focus:ring-blue-500">
            </div>
        </div>
    `;

    const footer = `
        <button id="modalConfirmExtendTrial" class="btn bg-orange-600 hover:bg-orange-500 text-white w-full sm:w-auto transition-colors">${i18n.extendTrial}</button>
        <button id="modalCancelExtendTrial" class="${btnCancelClass}">${i18n.cancel}</button>
    `;
    
    const modal = createModal('extendTrialModal', `${i18n.extendTrialPeriod} - <span class="text-orange-600 dark:text-orange-500">${safeUsername}</span>`, body, footer);

    const confirmButton = modal.querySelector('#modalConfirmExtendTrial');
    modal.querySelector('#modalCancelExtendTrial').onclick = () => modal.classList.add('hidden');

    confirmButton.onclick = async () => {
        const hours = parseInt(modal.querySelector('#extend-trial-hours-modal').value) || 0; 
        const minutes = parseInt(modal.querySelector('#extend-trial-minutes-modal').value) || 0; 
        const extend_minutes = (hours * 60) + minutes; 

        if (isNaN(extend_minutes) || extend_minutes <= 0) {
            showToast(i18n.invalidExtensionDuration || 'Duração inválida.', 'error');
            return;
        }

        confirmButton.disabled = true;
        confirmButton.textContent = i18n.extending || 'Estendendo...';

        try {
            const result = await api.extendTrial(user.id, { extend_minutes });
            showToast(result.success ? result.message : i18n.operationError, result.success ? 'success' : 'error');
            if (result.success) {
                modal.classList.add('hidden');
                document.dispatchEvent(new CustomEvent('data-refresh-requested'));
            }
        } catch (error) {
            showToast(i18n.operationError, 'error');
        } finally {
            confirmButton.disabled = false;
            confirmButton.textContent = i18n.extendTrial;
        }
    };
}

export async function showPaymentHistoryModal(user) {
    const loadingHtml = `
        <div class="text-center py-10">
            <svg class="animate-spin h-8 w-8 text-blue-500 mx-auto" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path></svg>
            <p class="mt-4 text-gray-500 dark:text-gray-400 font-medium">${i18n.loadingHistory}</p>
        </div>`;
        
    const body = `<div id="paymentHistoryContainer" class="max-h-[60vh] overflow-y-auto pr-2 rounded-lg border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800/50">${loadingHtml}</div>`;
    const footer = `<button id="modalClose" class="${btnCancelClass} w-full">${i18n.close}</button>`;
    
    const modal = createModal('paymentHistoryModal', `${i18n.paymentHistory} - <span class="text-blue-600 dark:text-blue-500">${sanitizeHTML(user.username)}</span>`, body, footer);
    modal.querySelector('#modalClose').onclick = () => modal.classList.add('hidden');

    const container = modal.querySelector('#paymentHistoryContainer');
    
    try {
        const result = await api.fetchPaymentHistory(user.id);
        if (result.success && result.payments.length > 0) {
            container.innerHTML = `
                <table class="min-w-full divide-y divide-gray-200 dark:divide-gray-700">
                    <thead class="bg-gray-100 dark:bg-gray-900/80 sticky top-0 shadow-sm z-10">
                        <tr>
                            <th class="px-4 py-3 text-left text-xs font-bold text-gray-600 dark:text-gray-400 uppercase tracking-wider">${i18n.date}</th>
                            <th class="px-4 py-3 text-left text-xs font-bold text-gray-600 dark:text-gray-400 uppercase tracking-wider">${i18n.description}</th>
                            <th class="px-4 py-3 text-left text-xs font-bold text-gray-600 dark:text-gray-400 uppercase tracking-wider">${i18n.value}</th>
                            <th class="px-4 py-3 text-left text-xs font-bold text-gray-600 dark:text-gray-400 uppercase tracking-wider">${i18n.status}</th>
                        </tr>
                    </thead>
                    <tbody class="bg-white dark:bg-gray-800 divide-y divide-gray-200 dark:divide-gray-700">
                        ${result.payments.map(p => {
                            const screensLabel = p.screens > 1 ? i18n.screenPlural : i18n.screenSingular;
                            const desc = p.description || `${p.provider} - ${p.screens > 0 ? `${p.screens} ${screensLabel}` : (i18n.default || 'Padrão')}`;
                            const isOk = p.status === 'CONCLUIDA';
                            const badgeClass = isOk ? 'bg-green-100 text-green-800 dark:bg-green-900/50 dark:text-green-300' : 'bg-yellow-100 text-yellow-800 dark:bg-yellow-900/50 dark:text-yellow-300';
                            
                            return `
                                <tr class="hover:bg-gray-50 dark:hover:bg-gray-700/50 transition-colors">
                                    <td class="px-4 py-3 whitespace-nowrap text-sm text-gray-700 dark:text-gray-300">${formatDateTime(p.created_at)}</td>
                                    <td class="px-4 py-3 text-sm text-gray-800 dark:text-gray-200">${sanitizeHTML(desc)}</td>
                                    <td class="px-4 py-3 text-sm font-mono font-bold text-gray-900 dark:text-white">${p.value.toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' })}</td>
                                    <td class="px-4 py-3 text-sm"><span class="px-2.5 py-1 inline-flex text-xs leading-5 font-semibold rounded-full ${badgeClass}">${sanitizeHTML(p.status)}</span></td>
                                </tr>
                            `;
                        }).join('')}
                    </tbody>
                </table>
            `;
        } else {
            container.innerHTML = `<p class="text-gray-500 dark:text-gray-400 text-center py-8">${i18n.noPaymentsFound}</p>`;
        }
    } catch (error) {
        container.innerHTML = `<div class="text-center py-6 text-red-500"><svg class="w-12 h-12 mx-auto mb-2" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"></path></svg><p>${i18n.operationError}</p></div>`;
    }
}

export async function showReactivationModal(user) {
    const title = `${i18n.reactivateUserTitle} - <span class="text-green-600 dark:text-green-500">${sanitizeHTML(user.username)}</span>`;
    const body = `
        <p class="mb-4 text-sm text-gray-700 dark:text-gray-300">${i18n.selectLibsForReactivation.replace('{username}', `<strong class="text-gray-900 dark:text-white">${sanitizeHTML(user.username)}</strong>`)}</p>
        <div class="flex justify-end mb-2">
            <button type="button" id="modalSelectAllLibs" class="text-xs bg-gray-200 dark:bg-gray-700 text-gray-800 dark:text-gray-200 hover:bg-gray-300 dark:hover:bg-gray-600 px-3 py-1 rounded-md transition-colors">${i18n.selectAll}</button>
        </div>
        <div id="modalLibsContainer" class="max-h-48 overflow-y-auto bg-gray-50 dark:bg-gray-800 p-2 rounded-lg border border-gray-200 dark:border-gray-700 space-y-1 modal-body">
            ${state.allLibraries.map(lib => `
                <label class="flex items-center space-x-3 p-1.5 hover:bg-gray-200 dark:hover:bg-gray-700 rounded transition-colors cursor-pointer">
                    <input type="checkbox" class="library-checkbox form-checkbox h-4 w-4 bg-white dark:bg-gray-900 border-gray-300 dark:border-gray-500 rounded text-blue-500 focus:ring-blue-500 focus:ring-offset-0" value="${sanitizeHTML(lib.title)}">
                    <span class="text-sm text-gray-800 dark:text-gray-200">${sanitizeHTML(lib.title)}</span>
                </label>`).join('')}
        </div>`;
        
    const footer = `
        <button id="modalConfirm" class="btn bg-green-600 hover:bg-green-500 text-white w-full sm:w-auto transition-colors">${i18n.confirmReactivateButton}</button>
        <button id="modalCancel" class="${btnCancelClass}">${i18n.cancel}</button>`;

    const modal = createModal('reactivationModal', title, body, footer);

    const modalLibsContainer = modal.querySelector('#modalLibsContainer');
    const selectAllButton = modal.querySelector('#modalSelectAllLibs');
    const confirmButton = modal.querySelector('#modalConfirm');

    setupLibrarySelection(modalLibsContainer, selectAllButton);
    modal.querySelector('#modalCancel').onclick = () => modal.classList.add('hidden');

    confirmButton.onclick = async () => {
        const selectedLibraries = Array.from(modalLibsContainer.querySelectorAll('input:checked')).map(input => input.value);
        if (selectedLibraries.length === 0) {
            showToast(i18n.selectOneLibrary, 'error');
            return;
        }

        confirmButton.disabled = true;
        confirmButton.textContent = i18n.reactivating || 'Reativando...';

        try {
            const result = await api.reactivateUser(user.id, selectedLibraries);
            showToast(result.success ? result.message : i18n.operationError, result.success ? 'success' : 'error');
            if (result.success) {
                modal.classList.add('hidden');
                document.dispatchEvent(new CustomEvent('data-refresh-requested'));
            }
        } catch (error) {
            showToast(i18n.operationError, 'error');
        } finally {
            confirmButton.disabled = false;
            confirmButton.textContent = i18n.confirmReactivateButton;
        }
    };
}