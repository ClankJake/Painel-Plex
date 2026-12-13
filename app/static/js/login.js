import { lerConfiguracaoDoScript } from './utils.js';
import { bindPlexPopup } from './plex_popup.js';

const { urls, i18n, config } = lerConfiguracaoDoScript('login-script');
const form = document.getElementById('credentials-form');
const flash = document.getElementById('flash-container');

function redirect(data) {
    if (!data.redirect_url) throw new Error(i18n.authCheckError);
    // Só o destino de conta definido pelo servidor pode substituir a página
    // inicial. A reativação, a configuração e os demais fluxos têm prioridade.
    location.assign(data.action === 'login' && config.accountReturn ? config.accountReturn : data.redirect_url);
}

if (form) {
    const username = document.getElementById('login-username');
    const password = document.getElementById('login-password');
    const toggle = document.getElementById('toggle-password');
    const caps = document.getElementById('caps-lock');
    const button = document.getElementById('credentials-submit');
    const error = document.getElementById('credentials-error');

    function busy(value) {
        form.setAttribute('aria-busy', String(value));
        button.disabled = toggle.disabled = username.readOnly = password.readOnly = value;
        document.getElementById('credentials-spinner').classList.toggle('hidden', !value);
        document.getElementById('credentials-submit-text').textContent = value ? i18n.signingIn : i18n.signIn;
    }

    function reveal(visible) {
        password.type = visible ? 'text' : 'password';
        document.getElementById('icon-eye').classList.toggle('hidden', visible);
        document.getElementById('icon-eye-off').classList.toggle('hidden', !visible);
        toggle.setAttribute('aria-pressed', String(visible));
        toggle.setAttribute('aria-label', visible ? i18n.hidePassword : i18n.showPassword);
    }
    toggle.addEventListener('click', () => {
        reveal(password.type === 'password');
        password.focus();
    });
    password.addEventListener('keyup', e => { caps.hidden = !e.getModifierState('CapsLock'); });
    password.addEventListener('blur', () => { caps.hidden = true; });
    form.addEventListener('input', () => {
        error.textContent = '';
        username.removeAttribute('aria-invalid');
        password.removeAttribute('aria-invalid');
    });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (button.disabled) return;
        const name = username.value.trim();
        flash.replaceChildren();
        error.textContent = '';
        if (!name || !password.value) {
            const field = !name ? username : password;
            field.setAttribute('aria-invalid', 'true');
            field.focus();
            error.textContent = i18n.credentialsRequired;
            return;
        }

        reveal(false);
        busy(true);
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 30000);
        try {
            const response = await fetch(urls.loginCredentials, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ username: name, password: password.value }),
                signal: controller.signal
            });
            const data = await response.json().catch(() => null);
            if (response.ok && data?.success) {
                password.value = '';
                redirect(data);
                return;
            }
            error.textContent = data?.error || data?.message || (response.status === 429 ? i18n.tooMany : i18n.authCheckError);
        } catch {
            error.textContent = i18n.authCheckError;
        } finally {
            clearTimeout(timer);
        }
        busy(false);
        password.value = '';
        password.focus();
    });
    window.addEventListener('pageshow', event => {
        if (event.persisted) {
            busy(false);
            reveal(false);
            password.value = '';
        }
    });
} else {
    bindPlexPopup({
        button: document.getElementById('login-button'), urls, i18n, onSuccess: redirect,
        onError(message) {
            flash.replaceChildren();
            document.getElementById('plex-error').textContent = message;
        }
    });
}
