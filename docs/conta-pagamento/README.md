# Minha Conta e portal de pagamento

As capturas usam as páginas Flask do projeto com respostas simuladas no Chromium.
Os nomes, preços e recibos são exemplos da suíte. Os QR Codes contêm apenas
texto de teste e não podem ser pagos.

| Página | Celular claro | Celular escuro | Desktop claro | Desktop escuro |
| --- | --- | --- | --- | --- |
| Minha Conta | [390 × 844](conta-resumo-390-claro.png) | [390 × 844](conta-resumo-390-escuro.png) | [1366 × 768](conta-resumo-1366-claro.png) | [1366 × 768](conta-resumo-1366-escuro.png) |
| PIX na conta | [390 × 844](conta-pix-390-claro.png) | [390 × 844](conta-pix-390-escuro.png) | [1366 × 768](conta-pix-1366-claro.png) | [1366 × 768](conta-pix-1366-escuro.png) |
| Portal | [390 × 844](portal-resumo-390-claro.png) | [390 × 844](portal-resumo-390-escuro.png) | [1366 × 768](portal-resumo-1366-claro.png) | [1366 × 768](portal-resumo-1366-escuro.png) |
| PIX no portal | [390 × 844](portal-pix-390-claro.png) | [390 × 844](portal-pix-390-escuro.png) | [1366 × 768](portal-pix-1366-claro.png) | [1366 × 768](portal-pix-1366-escuro.png) |

## Como repetir

Com os requisitos de desenvolvimento e de navegador instalados, execute
na raiz do projeto os comandos abaixo. O diretório de navegadores deve
apontar para o Chromium instalado pelo Playwright.

```sh
npm ci
npm run build
npm run lint
export PLAYWRIGHT_BROWSERS_PATH="$HOME/.cache/ms-playwright"
python -m playwright install chromium
PAINEL_EXIGE_NAVEGADOR=1 PORTAL_SCREENSHOTS=/tmp/conta-pagamento \
  python -m pytest -q tests/test_portal_no_navegador.py
python -m pytest -q tests/test_pix_retomada.py
```

Os testes verificam também 320 × 568, 360 × 800, 375 × 812, 412 × 915, 768 × 1024,
1024 × 768 e 1920 × 1080. A verificação de ampliação usa zoom CSS de 200% em
1366 × 768. As imagens de página inteira podem ultrapassar a altura da janela.

Consulte [conciliação e recuperação](../recuperacao-de-pagamentos.md) para
atualizar instalações e investigar retornos pendentes.
