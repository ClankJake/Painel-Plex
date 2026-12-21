import { confirmarTelegram } from '../confirmacao_telegram.js';
import { conditional } from './conditional.js';
/**
 * Módulo de Handlers (Manipuladores de Eventos)
 * Contém a lógica que é executada em resposta às interações do utilizador na página de configurações.
 */

import * as dom from './dom.js';
import * as api from './api.js';
import * as ui from './ui.js';
import { i18n, urls } from './config.js';
import { initGamificationSubtabs, addLevelRow, loadSeasonStatus, handleManualSeasonReset } from './gamification.js';
import { prepare, watchChanges, channelChanged } from './changes.js';
import { initAuditListeners } from './audit.js';
import { ligarOuvintesDoSobre } from './about.js';
import { initApiKeys } from './api_keys.js';
import { showToast, fetchAPI, setButtonLoading, restoreButton as restoreButtonState, escapeHTML, copyToClipboard } from '../utils.js';
import { aguardarReinicio } from '../reinicio.js';

import { iniciarBoletim } from './boletim.js';
import { bindPlexPopup } from '../plex_popup.js';

async function handleTestGates2b() {
    const btn = document.getElementById('testGates2b');
    const resultado = document.getElementById('gates2b-test-result');
    const campo = document.getElementById('GATES2B_AUTH_TOKEN');

    setButtonLoading(btn, i18n.testing || 'Testando...');
    if (resultado) resultado.textContent = '';

    try {
        // Envia o valor ATUAL do campo, para o administrador poder validar a chave
        // antes de gravar. Se não tiver sido alterado (vem mascarado), o servidor
        // usa a chave já guardada.
        const result = await api.testGates2b({ auth_token: campo ? campo.value : '' });
        showToast(result.message, result.success ? 'success' : 'error');
        if (resultado) {
            resultado.textContent = result.message;
            resultado.className = `text-xs ${result.success ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400'}`;
        }
    } catch (error) {
        const msg = error.message || i18n.unknownError;
        showToast(msg, 'error');
        if (resultado) {
            resultado.textContent = msg;
            resultado.className = 'text-xs text-red-600 dark:text-red-400';
        }
    } finally {
        restoreButtonState(btn);
    }
}


async function handleSyncProfiles() {
    const btn = document.getElementById('syncProfilesButton');
    const resultado = document.getElementById('sync-profiles-result');
    setButtonLoading(btn, i18n.importing || 'Importando...');
    if (resultado) resultado.textContent = '';
    try {
        const r = await api.syncProfiles({});
        showToast(r.message, r.success ? 'success' : 'error');
        if (resultado) {
            resultado.textContent = r.message;
            resultado.className = `text-xs ${r.success ? 'text-green-600 dark:text-green-400' : 'text-red-600 dark:text-red-400'}`;
        }
    } catch (error) {
        const msg = error.message || i18n.unknownError;
        showToast(msg, 'error');
        if (resultado) { resultado.textContent = msg; resultado.className = 'text-xs text-red-600 dark:text-red-400'; }
    } finally {
        restoreButtonState(btn);
    }
}


function segredoHex(bytes) {
    return Array.from(crypto.getRandomValues(new Uint8Array(bytes)), b => b.toString(16).padStart(2, '0')).join('');
}

/**
 * Sub-abas internas das mensagens (Assinatura / Pedidos).
 *
 * Usa delegação num único listener no documento em vez de um listener por
 * botão: os painéis das notificações são construídos pelo servidor, mas assim
 * a lógica continua a funcionar se algum bloco vier a ser gerado por JS.
 */
function initMessageSubtabs() {
    document.addEventListener('click', (e) => {
        const btn = e.target.closest('.msg-subtab-button');
        if (!btn) return;

        const nav = btn.closest('[data-msg-group]');
        const grupo = nav?.dataset.msgGroup;
        const alvo = btn.dataset.msgTab;
        if (!grupo || !alvo) return;

        // Só mexe nos botões e painéis DESTE canal — cada canal tem o seu par.
        nav.querySelectorAll('.msg-subtab-button').forEach(button => {
            button.classList.toggle('active', button === btn);
            button.setAttribute('aria-pressed', String(button === btn));
        });

        document.querySelectorAll(`.msg-subtab-panel[data-msg-group="${grupo}"]`).forEach(panel => {
            panel.classList.toggle('hidden', panel.dataset.msgPanel !== alvo);
        });
    });
}

// --- WHATSAPP ---

/**
 * O campo de payload JSON personalizado só faz sentido no provedor 'custom':
 * nos restantes o formato do corpo é fixo e definido pela própria API.
 */
function syncWhatsappProviderFields() {
    const control = document.getElementById('WHATSAPP_PROVIDER');
    const provider = control?.value;
    conditional(control, document.getElementById('whatsapp-custom-payload-wrapper'), provider === 'custom');
    conditional(control, document.getElementById('whatsapp-auto-campos'), provider !== 'custom');
    for (const dica of document.querySelectorAll('[data-provedor-auto]')) {
        dica.classList.toggle('hidden', dica.dataset.provedorAuto !== provider);
    }
}

async function handleTestWhatsapp() {
    if (channelChanged('WHATSAPP_')) return showToast('Salve as configurações do WhatsApp antes de testar.', 'info');
    const btn = document.getElementById('testWhatsapp');
    const phone = document.getElementById('whatsapp-test-phone')?.value.trim();

    setButtonLoading(btn, i18n.testing || 'Testando...');
    try {
        const result = await api.testWhatsapp({ phone: phone || null });
        showToast(result.message, result.success ? 'success' : 'error');
    } catch (error) {
        showToast(error.message || i18n.unknownError, 'error');
    } finally {
        restoreButtonState(btn);
    }
}

// Estes testes usam as credenciais já gravadas no servidor.
async function handleTestPush() {
    if (channelChanged('PUSH_')) return showToast('Salve as configurações de push antes de testar.', 'info');
    const btn = document.getElementById('testPush');
    setButtonLoading(btn, i18n.testing || 'Testando...');
    try {
        const result = await api.testPush();
        showToast(result.message, result.success ? 'success' : 'error');
    } catch (error) {
        showToast(error.message || i18n.unknownError, 'error');
    } finally {
        restoreButtonState(btn);
    }
}

// --- HANDLERS DE BACKUP E RESTAURO ---

function formatBytes(bytes) {
    if (!bytes) return '0 KB';
    const kb = bytes / 1024;
    if (kb < 1024) return `${kb.toFixed(1)} KB`;
    return `${(kb / 1024).toFixed(2)} MB`;
}

function formatBackupDate(isoString) {
    try {
        return new Date(isoString).toLocaleString();
    } catch {
        return isoString;
    }
}

async function loadBackupList() {
    const container = document.getElementById('backupList');
    if (!container) return;

    try {
        const result = await api.backupList();
        const backups = result.backups || [];

        if (backups.length === 0) {
            container.innerHTML = `<p class="text-xs text-gray-400 dark:text-gray-500">${i18n.noBackupsYet || 'Nenhum backup automático ainda. Ative o backup automático acima, ou use "Baixar Backup Agora" para gerar um agora mesmo.'}</p>`;
            return;
        }

        container.innerHTML = backups.map(b => `
            <div class="flex items-center justify-between gap-3 bg-white dark:bg-gray-900/50 border border-gray-200 dark:border-gray-700/50 rounded-lg px-3 py-2">
                <div class="min-w-0">
                    <p class="text-sm font-medium text-gray-800 dark:text-gray-200 truncate">${escapeHTML(b.filename)}</p>
                    <p class="text-xs text-gray-400 dark:text-gray-500">${formatBackupDate(b.created_at)} · ${formatBytes(b.size_bytes)}</p>
                </div>
                <div class="flex items-center gap-1 flex-shrink-0">
                    <a href="${urls.backupDownloadStored.replace('__FILENAME__', encodeURIComponent(b.filename))}" title="${i18n.download || 'Baixar'}" class="p-2 rounded-full text-gray-500 hover:bg-emerald-100 dark:hover:bg-emerald-500/20 dark:text-emerald-400 transition-colors">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"></path></svg>
                    </a>
                    <button type="button" data-filename="${escapeHTML(b.filename)}" class="backup-delete-btn p-2 rounded-full text-gray-500 hover:bg-red-100 dark:hover:bg-red-500/20 dark:text-red-400 transition-colors" title="${i18n.delete || 'Apagar'}">
                        <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"></path></svg>
                    </button>
                </div>
            </div>
        `).join('');

        container.querySelectorAll('.backup-delete-btn').forEach(btn => {
            btn.addEventListener('click', () => handleDeleteBackup(btn.dataset.filename));
        });
    } catch (error) {
        // A mensagem de erro pode vir do servidor: escapamos antes de a inserir como HTML.
        container.innerHTML = `<p class="text-xs text-red-500">${i18n.errorLoadingBackups || 'Falha ao carregar a lista de backups.'}: ${escapeHTML(error.message)}</p>`;
    }
}

async function handleDeleteBackup(filename) {
    if (!confirm(`${i18n.confirmDeleteBackup || 'Apagar este backup permanentemente?'}\n\n${filename}`)) return;
    try {
        await api.backupDelete(filename);
        showToast(i18n.backupDeleted || 'Backup removido.', 'success');
        loadBackupList();
    } catch (error) {
        showToast(`${i18n.errorGeneric || 'Erro'}: ${error.message}`, 'error');
    }
}

function handleBackupDownloadNow(button) {
    if (!urls.backupDownloadNow) return;
    setButtonLoading(button, i18n.generatingBackup || 'Gerando o backup...');

    // Navega diretamente para a rota GET: o navegador trata o download nativamente
    // (o servidor responde com Content-Disposition: attachment). Não usamos fetchAPI
    // aqui porque a resposta é um ficheiro binário (ZIP), não JSON.
    window.location.href = urls.backupDownloadNow;

    // Não há callback de conclusão de download via navegação direta, então
    // apenas devolvemos o botão ao normal após um curto período.
    setTimeout(() => {
        restoreButtonState(button);
        loadBackupList();
    }, 2500);
}

async function handleBackupRestore(file) {
    if (!file) return;

    // ⚠️ Ação destrutiva e irreversível: dupla confirmação antes de prosseguir.
    const firstConfirm = confirm(
        (i18n.confirmRestoreStep1 || 'ATENÇÃO: Isto vai SUBSTITUIR o config.json e os bancos de dados atuais pelos dados do arquivo de backup selecionado.\n\nTodos os dados criados depois desse backup (novos usuários, pagamentos, etc.) serão PERDIDOS.\n\nA aplicação será reiniciada automaticamente em seguida.\n\nDeseja continuar?')
    );
    if (!firstConfirm) return;

    const confirmationWord = (i18n.restoreConfirmationWord || 'RESTAURAR').toUpperCase();
    const typed = prompt(
        (i18n.confirmRestoreStep2 || `Para confirmar esta ação irreversível, digite "${confirmationWord}" (sem aspas):`)
    );
    if ((typed || '').trim().toUpperCase() !== confirmationWord) {
        showToast(i18n.restoreCancelled || 'Restauro cancelado.', 'info');
        return;
    }

    const restoreBtn = document.getElementById('backupRestoreButton');
    setButtonLoading(restoreBtn, i18n.restoring || 'Restaurando...');

    try {
        const formData = new FormData();
        formData.append('file', file);

        // Upload multipart: não pode passar por fetchAPI (que só envia JSON).
        const response = await fetch(urls.backupRestore, { method: 'POST', body: formData });
        const data = await response.json();

        if (!response.ok || !data.success) {
            throw new Error(data.message || `HTTP ${response.status}`);
        }

        showToast(data.message || (i18n.restoreSuccess || 'Backup restaurado! A aplicação vai reiniciar...'), 'success');

        // A aplicação reinicia sozinha no servidor (SIGTERM controlado), mas o
        // processo antigo ainda responde enquanto não sai — recarregar por
        // tempo mostrava o painel de ANTES do restauro. Esperamos que a marca
        // do arranque mude.
        aguardarReinicio({
            url: urls.systemStatus,
            bootId: data.boot_id,
            aoVoltar: () => window.location.reload(),
        });
    } catch (error) {
        showToast(`${i18n.restoreFailed || 'Falha ao restaurar'}: ${error.message}`, 'error');
        restoreButtonState(restoreBtn);
    }
}

async function handleSaveSettings(event, scope = 'all') {
    event.preventDefault();
    const button = scope === 'bulk' ? dom.saveBulkTemplatesButton : dom.saveButton;
    let request;
    try {
        request = prepare(scope);
        if (!request) return false;
        if (!Object.keys(request.body).length) return scope === 'telegram' || scope === 'whatsapp';
        setButtonLoading(button, i18n.saving || 'Salvando...');
        const result = await api.saveSettings(request.body);
        if (!result?.success) throw new Error(result?.message || i18n.unknownError);
        request.confirm();
        showToast(result.message, result.warning ? 'warning' : 'success');
        return true;
    } catch (error) {
        showToast(error.message || i18n.unknownError, 'error');
        return false;
    } finally {
        if (request) {
            restoreButtonState(button);
            request.finish();
        }
    }
}

async function connectChannel(event, button, scope) {
    if (button.disabled) return;
    button.setAttribute('aria-busy', 'true');
    button.disabled = true;
    if (scope === 'telegram') {
        setButtonLoading(button, i18n.saving || 'Salvando...');
        ui.sincronizarAutoatendimento();
    }
    try {
        if (await handleSaveSettings(event, scope)) {
            const result = await fetchAPI(button.dataset.url, 'POST', {});
            showToast(result.message, result.success === false ? 'error' : 'success');
            return result.success !== false;
        }
    } catch (error) {
        showToast(error.message, 'error');
    } finally {
        if (scope === 'telegram') restoreButtonState(button);
        button.removeAttribute('aria-busy');
        ui.sincronizarAutoatendimento();
    }
}

async function handleTestConnection(button, endpoint, payloadBuilder) {
    if (!button) return;

    setButtonLoading(button, i18n.testing || 'Testando...');

    try {
        const apiFunction = api[endpoint];
        if (typeof apiFunction !== 'function') {
            throw new Error(`Função da API desconhecida: ${endpoint}`);
        }
        const result = await apiFunction(payloadBuilder());
        showToast(result.message, result.success ? 'success' : 'error');
    } catch (error) {
        showToast(error.message || i18n.unknownError, 'error');
    } finally {
        restoreButtonState(button);
    }
}

// --- INICIALIZAÇÃO DE LISTENERS ---

export function initializeEventListeners() {
    watchChanges();
    iniciarBoletim();
    const diagnostico = document.getElementById('diagnostico-telegram');
    diagnostico?.addEventListener('click', async () => {
        const resultado = document.getElementById('resultado-telegram');
        setButtonLoading(diagnostico, i18n.testing || 'Verificando...');
        const erro = resultado.querySelector('[data-erro]');
        erro.classList.add('hidden');
        try {
            const resposta = await fetch(diagnostico.dataset.url, { method: 'POST', cache: 'no-store' });
            if (!resposta.ok) throw new Error();
            const dados = await resposta.json();
            for (const dd of resultado.querySelectorAll('[data-campo]')) {
                const chave = dd.dataset.campo;
                dd.textContent = chave === 'verificado' ? new Date(dados[chave]).toLocaleString(document.documentElement.lang || 'pt-BR') : dados[chave] ?? '—';
            }
            conditional(diagnostico, resultado.querySelector('dl'), true);
            conditional(diagnostico, resultado.querySelector('[data-reconectar]'), dados.reconectar);
            conditional(diagnostico, resultado.querySelector('[data-fila]'), dados.fila);
        } catch {
            for (const painel of resultado.querySelectorAll('dl,[data-reconectar],[data-fila]')) {
                conditional(diagnostico, painel, false);
            }
            erro.textContent = diagnostico.dataset.falha;
            erro.classList.remove('hidden');
        } finally {
            restoreButtonState(diagnostico);
        }
    });
    const conectarBot = document.getElementById('conectar-auto-bot');
    const atualizar = document.getElementById('atualizar-telegram');
    const conectar = async event => {
        if (await connectChannel(event, conectarBot, 'telegram') && diagnostico.closest('details').open) {
            diagnostico.click();
        }
    };
    conectarBot?.addEventListener('click', conectar);
    atualizar?.addEventListener('click', async event => {
        if (await confirmarTelegram(atualizar, atualizar.dataset.confirmar, atualizar.dataset, false)) {
            await conectar(event);
        }
    });
    document.getElementById('AUTO_BOT_TRIAL')?.addEventListener('change', ui.sincronizarAutoatendimento);
    for (const atendimento of document.querySelectorAll('[data-agente]')) {
        const agente = document.getElementById(atendimento.dataset.agente);
        agente.addEventListener('change', ui.sincronizarAutoatendimento);
        atendimento.addEventListener('change', ui.sincronizarAutoatendimento);
    }
    if (dom.form) dom.form.addEventListener('submit', handleSaveSettings);
    
    if (dom.saveBulkTemplatesButton) {
        dom.saveBulkTemplatesButton.addEventListener('click', e => handleSaveSettings(e, 'bulk'));
    }
    

    const diagnose = document.getElementById('diagnoseTautulli');
    diagnose?.addEventListener('click', async () => {
        const output = document.getElementById('tautulli-diagnostics');
        output.replaceChildren();
        setButtonLoading(diagnose, i18n.testing);
        try {
            const data = await fetchAPI(diagnose.dataset.url, 'POST', {
                url: document.getElementById('TAUTULLI_URL').value,
                api_key: document.getElementById('TAUTULLI_API_KEY').value
            });
            for (const check of data.results) {
                const row = document.createElement('li');
                row.textContent = check.operation + ' · ' + check.result;
                output.append(row);
            }
        } catch (error) {
            showToast(error.message, 'error');
        } finally {
            restoreButtonState(diagnose);
        }
    });

    if (dom.testTautulliButton) {
        dom.testTautulliButton.addEventListener('click', () => handleTestConnection(dom.testTautulliButton, 'testTautulli', () => ({ 
            url: document.getElementById('TAUTULLI_URL')?.value, 
            api_key: document.getElementById('TAUTULLI_API_KEY')?.value 
        })));
    }
    
    if (dom.testJellyfinButton) {
        dom.testJellyfinButton.addEventListener('click', () => handleTestConnection(dom.testJellyfinButton, 'testJellyfin', () => ({
            url: document.getElementById('JELLYFIN_URL')?.value,
            api_key: document.getElementById('JELLYFIN_API_KEY')?.value
        })));
    }

    if (dom.testOverseerrButton) {
        dom.testOverseerrButton.addEventListener('click', () => handleTestConnection(dom.testOverseerrButton, 'testOverseerr', () => ({ 
            url: document.getElementById('OVERSEERR_URL')?.value, 
            api_key: document.getElementById('OVERSEERR_API_KEY')?.value 
        })));
    }
    
    bindPlexPopup({
        button: dom.reauthPlexButton, urls, i18n,
        onSuccess: ui.fetchAndDisplayPlexServers,
        onError(message) {
            document.getElementById('plex-error').textContent = message;
        }
    });
    if (dom.languageSelector) {
        dom.languageSelector.addEventListener('change', () => {
            switch (dom.languageSelector.value) {
                case 'pt_BR':
                    window.location.assign('/language/pt_BR');
                    break;
                case 'en':
                    window.location.assign('/language/en');
                    break;
            }
        });
    }
    dom.logLevelSelector?.addEventListener('change', ui.changeLogLevel);
    if (dom.toggleLogsButton) dom.toggleLogsButton.addEventListener('click', () => ui.toggleLogUpdates());
    if (dom.clearLogsButton) dom.clearLogsButton.addEventListener('click', ui.clearLogs);
    if (dom.efiUseMtlsCheckbox) dom.efiUseMtlsCheckbox.addEventListener('change', ui.toggleHmacSection);
    
    const aplicarGowa = document.getElementById('aplicar-webhook-gowa');
    aplicarGowa?.addEventListener('click', event => connectChannel(event, aplicarGowa, 'whatsapp'));
    const segredoWa = document.getElementById('WHATSAPP_WEBHOOK_SECRET');
    const copiarWa = document.getElementById('copiar-segredo-whatsapp');
    segredoWa?.addEventListener('input', () => {
        copiarWa.disabled = !segredoWa.value || segredoWa.value === '*'.repeat(Number(segredoWa.dataset.originalLength || 0));
    });
    document.getElementById('gerar-segredo-whatsapp')?.addEventListener('click', () => {
        segredoWa.value = segredoHex(32);
        segredoWa.type = 'text';
        segredoWa.dispatchEvent(new Event('input', { bubbles: true }));
    });
    copiarWa?.addEventListener('click', async () => {
        const copiado = await copyToClipboard(segredoWa.value);
        if (copiado) showToast('Segredo copiado.', 'success');
        else {
            segredoWa.type = 'text';
            segredoWa.select();
            showToast('Copie o segredo selecionado.', 'info');
        }
    });

    if (dom.generateHmacButton) {
        dom.generateHmacButton.addEventListener('click', () => {
            // Gera um HASH hexadecimal seguro aleatório
            const randomString = segredoHex(20);
            if(dom.hmacInput) {
                dom.hmacInput.type = 'text';
                dom.hmacInput.value = randomString;
                dom.hmacInput.dispatchEvent(new Event('input', { bubbles: true }));
                // Animação de feedback para mostrar que gerou
                dom.hmacInput.classList.add('ring-2', 'ring-green-500', 'bg-green-50', 'dark:bg-green-900/30');
                setTimeout(() => dom.hmacInput.classList.remove('ring-2', 'ring-green-500', 'bg-green-50', 'dark:bg-green-900/30'), 500);
            }
        });
    }

    if (dom.mainTabsSelect) {
        dom.mainTabsSelect.addEventListener('change', ui.handleTabsSelectChange);
    }

    // --- Backup e Restauro ---
    const backupDownloadNowButton = document.getElementById('backupDownloadNowButton');
    if (backupDownloadNowButton) {
        backupDownloadNowButton.addEventListener('click', () => handleBackupDownloadNow(backupDownloadNowButton));
    }

    const backupRestoreButton = document.getElementById('backupRestoreButton');
    const backupRestoreFileInput = document.getElementById('backupRestoreFileInput');
    if (backupRestoreButton && backupRestoreFileInput) {
        backupRestoreButton.addEventListener('click', () => backupRestoreFileInput.click());
        backupRestoreFileInput.addEventListener('change', (e) => {
            const file = e.target.files && e.target.files[0];
            handleBackupRestore(file);
            e.target.value = ''; // permite selecionar o mesmo ficheiro de novo, se necessário
        });
    }

    if (document.getElementById('backupList')) {
        loadBackupList();
    }

    document.getElementById('testGates2b')?.addEventListener('click', handleTestGates2b);
    document.getElementById('syncProfilesButton')?.addEventListener('click', handleSyncProfiles);

    // Sub-abas Assinatura / Pedidos dentro de cada canal de notificação
    initMessageSubtabs();

    // --- WhatsApp ---
    document.getElementById('testWhatsapp')?.addEventListener('click', handleTestWhatsapp);
    document.getElementById('testPush')?.addEventListener('click', handleTestPush);
    const waProvider = document.getElementById('WHATSAPP_PROVIDER');
    if (waProvider) {
        waProvider.addEventListener('change', syncWhatsappProviderFields);
        syncWhatsappProviderFields();
    }

    // --- Chaves de API ---
    // Listadas no arranque, porque o cartão está visível na aba Geral e uma
    // lista vazia não diz se ainda não carregou.
    initApiKeys();

    // --- Auditoria ---
    // ⚠️ Os ouvintes ficam ligados já; a LISTA só é buscada quando a aba abre
    // (ver `handleTabChange`), como o polling dos logs. Carregá-la aqui era
    // mais um pedido a cada abertura das Configurações, para uma aba que
    // quase sempre ninguém abre.
    initAuditListeners();

    // --- Sobre ---
    // Mesma divisão da auditoria: o ouvinte do botão fica ligado já, o
    // conteúdo só é buscado quando a aba abre.
    ligarOuvintesDoSobre();

    // --- Gamificação: sub-abas, editor de níveis e temporadas de XP ---
    initGamificationSubtabs();
    document.getElementById('xp-level-add-btn')?.addEventListener('click', addLevelRow);

    const seasonResetBtn = document.getElementById('xp-season-reset-btn');
    if (seasonResetBtn) {
        seasonResetBtn.addEventListener('click', () => handleManualSeasonReset(urls, fetchAPI, showToast));
        loadSeasonStatus(urls, fetchAPI);
    }

    document.querySelectorAll('.show-help-button').forEach(button => button.addEventListener('click', () => dom.helpModal?.classList.remove('hidden')));
    if (dom.closeHelpModalButton) dom.closeHelpModalButton.addEventListener('click', () => dom.helpModal?.classList.add('hidden'));

    // Configuração da navegação por abas delegada à UI
    ui.setupTabNavigation(dom.mainTabs, dom.mainTabContent, '.tab-content');
    ui.setupTabNavigation(dom.plexTabs, dom.plexTabContent, '.sub-tab-content');
    ui.setupTabNavigation(dom.paymentTabs, dom.paymentTabContent, '.sub-tab-content');
    ui.setupTabNavigation(dom.notificationTabs, dom.notificationTabContent, '.sub-tab-content');
    ui.setupTabNavigation(dom.comunicacoesTabs, dom.comunicacoesTabContent, '.sub-tab-content');
}
