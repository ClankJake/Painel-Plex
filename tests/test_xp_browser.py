"""A subaba completa, em Chromium com APIs simuladas."""
from tests.test_configuracoes_painel import admin, tela
from tests.test_usuarios_no_navegador import navegador


def test_sazonal_missoes_e_extrato_em_tela_pequena(tela):
    page, open_settings, posts = tela
    page.route('**/api/xp/progress*', lambda r:r.fulfill(json=dict(enabled=True,
        level=dict(level_number=1,level_icon='A',level_name='Casual',xp=80,progress_percent=16,
                   next_level=dict(icon='B',name='Fã'),xp_for_next_level=420),
        levels=[],summary=dict(day=1,week=2,month=3))))
    page.route('**/api/xp/seasons*',lambda r:r.fulfill(json=dict(rows=[])))
    page.route('**/api/xp/events*',lambda r:r.fulfill(json=dict(rows=[dict(
        date='2026-02-03T12:00:00Z',type='play',seconds=300,base=5,bonus=0,total=5,
        title='<img src=x onerror=alert(1)>')],more=False)))
    page.route('**/api/xp/maintenance*', lambda r:r.fulfill(json=dict(success=True, users=[], closing=[
        dict(id=7, name='Outubro', end='2026-11-01T00:00:00Z', due='2026-11-02T00:00:00Z',
             pending=1, failed=1)])))
    page.route('**/api/xp/closing/7*', lambda r:r.fulfill(json=dict(success=True, more=False,
        rows=[dict(name='Ana', attempts=3, failure='active', retry='2026-11-03T00:00:00Z')])))
    page.route('**/api/xp/libraries', lambda r:r.fulfill(json=dict(success=True, rows=[
        dict(id='1',name='Filmes'), dict(id='2',name='Cinema 🎥 (Baixa Qualidade)')])))
    open_settings()
    page.select_option('#main-tabs-select','gamificacao')
    page.click('[data-subtab="xp"]')
    page.locator('details:has(#season-level-editor-rows) > summary').last.click()
    page.click('#season-level-add')
    page.locator('#season-level-editor-rows [data-role="name"]').last.fill('Top')
    page.locator('#season-level-editor-rows [data-role="threshold"]').last.fill('1e5')
    page.fill('#XP_SEASON_CLOSING_GRACE_HOURS', '36')
    page.locator('#xp-closing button').first.click()
    assert 'Ana' in page.inner_text('#xp-closing li')
    assert 'Outubro' in page.inner_text('#xp-closing')
    page.fill('#XP_LIBRARIES','Legado')
    page.locator('#xp-libraries [data-field="XP_LIBRARIES"] input').last.check()
    assert 'Legado' in page.inner_text('#xp-libraries [role="status"]')
    page.check('#XP_PROTECT')
    page.locator('details:has(#XP_MISSIONS) > summary').last.click()
    page.check('#XP_MISSIONS')
    page.fill('#XP_REWARD_D_MOVIE','50')
    page.click('#saveButton')
    page.wait_for_selector('#save-bar',state='hidden')
    assert posts[0]['XP_SEASON_LEVEL_TABLE'][-1]['name'] == 'Top'
    assert posts[0]['XP_SEASON_LEVEL_TABLE'][-1]['threshold'] == 100000
    assert posts[0]['XP_SEASON_CLOSING_GRACE_HOURS'] == 36
    assert posts[0]['XP_LIBRARIES'] == 'Legado, 2'
    assert posts[0]['XP_PROTECT'] and posts[0]['XP_MISSIONS']
    assert posts[0]['XP_REWARD_D_MOVIE'] == 50
    page.click('#xp-panel summary')
    page.wait_for_selector('#xp-panel [data-rows] strong')
    assert 'Casual' in page.inner_text('#xp-panel')
    assert '<img' in page.inner_text('#xp-panel [data-rows]')
    assert page.locator('#xp-panel img').count() == 0
    assert page.evaluate("document.body.scrollWidth <= window.innerWidth")
