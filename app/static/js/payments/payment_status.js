// Os campos explícitos prevalecem. Respostas antigas não traziam os indicadores.
export function paymentState(data, received = false) {
    const { status, financial_confirmed: paid, applied, requires_review: review } = data;
    if (review) return 'review';
    if (status === 'CONCLUIDA' && paid !== false && applied !== false && applied !== null) return 'done';
    if (status === 'REVERTIDO' || applied === true) return 'review';
    if (paid || received || (status === 'PROCESSANDO' && paid === undefined)) {
        return ['FALHOU', 'EXPIRADA', 'CANCELADA'].includes(status) ? 'review' : 'received';
    }
    if (status === 'PROCESSANDO' || status === 'CONCLUIDA' || data.uncertain) return 'checking';
    if (['EXPIRADA', 'CANCELADA', 'FALHOU'].includes(status)) return status;
    if (status === 'ATIVA' && !data.unavailable) return 'pending';
    return 'unknown';
}
