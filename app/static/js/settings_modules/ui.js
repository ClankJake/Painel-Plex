import { conditional } from './conditional.js';
import { initAchievements } from './achievements.js';
/**
 * Módulo de UI (Interface do Utilizador)
 * Responsável por todas as manipulações diretas do DOM, como preencher formulários,
 * atualizar a exibição de logs e gerir a navegação por abas.
 */

import * as dom from './dom.js';
import * as api from './api.js';
import { i18n, fieldMap } from './config.js';
import { trackSettings, trackOnlineMedia } from './changes.js';
import { initSearch } from './navigation.js';
import { showToast, escapeHTML, fetchAPI } from '../utils.js';
import { setupXP, renderLevelEditor, renderResetMonthsGrid, atualizarCamposDeRecompensa } from './gamification.js';
import { loadOnlineMediaSources } from './online_media.js';
import { carregar as carregarAuditoria } from './audit.js';
import { carregarSobre } from './about.js';

let logIntervalId = null;
let lastLogContent = ""; // Evita re-renderizações desnecessárias e pulos no scroll

/**
 * Carrega as configurações da API e preenche o formulário.
 */
export async function loadSettings() {
    const retry = document.getElementById('retry-settings');
    const message = document.getElementById('load-message');
    retry.hidden = true;
    message.textContent = 'Carregando configurações…';
    try {
        const config = await api.getSettings();
        if (!config || typeof config.APP_TITLE !== 'string' || !config.SCREEN_PRICES) {
            throw new Error('A resposta do painel está incompleta.');
        }
        initAchievements(config, fieldMap);
        setupXP(config, fieldMap);
        populateForm(config);
        populateTabsSelect();
        syncTabsSelect();
        renderLevelEditor(config.XP_LEVEL_TABLE);
        renderResetMonthsGrid(config.XP_RESET_MONTHS);

        // Ajusta a visibilidade do payload personalizado ao provedor já gravado.
        document.getElementById('WHATSAPP_PROVIDER')?.dispatchEvent(new Event('change'));
        trackSettings(config);
        initSearch();
        loadOnlineMediaSources().then(trackOnlineMedia);
        document.getElementById('settings-load').hidden = true;
        dom.form.hidden = false;
    } catch {
        message.textContent = 'Não foi possível carregar as configurações. Confira a conexão.';
        retry.hidden = false;
        retry.onclick = loadSettings;
    }
}

export function sincronizarAutoatendimento() {
    for (const atendimento of document.querySelectorAll('[data-agente]')) {
        const agente = document.getElementById(atendimento.dataset.agente);
        atendimento.disabled = !agente.checked;
        if (atendimento.disabled) atendimento.checked = false;
        const conectar = document.getElementById(atendimento.dataset.conectar);
        const podeConectar = atendimento.id === 'AUTO_BOT_ENABLED' ? agente.checked : atendimento.checked;
        conectar.disabled = !podeConectar || conectar.getAttribute('aria-busy') === 'true';
        if (atendimento.id === 'AUTO_BOT_ENABLED') {
            const teste = document.getElementById('AUTO_BOT_TRIAL');
            document.getElementById('atualizar-telegram').disabled = conectar.disabled;
            conditional(agente, document.getElementById('telegram-assinatura'), agente.checked);
            conditional(atendimento, document.getElementById('telegram-menu'), atendimento.checked);
            conditional(teste, document.getElementById('telegram-teste'), teste.checked);
        }
    }
}

export function populateForm(config) {
    for (const [id, field] of Object.entries(fieldMap)) {
        const el = document.getElementById(id);
        if (el) {
            const key = field.key || id;
            if (field.type === 'price') {
                el.value = (config.SCREEN_PRICES && config.SCREEN_PRICES[field.key]) || '';
            } else if (field.type === 'checkbox') {
                el.checked = config[key] !== undefined ? config[key] : field.default;
            } else if (field.type === 'password') {
                const secretInfo = config[key];
                if (secretInfo && secretInfo.is_set && secretInfo.length > 0) {
                    el.value = '*'.repeat(secretInfo.length);
                    el.dataset.originalLength = secretInfo.length;
                } else {
                    el.value = '';
                    el.dataset.originalLength = '0';
                }
            } else {
                el.value = config[key] !== undefined ? config[key] : field.default;
            }
        }
    }
    if (dom.logLevelSelector && !dom.logLevelSelector.dataset.savedLevel) {
        const selector = dom.logLevelSelector;
        selector.value = config.LOG_LEVEL || 'INFO';
        if (!selector.value) selector.value = 'INFO';
        selector.dataset.savedLevel = selector.value;
        selector.disabled = false;
    }
    sincronizarAutoatendimento();
    for (const campo of document.querySelectorAll('[data-mensagem-bot]')) {
        campo.value = config.AUTO_BOT_MESSAGES?.[campo.dataset.mensagemBot] || '';
        campo.disabled = false;
    }
    for (const campo of document.querySelectorAll('[data-mensagem-whatsapp]')) {
        campo.value = config.WHATSAPP_AUTO_MESSAGES?.[campo.dataset.mensagemWhatsapp] || '';
        campo.disabled = false;
    }
    const segredoWa = document.getElementById('WHATSAPP_WEBHOOK_SECRET');
    if (segredoWa) {
        segredoWa.type = 'password';
        document.getElementById('copiar-segredo-whatsapp').disabled = true;
    }
    atualizarCamposDeRecompensa();
    carregarBibliotecasDoTeste();
    toggleHmacSection();
}

let consultaBibliotecas = 0;

async function carregarBibliotecasDoTeste() {
    const paineis = Array.from(document.querySelectorAll('[data-bibliotecas-teste]'));
    if (!paineis.length) return;
    const consulta = ++consultaBibliotecas;
    const requisicao = fetchAPI(paineis[0].dataset.url);
    await Promise.all(paineis.map(painel => preencherBibliotecas(painel, consulta, requisicao)));
}

async function preencherBibliotecas(painel, consulta, requisicao) {
    const campo = painel.querySelector('input[type="hidden"]');
    const lista = painel.querySelector('[data-lista]');
    const estado = painel.querySelector('[data-estado]');
    const repetir = painel.querySelector('[data-recarregar]');
    const selecionadas = campo.value.split('\n').map(nome => nome.trim()).filter(Boolean);
    campo.disabled = true;
    lista.replaceChildren();
    repetir.classList.add('hidden');
    estado.textContent = 'Carregando bibliotecas…';
    repetir.onclick = () => preencherBibliotecas(painel, consulta, fetchAPI(painel.dataset.url));
    try {
        const { libraries } = await requisicao;
        if (consulta !== consultaBibliotecas) return;
        if (!libraries.length) throw new Error();
        const nomes = new Map(libraries.map(nome => [nome.toLowerCase(), nome]));
        const ativas = new Set(selecionadas.map(nome => nome.toLowerCase()));
        for (const nome of selecionadas) {
            if (!nomes.has(nome.toLowerCase())) nomes.set(nome.toLowerCase(), nome);
        }
        for (const [chave, nome] of nomes) {
            const item = painel.querySelector('template').content.cloneNode(true);
            item.querySelector('[data-nome]').textContent = libraries.includes(nome) ? nome : nome + ' (indisponível)';
            const checkbox = item.querySelector('input');
            checkbox.value = nome;
            checkbox.checked = ativas.has(chave);
            lista.append(item);
        }
        lista.onchange = () => {
            campo.value = Array.from(lista.querySelectorAll('input:checked'), el => el.value).join('\n');
        };
        campo.disabled = false;
        estado.textContent = '';
    } catch {
        if (consulta !== consultaBibliotecas) return;
        estado.textContent = 'Nenhuma biblioteca disponível. Verifique a conexão com o servidor de mídia.';
        repetir.classList.remove('hidden');
    }
}

export async function changeLogLevel() {
    const selector = dom.logLevelSelector;
    const level = selector.value;
    selector.disabled = true;
    try {
        const result = await api.saveSettings({ LOG_LEVEL: level });
        if (!result.success) throw new Error(result.message);
        selector.dataset.savedLevel = level;
        showToast(`Nível de log alterado para ${level}.`, 'success');
    } catch (error) {
        selector.value = selector.dataset.savedLevel;
        showToast(error.message || 'Falha ao alterar o nível de log.', 'error');
    } finally {
        selector.disabled = false;
    }
}

export async function fetchAndDisplayPlexServers() {
    dom.serverSelectionContainer.classList.remove('hidden');
    dom.serverSelectionContainer.innerHTML = `
        <div class="flex items-center justify-center py-4 text-yellow-500">
            <svg class="animate-spin h-5 w-5 mr-3" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" fill="none"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path></svg>
            <p class="text-sm font-medium text-gray-500 dark:text-gray-400">${i18n.fetchingServers || 'Procurando servidores...'}</p>
        </div>`;

    try {
        const data = await api.getPlexServers();
        if (data.success && data.servers.length > 0) {
            let serverHtml = `
                <div class="bg-gray-50 dark:bg-gray-800/50 p-4 rounded-xl border border-gray-200 dark:border-gray-700/50 mt-4">
                    <label class="block text-sm font-bold text-gray-700 dark:text-gray-300 mb-2">${i18n.selectNewServer || 'Selecione o Servidor'}</label>
                    <div class="relative">
                        <select id="server-selector" class="block w-full pl-3 pr-10 py-2.5 text-base rounded-lg border-gray-300 focus:outline-none focus:ring-2 focus:ring-yellow-500 focus:border-yellow-500 sm:text-sm dark:bg-gray-900 dark:border-gray-600 dark:text-white transition-shadow cursor-pointer appearance-none">`;
            
            data.servers.forEach(server => {
                server.connections.forEach(conn => {
                    const type = conn.local ? 'LAN' : 'WAN';
                    const protocol = conn.uri.startsWith('https://') ? 'SSL' : 'HTTP';
                    serverHtml += `<option value="${escapeHTML(conn.uri)}">${escapeHTML(server.name)} — ${escapeHTML(conn.uri)} [${type} / ${protocol}]</option>`;
                });
            });
            
            serverHtml += `
                        </select>
                        <div class="pointer-events-none absolute inset-y-0 right-0 flex items-center px-3 text-gray-500">
                            <svg class="h-4 w-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7"></path></svg>
                        </div>
                    </div>
                    <button type="button" id="confirm-server-selection" class="mt-4 w-full sm:w-auto btn bg-green-600 hover:bg-green-500 text-white font-bold py-2 px-4 rounded-lg shadow-sm transition-colors">
                        ${i18n.confirmServer || 'Confirmar Servidor'}
                    </button>
                </div>`;
                
            dom.serverSelectionContainer.innerHTML = serverHtml;

            const serverSelector = document.getElementById('server-selector');
            const confirmButton = document.getElementById('confirm-server-selection');

            confirmButton.addEventListener('click', async () => {
                const selectedUrl = serverSelector.value;
                serverSelector.disabled = confirmButton.disabled = dom.reauthPlexButton.disabled = true;
                confirmButton.innerHTML = `<svg class="animate-spin h-4 w-4 mr-2 inline" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" fill="none"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path></svg> ${i18n.saving || 'Salvando...'}`;
                try {
                    const result = await api.saveSettings({ plex_url: selectedUrl, plex_token: data.token });
                    showToast(result.message, result.success ? 'success' : 'error');
                    if (result.success) {
                        document.getElementById('plex_url_display').value = selectedUrl;
                        dom.serverSelectionContainer.replaceChildren();
                        dom.serverSelectionContainer.classList.add('hidden');
                    }
                } catch (error) {
                    showToast(error.message, 'error');
                } finally {
                    dom.reauthPlexButton.disabled = false;
                    serverSelector.disabled = false;
                    if (dom.serverSelectionContainer.querySelector('#confirm-server-selection')) {
                        confirmButton.disabled = false;
                        confirmButton.textContent = i18n.confirmServer || 'Confirmar Servidor';
                    }
                }
            });
        } else {
            dom.serverSelectionContainer.innerHTML = `
                <div class="bg-yellow-50 dark:bg-yellow-900/20 p-4 rounded-xl border border-yellow-200 dark:border-yellow-800/50 mt-4 text-yellow-700 dark:text-yellow-400 text-sm">
                    ${escapeHTML(data.message || i18n.noServersFound)}
                </div>`;
        }
    } catch (e) {
        dom.serverSelectionContainer.innerHTML = `
            <div class="bg-red-50 dark:bg-red-900/20 p-4 rounded-xl border border-red-200 dark:border-red-800/50 mt-4 text-red-600 dark:text-red-400 text-sm">
                ${i18n.errorGeneric} ${escapeHTML(e.message)}
            </div>`;
    }
}

// Formato atual dos logs: "2026-09-01 19:18:47 | ERROR   | services.stream_manager | mensagem"
const LOG_LINE_REGEX = /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d{3})?) \| (\w+)\s*\| ([^|]+?) \| ([\s\S]*)$/;

const LOG_LEVEL_STYLES = {
    CRITICAL: { line: 'text-red-400', badge: 'bg-red-900/50 text-red-200 px-1.5 py-0.5 rounded-md font-bold text-xs' },
    ERROR:    { line: 'text-red-400/90', badge: 'text-red-500 font-bold' },
    WARNING:  { line: 'text-yellow-200/80', badge: 'text-yellow-400 font-bold' },
    INFO:     { line: 'text-gray-300', badge: 'text-blue-400 font-bold' },
    DEBUG:    { line: 'text-gray-500', badge: 'text-gray-400 font-semibold' }
};

const escapeLogHtml = (text) => text.replace(/[&<>"']/g, m => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
})[m]);

/**
 * Formata uma linha de log para adicionar cores baseadas no nível de severidade e syntax highlighting.
 */
function formatLogLine(line) {
    if (!line) return '';

    // Linhas de continuação ("  ↳ ficheiro.py:281 (funcao)") — o detalhe técnico
    // de um erro. Ficam recuadas e discretas para não competir com a mensagem.
    if (/^\s+↳/.test(line)) {
        return `<div class="text-gray-500 font-mono text-xs leading-relaxed pl-10 mb-0.5 break-words">${escapeLogHtml(line.trim())}</div>`;
    }

    const parsed = line.match(LOG_LINE_REGEX);

    if (parsed) {
        const [, timestamp, level, source, message] = parsed;
        const style = LOG_LEVEL_STYLES[level] || LOG_LEVEL_STYLES.INFO;

        return `<div class="${style.line} font-mono text-sm leading-relaxed mb-0.5 break-words">` +
            `<span class="text-gray-500/80 mr-2 border-r border-gray-700/50 pr-2">${escapeLogHtml(timestamp)}</span>` +
            `<span class="${style.badge} mr-2">${escapeLogHtml(level)}</span>` +
            `<span class="text-gray-500 mr-2">${escapeLogHtml(source.trim())}</span>` +
            `${escapeLogHtml(message)}</div>`;
    }

    // Fallback para linhas noutro formato (logs antigos, saída de bibliotecas).
    let escapedLine = escapeLogHtml(line);
    let wrapperClass = 'text-gray-300';

    for (const [level, style] of Object.entries(LOG_LEVEL_STYLES)) {
        if (escapedLine.includes(level)) {
            wrapperClass = style.line;
            escapedLine = escapedLine.replace(level, `<span class="${style.badge}">${level}</span>`);
            break;
        }
    }

    escapedLine = escapedLine.replace(/^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d{3})?)/,
        '<span class="text-gray-500/80 mr-2 border-r border-gray-700/50 pr-2">$1</span>');

    return `<div class="${wrapperClass} font-mono text-sm leading-relaxed mb-0.5 break-words">${escapedLine}</div>`;
}

async function fetchLogs() {
    try {
        const data = await api.getLogs();
        if (data.success) {
            // OPTIMIZAÇÃO: Só atualiza o DOM e força o scroll se o texto do log for diferente.
            // Isso permite que o utilizador consiga ler/fazer scroll para cima sem o texto saltar a cada 5s.
            if (data.logs !== lastLogContent) {
                lastLogContent = data.logs;
                const formattedLogs = data.logs.split('\n').map(formatLogLine).join('');
                
                dom.logDisplay.innerHTML = formattedLogs;
                dom.logDisplay.scrollTop = dom.logDisplay.scrollHeight;
            }
        } else {
            dom.logDisplay.innerHTML = `<span class="text-red-400">${i18n.errorLoadingLogs || 'Erro'}: ${escapeHTML(data.message)}</span>`;
        }
    } catch (e) {
        dom.logDisplay.innerHTML = `<span class="text-red-400">${i18n.connectionError || 'Falha de Conexão'}: ${escapeHTML(e.message)}</span>`;
    }
}

export function toggleLogUpdates() {
    if (logIntervalId) {
        clearInterval(logIntervalId);
        logIntervalId = null;
        dom.toggleLogsButton.textContent = i18n.startUpdates || 'Iniciar Atualizações Auto';
        dom.toggleLogsButton.classList.replace('bg-yellow-600', 'bg-green-600');
        dom.toggleLogsButton.classList.replace('hover:bg-yellow-500', 'hover:bg-green-500');
    } else {
        fetchLogs();
        logIntervalId = setInterval(fetchLogs, 5000);
        dom.toggleLogsButton.textContent = i18n.stopUpdates || 'Parar Atualizações Auto';
        dom.toggleLogsButton.classList.replace('bg-green-600', 'bg-yellow-600');
        dom.toggleLogsButton.classList.replace('hover:bg-green-500', 'hover:bg-yellow-500');
    }
}

export async function clearLogs() {
    dom.clearLogsButton.disabled = true;
    dom.toggleLogsButton.disabled = true; 
    try {
        const result = await api.clearLogs();
        if (result.success) {
            lastLogContent = "";
            dom.logDisplay.innerHTML = `<span class="text-gray-500 italic">Logs apagados com sucesso. Aguardando novos eventos...</span>`;
        }
        showToast(result.message, result.success ? 'success' : 'error');
    } catch (error) {
        showToast(`${i18n.errorGeneric}: ${error.message}`, 'error');
    } finally {
        dom.clearLogsButton.disabled = false;
        dom.toggleLogsButton.disabled = false; 
    }
}

export function toggleHmacSection() {
    if (dom.efiUseMtlsCheckbox && dom.efiHmacSection) {
        conditional(dom.efiUseMtlsCheckbox, dom.efiHmacSection, !dom.efiUseMtlsCheckbox.checked);
    }
}

/**
 * Configura a navegação entre abas.
 */
export function setupTabNavigation(navElement, contentContainer, contentSelector) {
    if (!navElement || !contentContainer) return;
    for (const button of navElement.querySelectorAll('button[data-tab], button[data-subtab]')) {
        button.setAttribute('aria-pressed', String(button.classList.contains('active')));
    }
    navElement.addEventListener('click', (e) => {
        const button = e.target.closest('button[data-tab], button[data-subtab]');
        if (button) {
            handleTabChange(button, navElement, contentContainer, contentSelector);
        }
    });
}

function handleTabChange(clickedButton, navElement, contentContainer, contentSelector) {
    const isSubtab = clickedButton.dataset.subtab;
    const tabId = isSubtab || clickedButton.dataset.tab;
    const prefix = isSubtab ? 'subtab-' : 'tab-';

    // Remove estado ativo de todos os botões no grupo de navegação
    navElement.querySelectorAll('.tab-button, button[data-subtab]').forEach(btn => {
        btn.setAttribute('aria-pressed', String(btn === clickedButton));
        btn.classList.remove('active', 'bg-white', 'dark:bg-gray-700', 'text-gray-900', 'dark:text-white', 'shadow-sm', 'ring-1', 'ring-gray-200', 'dark:ring-gray-600');
        if (!btn.classList.contains('text-gray-500')) {
            btn.classList.add('text-gray-500', 'dark:text-gray-400'); // Devolve o aspeto apagado
        }
    });
    
    // Aplica aspeto "Premium" de ativo ao botão clicado
    clickedButton.classList.remove('text-gray-500', 'dark:text-gray-400');
    clickedButton.classList.add('active', 'bg-white', 'dark:bg-gray-700', 'text-gray-900', 'dark:text-white', 'shadow-sm', 'ring-1', 'ring-gray-200', 'dark:ring-gray-600');

    // Esconde todos os conteúdos
    contentContainer.querySelectorAll(contentSelector).forEach(content => {
        content.classList.add('hidden');
        content.classList.remove('active');
    });
    
    // Mostra o conteúdo específico
    const contentElement = document.getElementById(`${prefix}${tabId}`);
    if (contentElement) {
        if (isSubtab && navElement.scrollWidth > navElement.clientWidth) {
            clickedButton.scrollIntoView({ block: 'nearest', inline: 'center' });
        }
        contentElement.classList.remove('hidden');
        contentElement.classList.add('active'); // Opcional se usar Tailwind fade-in animations
    }

    // Gestão inteligente do Polling de Logs (Só faz polling se a aba de logs estiver aberta)
    if (tabId === 'logs' && !isSubtab) {
        if (!logIntervalId) toggleLogUpdates(); 
    } else if (!isSubtab) {
        if (logIntervalId) toggleLogUpdates(); 
    }

    // A auditoria é buscada ao ABRIR a aba, e não no arranque da página: é uma
    // lista que quase ninguém abre, e um pedido por cada visita às
    // Configurações seria trabalho para nada. Não faz polling — ao contrário
    // dos logs, o que aqui entra não muda enquanto se está a olhar.
    if (tabId === 'auditoria' && !isSubtab) {
        carregarAuditoria(true);
    }

    // A aba "Sobre" segue a mesma regra, por duas razões: um dos pedidos dela
    // sai para a internet (a release no GitHub), e o que ela mostra não muda
    // enquanto a página está aberta. Ao contrário da auditoria, não se
    // recarrega a cada abertura — a versão instalada não muda sozinha, e o
    // botão "Verificar atualizações" está ali para quem quiser insistir.
    if (tabId === 'sobre' && !isSubtab) {
        carregarSobre();
    }

    if (!isSubtab) sincronizarBarraDeGravacao(contentElement);

    if (!isSubtab) syncTabsSelect();
}

function sincronizarBarraDeGravacao(contentElement) {
    if (!dom.saveBar) return;
    const somenteLeitura = contentElement?.dataset?.somenteLeitura === 'true';
    dom.saveBar.classList.toggle('hidden', somenteLeitura || contentElement?.dataset?.salvamentoAutomatico === 'true');
}

/**
 * Preenche as opções do select dropdown em ecrãs móveis baseando-se nas abas de Desktop.
 */
export function populateTabsSelect() {
    if (!dom.mainTabsSelect || !dom.mainTabs) return;

    dom.mainTabsSelect.innerHTML = ''; 
    dom.mainTabs.querySelectorAll('.tab-button').forEach(button => {
        const option = document.createElement('option');
        option.value = button.dataset.tab;
        // Pega o texto da span ignorando o ícone SVG
        const span = button.querySelector('span');
        option.textContent = span ? span.textContent : button.textContent;
        dom.mainTabsSelect.appendChild(option);
    });
}

export function syncTabsSelect() {
    if (!dom.mainTabsSelect || !dom.mainTabs) return;
    const activeButton = dom.mainTabs.querySelector('button[data-tab].active');
    if (activeButton) {
        dom.mainTabsSelect.value = activeButton.dataset.tab;
    }
}

export function handleTabsSelectChange(event) {
    const selectedTabId = event.target.value;
    const correspondingButton = dom.mainTabs.querySelector(`button[data-tab="${selectedTabId}"]`);
    if (correspondingButton) {
        handleTabChange(correspondingButton, dom.mainTabs, dom.mainTabContent, '.tab-content');
    }
}
