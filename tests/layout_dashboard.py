"""Medições do dashboard com dados fictícios. Não coletar texto, HTML ou campos."""
import json
import os
from pathlib import Path


def medir(p, etapa):
    motor = os.getenv('PAINEL_MOTOR', 'chromium')
    return dict(motor=motor, etapa=etapa, **p.evaluate("""() => {
        const raiz = document.documentElement;
        function caixa(e) {
            const {left, right} = e.getBoundingClientRect();
            const css = getComputedStyle(e);
            const props = ['width', 'minWidth', 'maxWidth', 'display', 'position', 'overflowX',
                'flexShrink', 'flexBasis', 'gridTemplateColumns', 'whiteSpace', 'transform'];
            return {tag:e.localName, id:e.id, classes:e.getAttribute('class'), left, right,
                clientWidth:e.clientWidth, scrollWidth:e.scrollWidth,
                ...Object.fromEntries(props.map(k => [k, css[k]]))};
        }
        const suspeitos = [];
        for (const e of document.querySelectorAll('body *')) {
            const r = e.getBoundingClientRect();
            if (!r.width || r.right <= innerWidth && (!e.clientWidth || e.scrollWidth <= e.clientWidth + 1)) continue;
            if (getComputedStyle(e).overflowX !== 'visible' && r.right <= innerWidth) continue;
            const ancestrais = [];
            for (let a = e.parentElement; a && a !== document.body; a = a.parentElement)
                ancestrais.push(caixa(a));
            suspeitos.push({...caixa(e), ancestrais});
        }
        return {innerWidth, innerHeight, clientWidth:raiz.clientWidth, scrollWidth:raiz.scrollWidth,
            bodyScrollWidth:document.body.scrollWidth, diferenca:raiz.scrollWidth - innerWidth,
            tema:raiz.classList.contains('dark') ? 'escuro' : 'claro',
            historico:!!document.querySelector('#bulk-history')?.offsetWidth,
            movimentoReduzido:matchMedia('(prefers-reduced-motion: reduce)').matches,
            animacoes:document.getAnimations().map(a => [a.effect.target.id,
                a.transitionProperty || a.animationName, a.playState]),
            graficos:[...document.querySelectorAll('canvas')].map(e => {
                const c = window.Chart?.getChart(e);
                return {...caixa(e), pai:caixa(e.parentElement), bitmap:[e.width,e.height],
                    grafico:[c?.width,c?.height], inline:e.style.width, ativo:c?.attached};
            }),
            suspeitos:suspeitos.sort((a,b) => b.right - a.right)};
    }"""))


def salvar_falha(painel, teste, pasta):
    from playwright.sync_api import Error as PlaywrightError

    p = painel.p
    motor = os.getenv('PAINEL_MOTOR', 'chromium')
    nome = f"{motor}-{teste}-{p.viewport_size['width']}x{p.viewport_size['height']}-{painel.etapa}"
    base = Path(pasta) / 'campanhas' / nome
    base.parent.mkdir(parents=True, exist_ok=True)
    # Preserve o trace mesmo se a página deixar de responder.
    p.context.tracing.stop(path=base.with_suffix('.zip'))
    try:
        dados = medir(p, painel.etapa)
    except PlaywrightError as erro:
        print(f'{nome} sem acesso ao DOM ({erro})')
        return
    base.with_suffix('.json').write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding='utf-8')
    print(nome, dados['tema'], dados['scrollWidth'], 'px', dados['diferenca'], 'px de diferença',
          [(g['id'], g['clientWidth'], g['pai']['clientWidth']) for g in dados['graficos']])
    p.screenshot(path=base.with_suffix('.png'))
    p.screenshot(path=f'{base}-completa.png', full_page=True)


def validar_layout(painel, etapa, *seletores):
    """Espere a geometria estabilizar, sem esperar que um overflow desapareça."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    p = painel.p
    painel.etapa = etapa
    # O predicado do Playwright precisa retornar um booleano a cada quadro.
    estavel = p.evaluate_handle("""seletores => {
        let anterior;
        return () => {
            const pronto = ['monthlyRevenueChart', 'userStatusChart'].every(id => {
                const c = window.Chart?.getChart(id);
                return c?.attached && c.width > 0 &&
                    Math.abs(c.width - c.canvas.parentElement.clientWidth) <= 1 &&
                    Math.abs(c.height - c.canvas.parentElement.clientHeight) <= 1;
            });
            if (!pronto || document.fonts.status !== 'loaded' || document.getAnimations().some(a =>
                a.playState === 'running' && a.effect.getTiming().iterations !== Infinity)) {
                anterior = null;
                return false;
            }
            const atual = [innerWidth, innerHeight, document.documentElement.scrollWidth,
                ...seletores.flatMap(s => {
                    const e = document.querySelector(s);
                    return e ? [e.clientWidth, e.clientHeight, e.scrollWidth, e.scrollHeight] : [];
                })].join();
            const igual = anterior === atual;
            anterior = atual;
            return igual;
        };
    }""", list(seletores))
    try:
        p.wait_for_function("verificar => verificar()", arg=estavel)
    except PlaywrightTimeout as erro:
        raise AssertionError(_diagnostico(painel, 'layout instável')) from erro
    finally:
        estavel.dispose()

    verificar_larguras(painel, *seletores)


def verificar_larguras(painel, *seletores):
    falhas = painel.p.evaluate("""seletores => {
        const falhas = [];
        function registrar(nome, esperado, encontrado) {
            falhas.push([nome, esperado, encontrado, encontrado - esperado]);
        }
        if (!(document.documentElement.scrollWidth <= innerWidth + 1))
            registrar('documento', innerWidth, document.documentElement.scrollWidth);
        for (const s of seletores) {
            const e = document.querySelector(s);
            if (!e?.clientWidth) { falhas.push([s, 'ausente ou oculto']); continue; }
            const {left, right} = e.getBoundingClientRect();
            if (e.scrollWidth > e.clientWidth + 1) registrar(s, e.clientWidth, e.scrollWidth);
            if (right > innerWidth) registrar(s + ' direita', innerWidth, right);
            if (left < 0) registrar(s + ' esquerda', 0, left);
            if (e instanceof HTMLCanvasElement) {
                const largura = e.parentElement.clientWidth;
                if (Math.abs(e.clientWidth - largura) > 1) registrar(s, largura, e.clientWidth);
            }
        }
        return falhas;
    }""", ['#monthlyRevenueChart', '#userStatusChart', *seletores])
    assert not falhas, _diagnostico(painel, falhas)


def _diagnostico(painel, falhas):
    d = medir(painel.p, painel.etapa)
    suspeitos = [(e['id'] or e['classes'] or e['tag'], e['right']) for e in d['suspeitos'][:5]]
    graficos = [(g['id'], g['pai']['clientWidth'], g['grafico'][0]) for g in d['graficos']]
    return (f"{d['motor']} {d['innerWidth']}x{d['innerHeight']} {d['tema']} {d['etapa']} "
            f"// componente, esperado, encontrado, diferença (px) = {falhas} "
            f"// documento = {d['scrollWidth']} ({d['diferenca']:+} px) "
            f"// suspeitos e borda direita = {suspeitos} // gráfico, pai e largura = {graficos}")
