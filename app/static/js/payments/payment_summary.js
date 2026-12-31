const currency = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' });
export const money = cents => currency.format(cents / 100);
export const cents = value => Math.round(Number(value) * 100);

export function paymentSummary(price, amount, credit) {
    for (const [id, value] of [['coupon-line', Math.max(0, price - credit - amount)], ['credit-line', credit]]) {
        const line = document.getElementById(id);
        line.classList.toggle('hidden', value <= 0);
        line.querySelector('dd').textContent = '− ' + money(value);
    }
    document.getElementById('payment-total').textContent = money(amount);
    document.getElementById('original-price').textContent = money(price);
}

export function chooseProvider(providers, i18n, generate) {
    const names = { EFI: i18n.payWithEfi, MERCADOPAGO: i18n.payWithMp, GATES2B: i18n.payWithGates2b };
    const keys = Object.keys(names).filter(key => providers?.[key.toLowerCase()]);
    if (keys.length === 1) return generate(keys[0]);
    if (!keys.length) return;
    const dialog = document.getElementById('providerChoiceModal');
    document.getElementById('provider-options').replaceChildren(...keys.map(provider => {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.provider = provider;
        button.textContent = names[provider];
        button.className = 'w-full rounded-xl px-4 py-3 bg-emerald-700 hover:bg-emerald-800 text-white font-semibold';
        button.onclick = () => { dialog.close(); generate(provider); };
        return button;
    }));
    dialog.showModal();
}

export const operationKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, '0')).join('');
