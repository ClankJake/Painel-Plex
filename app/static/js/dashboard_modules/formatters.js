// Funções puras de formatação de dados
import { state } from './config.js';
import { formatarDataHora } from '../utils.js';

/**
 * Obtém as cores do gráfico com base no tema (claro/escuro).
 * @returns {object} - Objeto com cores para texto, grades, etc.
 */
export function getChartColors() {
    const isDark = document.documentElement.classList.contains('dark');
    return {
        textColor: isDark ? '#E5E7EB' : '#1F2937',
        gridColor: isDark ? 'rgba(255, 255, 255, 0.1)' : 'rgba(0, 0, 0, 0.1)',
        tooltipBg: isDark ? '#1F2937' : '#FFFFFF',
        barColor: 'rgba(34, 197, 94, 0.6)',
        barBorderColor: 'rgba(22, 163, 74, 1)',
        doughnutColors: ['#22C55E', '#EF4444'], // green, red
    };
}

/**
 * Formata um número como moeda BRL.
 * @param {number} value - O valor a ser formatado.
 * @returns {string} - O valor formatado como R$ 0,00.
 */
export function formatCurrency(value) {
    return (value || 0).toLocaleString('pt-BR', { style: 'currency', currency: 'BRL' });
}

/**
 * Formata milissegundos em uma string de tempo HH:MM:SS ou MM:SS.
 * @param {number} ms - Milissegundos.
 * @returns {string} - Tempo formatado.
 */
export function formatTime(ms) {
    if (typeof ms !== 'number' || ms < 0) {
        return '00:00';
    }
    const totalSeconds = Math.floor(ms / 1000);
    const hours = Math.floor(totalSeconds / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;

    if (hours > 0) {
        return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
    }
    return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

let relativeTime;
const timeUnits = [['year', 31536000], ['month', 2592000], ['day', 86400], ['hour', 3600], ['minute', 60]];

/**
 * Formata uma data para "tempo atrás" (ex: "5min atrás").
 * @param {Date} date - O objeto Date.
 * @returns {string} - String de tempo relativo.
 */
export function formatTimeAgo(date) {
    const seconds = Math.trunc((date - Date.now()) / 1000);
    if (!Number.isFinite(seconds)) return '';
    relativeTime ??= new Intl.RelativeTimeFormat(document.documentElement.lang || 'pt-BR', { numeric: 'auto' });
    for (const [unit, size] of timeUnits) {
        if (Math.abs(seconds) >= size) return relativeTime.format(Math.trunc(seconds / size), unit);
    }
    return relativeTime.format(Math.abs(seconds) < 5 ? 0 : seconds, 'second');
}

/**
 * Formata uma data como "dd/mm/aaaa hh:mm" no idioma da interface.
 * Usada na Auditoria de Cortes: o "há X minutos" diz há quanto tempo foi, mas
 * não diz QUANDO — e era essa a informação que se perdia quando o título do
 * filme/série era longo e empurrava a hora para fora do ecrã.
 *
 * 📌 A implementação mudou-se para `utils.js`, onde vivem os helpers
 * partilhados: havia três cópias disto e elas não concordavam no formato nem
 * no que fazer com uma data em falta. O nome fica aqui para os chamadores
 * desta página não terem de mudar.
 *
 * @param {Date|string|number} date
 * @returns {string} - Data e hora formatadas.
 */
export const formatDateTime = (date) => formatarDataHora(date);

/**
 * Escapa texto vindo do Plex (nomes de utilizador, títulos, plataformas) antes
 * de o injetar via innerHTML.
 * @param {string} text - O texto a escapar.
 * @returns {string} - Texto seguro para HTML.
 */
export function escapeHtml(text) {
    if (text === null || text === undefined) return '';
    return String(text).replace(/[&<>"']/g, m => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
    })[m]);
}

/**
 * Mapeia códigos de razão de terminação para texto legível.
 * @param {string} reason - O código da razão.
 * @returns {string} - O texto legível.
 */
export function getReasonText(reason) {
    const { i18n } = state;
    switch (reason) {
        case 'limit_exceeded':
            return i18n.reasonLimitExceeded;
        // O corte não foi do painel: foi o plugin do servidor a recusar o
        // pedido da mídia. Dizê-lo evita a pergunta "mas eu não cortei ninguém".
        case 'plugin_limit_blocked':
            return i18n.reasonPluginLimitBlocked;
        case 'blocked_manual':
            return i18n.reasonBlockedManual;
        case 'blocked_expired':
            return i18n.reasonBlockedExpired;
        case 'blocked_trial_expired':
            return i18n.reasonBlockedTrialExpired;
        default:
            if (reason && reason.startsWith('blocked')) { // Catch-all
                return i18n.reasonBlocked;
            }
            return reason || 'Desconhecido'; // Fallback
    }
}

