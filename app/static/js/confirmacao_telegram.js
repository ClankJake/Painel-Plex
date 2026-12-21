import { createModal, escapeHTML } from './utils.js';

let aberto = false;

export function confirmarTelegram(origem, mensagem, rotulos, remover = true) {
    if (aberto) return false;
    aberto = true;
    const modal = createModal('confirmationModal', 'Telegram', escapeHTML(mensagem), `
        <button type="button" class="btn tg-acao tg-secundaria" data-voltar></button>
        <button type="button" class="btn tg-acao ${remover ? 'tg-remover' : 'tg-primaria'}" data-confirmar></button>`);
    const voltar = modal.querySelector('[data-voltar]');
    const confirmar = modal.querySelector('[data-confirmar]');
    voltar.textContent = rotulos.cancel;
    confirmar.textContent = rotulos.confirm;
    modal.classList.add('z-[70]');
    const dialogo = modal.querySelector('.modal-content');
    dialogo.setAttribute('role', 'alertdialog');
    dialogo.setAttribute('aria-modal', 'true');
    dialogo.setAttribute('aria-label', 'Telegram');
    dialogo.querySelector('.modal-body').id = 'telegram-aviso';
    dialogo.setAttribute('aria-describedby', 'telegram-aviso');
    voltar.focus();

    return new Promise(resolve => {
        const eventos = new AbortController();
        const { signal } = eventos;
        function fechar(aceitou) {
            eventos.abort();
            modal.classList.add('hidden');
            modal.classList.remove('z-[70]');
            aberto = false;
            origem.focus({ preventScroll: true });
            resolve(aceitou);
        }
        modal.addEventListener('click', e => {
            if (e.target === modal || e.target === voltar || e.target === confirmar) fechar(e.target === confirmar);
        }, { signal });
        // O perfil administrativo pode continuar aberto por baixo deste diálogo.
        document.addEventListener('keydown', e => {
            if (!['Tab', 'Escape'].includes(e.key)) return;
            e.preventDefault();
            e.stopImmediatePropagation();
            if (e.key === 'Escape') fechar(false);
            else (document.activeElement === voltar ? confirmar : voltar).focus();
        }, { capture: true, signal });
    });
}
