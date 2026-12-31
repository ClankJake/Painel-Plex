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
