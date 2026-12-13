import { buildPinCheckUrl } from './utils.js';

// A janela intermediária pode falhar antes de enviar o PIN. Observar o fechamento
// desde a abertura e finalizar todas as tentativas pelo mesmo caminho.
export function bindPlexPopup({ button, urls, i18n, onSuccess, onError }) {
    if (!button) return;
    const cancel = document.getElementById('cancel-plex');
    const label = button.querySelector('span');
    const initial = label.textContent;
    let current;

    function stop(message) {
        if (!current) return;
        const { popup, controller, timer, deadline } = current;
        current = null;
        clearTimeout(timer);
        clearTimeout(deadline);
        controller.abort();
        popup.close();
        button.disabled = false;
        label.textContent = initial;
        cancel.hidden = true;
        if (message) onError(message);
    }

    async function check(attempt) {
        if (current !== attempt) return;
        const { popup, checkUrl, controller } = attempt;
        if (!checkUrl) {
            if (popup.closed) return stop(i18n.popupClosed);
        } else {
            // Há navegadores que fecham a janela logo após autorizar. Consultar
            // uma última vez antes de interpretar o fechamento como cancelamento.
            try {
                const response = await fetch(checkUrl, { signal: controller.signal, cache: 'no-store' });
                const data = await response.json();
                if (current !== attempt) return;
                if (response.ok && data.success) {
                    stop();
                    button.disabled = true;
                    label.textContent = i18n.activating || i18n.signingIn;
                    try {
                        await onSuccess(data);
                    } catch (error) {
                        onError(error.message || i18n.authCheckError);
                    } finally {
                        button.disabled = false;
                        label.textContent = initial;
                    }
                    return;
                }
                if (data.message === 'auth_denied') return stop(data.error || i18n.authDenied);
                if (!response.ok || data.message !== 'pending') return stop(i18n.authCheckError);
                if (popup.closed) return stop(i18n.popupClosed);
            } catch {
                if (current === attempt) stop(i18n.authCheckError);
                return;
            }
        }
        attempt.timer = setTimeout(() => check(attempt), checkUrl ? 3000 : 500);
    }

    window.addEventListener('message', event => {
        if (!current || event.source !== current.popup || event.origin !== location.origin || current.checkUrl) return;
        const data = event.data;
        if (data?.type === 'plexAuthError') return stop(i18n.authCheckError);
        if (data?.type !== 'plexAuthPin' || !data.pin_id || !data.client_id) return;
        current.checkUrl = buildPinCheckUrl(urls.checkPlexPin, data.client_id, data.pin_id);
    });
    button.addEventListener('click', () => {
        if (current || button.disabled) return;
        onError('');
        let popup;
        try {
            popup = window.open(urls.redirectToAuth, 'plexAuth', 'width=800,height=700,scrollbars=yes,resizable=yes');
        } catch {
            return onError(i18n.popupBlocked);
        }
        if (!popup) return onError(i18n.popupBlocked);
        button.disabled = true;
        label.textContent = i18n.waitingAuth;
        cancel.hidden = false;
        current = {
            popup,
            controller: new AbortController(),
            deadline: setTimeout(() => stop(i18n.popupExpired), 300000)
        };
        check(current);
    });
    cancel.addEventListener('click', () => stop());
    window.addEventListener('pagehide', () => stop());
}
