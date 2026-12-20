// A visibilidade e o foco mudam imediatamente. O CSS só acompanha a interação.
const pending = new WeakMap();

export function conditional(control, panel, visible, attribute = false) {
    if (!control || !panel) return;
    const hidden = attribute ? panel.hidden : panel.classList.contains('hidden');
    if (!visible && panel.contains(document.activeElement)) control.focus({preventScroll:true});
    if (hidden === visible && control.form && !control.form.hidden &&
        panel.getAnimations && window.matchMedia('(prefers-reduced-motion: no-preference)').matches) {
        // Uma reversão substitui a operação anterior. Cancelamento e duração
        // zero também liberam o atributo, sem depender de transitionend.
        const token = {};
        pending.set(panel, token);
        panel.dataset.disclosureAnimating = '';
        requestAnimationFrame(async () => {
            if (pending.get(panel) !== token) return;
            const transitions = panel.getAnimations().filter(a => a.transitionProperty);
            await Promise.allSettled(transitions.map(a => a.finished));
            if (pending.get(panel) === token) {
                delete panel.dataset.disclosureAnimating;
                pending.delete(panel);
            }
        });
    }
    panel.inert = !visible;
    panel.setAttribute('aria-hidden', String(!visible));
    if (attribute) panel.hidden = !visible;
    else panel.classList.toggle('hidden', !visible);
}
