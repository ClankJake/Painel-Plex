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
            if (!r.width || r.right <= innerWidth && e.scrollWidth <= e.clientWidth + 1) continue;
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
    p = painel.p
    dados = medir(p, painel.etapa)
    nome = f"{dados['motor']}-{teste}-{dados['innerWidth']}x{dados['innerHeight']}-{painel.etapa}"
    base = Path(pasta) / 'campanhas' / nome
    base.parent.mkdir(parents=True, exist_ok=True)
    base.with_suffix('.json').write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding='utf-8')
    print(nome, dados['tema'], dados['scrollWidth'], 'px', dados['diferenca'], 'px de diferença',
          [(g['id'], g['clientWidth'], g['pai']['clientWidth']) for g in dados['graficos']])
    p.context.tracing.stop(path=base.with_suffix('.zip'))
    p.screenshot(path=base.with_suffix('.png'))
    p.screenshot(path=f'{base}-completa.png', full_page=True)
