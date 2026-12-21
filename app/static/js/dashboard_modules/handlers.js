import { deleteLog, clearAllLogs } from './api.js';
import { refreshAudit } from './terminations.js';
import { showToast } from '../utils.js';

export async function handleDeleteLog(logId) {
    try {
        const result = await deleteLog(logId);
        showToast(result.message, result.success ? 'success' : 'error');
        
        if (result.success) await refreshAudit();
    } catch (error) {
        showToast(error.message || 'Erro ao apagar log.', 'error');
    }
}

export async function handleClearAllLogs() {
    try {
        const result = await clearAllLogs();
        showToast(result.message, result.success ? 'success' : 'error');
        
        if (result.success) await refreshAudit(1);
    } catch (error) {
        showToast(error.message || 'Erro ao limpar logs.', 'error');
    }
}
