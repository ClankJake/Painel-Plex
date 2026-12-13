"""Respostas reais do Flask com o histórico e o servidor de mídia simulados."""
import re
from urllib.parse import urlsplit

import pytest

from tests.test_configuracoes_painel import admin  # noqa: F401
from tests.test_estatisticas_no_navegador import _ficheiros_servidos
from tests.test_usuarios_no_navegador import navegador  # noqa: F401


def test_cabecalhos_e_nonce_por_resposta(admin, monkeypatch):
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    anteriores = set()
    for url in ['/settings', '/settings', '/wrapped', '/statistics', '/users', '/account', '/']:
        resposta = admin.get(url)
        assert resposta.status_code == 200, url
        headers = resposta.headers
        assert headers['Cache-Control'] == 'no-store'
        assert headers['X-Content-Type-Options'] == 'nosniff'
        assert headers['Referrer-Policy'] == 'same-origin'
        politica = headers['Content-Security-Policy']
        assert "script-src-attr 'none'" in politica and "object-src 'none'" in politica
        nonce = re.search(r"'nonce-([^']+)'", politica)[1]
        assert nonce not in anteriores
        anteriores.add(nonce)
        html = resposta.get_data(as_text=True)
        scripts = re.findall(r'<script\b([^>]*)>', html)
        assert scripts and all('src=' in attrs or f'nonce="{nonce}"' in attrs for attrs in scripts)
        assert not re.search(r'<[^>]+\son(?:click|error|load|change)\s*=', html, re.I)
    monkeypatch.setitem(admin.application.config, 'APP_TITLE', 'Meu "painel" & filmes')
    manifest = admin.get('/manifest.json')
    assert manifest.mimetype == 'application/manifest+json'
    assert manifest.get_json()['name'] == 'Meu "painel" & filmes'
    assert 'no-store' in admin.get('/api/system/settings').headers['Cache-Control']


@pytest.mark.parametrize('largura,altura', [(320, 568), (1366, 768)])
def test_wrapped_com_csp_e_controles(admin, navegador, monkeypatch, largura, altura):
    monkeypatch.setattr('app.blueprints.main._tem_estatisticas', lambda: True)
    resposta = admin.get('/wrapped')
    arquivos = _ficheiros_servidos(None)
    pagina = navegador.new_page(viewport=dict(width=largura, height=altura), service_workers='block',
                                reduced_motion='reduce')
    pagina.set_default_timeout(4000)
    erros = []
    pagina.on('pageerror', lambda e: erros.append(str(e)))
    pagina.add_init_script("""window.violations = [];
        document.addEventListener('securitypolicyviolation', e => violations.push(e.violatedDirective))""")
    dados = dict(username='Ana', total_hours=3, total_plays=3, unique_days_active=2, movie_count=2,
                 episode_count=1, top_movie='Filme', top_show='Série', favorite_weekday=0,
                 longest_streak=dict(days=2, start='01/01', end='02/01'), average_daily_minutes=90,
                 top_titles=[dict(title='Filme <b>1</b>', type='movie', plays=2),
                             dict(title='Série', type='show', plays=1)],
                 personality=dict(title='Exploradora', description='Adora descobrir filmes.'),
                 monthly_hours=[3] + [0] * 11, peak_month=0)

    def responder(route):
        path = urlsplit(route.request.url).path
        if path == '/wrapped':
            return route.fulfill(content_type='text/html', body=resposta.data,
                                 headers={'Content-Security-Policy': resposta.headers['Content-Security-Policy']})
        if arquivos.get(path):
            return route.fulfill(path=arquivos[path])
        if path.startswith('/api/statistics/wrapped/'):
            return route.fulfill(json=dict(success=True, has_data=True, wrapped=dados))
        if path == '/api/notifications/':
            return route.fulfill(json=dict(success=True, unread_count=0, notifications=[
                dict(message='Pedido', link='https://seerr.test/movie/1', seerr_origin='https://seerr.test'),
                dict(message='Outra origem', link='https://externo.test/'),
                dict(message='Minha conta', link='/account'),
            ]))
        if path.startswith('/api/'):
            return route.fulfill(json=dict(success=True, notifications=[], unread_count=0))
        return route.abort()

    pagina.route('**/*', responder)
    try:
        pagina.goto('https://painel.test/wrapped')
        sino = pagina.locator('#notification-button')
        sino.click()
        links = pagina.locator('#notification-list a')
        assert links.nth(0).get_attribute('href') == 'https://seerr.test/movie/1'
        assert links.nth(1).get_attribute('href') == '#'
        assert links.nth(2).get_attribute('href') == 'https://painel.test/account'
        pagina.keyboard.press('Escape')
        assert sino.get_attribute('aria-expanded') == 'false'
        pagina.locator('#wrapped-start-btn').click()
        pagina.wait_for_selector('#wrapped-overlay[open]')
        pausa = pagina.locator('#wrapped-pause-btn')
        assert pausa.inner_text() == 'Continuar'
        pausa.click()
        pagina.locator('[data-fill="0"]:not([style="width: 0%;"])').wait_for()
        pausa.click()
        largura_pausada = pagina.locator('[data-fill="0"]').evaluate('el => el.style.width')
        pagina.wait_for_timeout(120)
        assert pagina.locator('[data-fill="0"]').evaluate('el => el.style.width') == largura_pausada
        total = pagina.locator('.wrapped-slide').count()
        assert total >= 8
        for i in range(1, total):
            pagina.locator('#wrapped-nav-next').click()
            slide = pagina.locator('.wrapped-slide.active')
            assert slide.get_attribute('data-slide') == str(i)
            assert slide.evaluate('el => el.scrollWidth <= el.clientWidth + 1')
        assert 'Filme <b>1</b>' in pagina.locator('#wrapped-slides-container').text_content()
        assert pagina.locator('.wrapped-bar.peak').count() == 1
        for _ in range(2):
            with pagina.expect_download() as download:
                pagina.locator('#wrapped-share-img-btn').click()
            assert download.value.suggested_filename.endswith('.png')
        pagina.locator('#wrapped-replay-btn').click()
        assert pagina.locator('#wrapped-nav-prev').is_disabled()
        pagina.keyboard.press('ArrowRight')
        assert pagina.locator('.wrapped-slide.active').get_attribute('data-slide') == '1'
        pagina.keyboard.press('Escape')
        pagina.wait_for_selector('#wrapped-overlay', state='hidden')
        assert not pagina.evaluate('window.violations')
        assert not erros
    finally:
        pagina.close()
