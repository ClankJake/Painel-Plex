"""Filtros por nome e seção na fonte selecionada."""
from types import SimpleNamespace

import pytest
from app import extensions
from app.models import XPEvent as E
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import play, setup, sync

pytestmark = pytest.mark.integration
NAMES = ['Filmes','Filmes 4K','Filmes Legendados','Séries','Animes','Desenhos','Novelas','Cinema 🎥 (Baixa Qualidade)']


def source(name, kind, monkeypatch, broken=False):
    if kind == 'tautulli':
        return [play(section_id='7',library_name=name)], '2', 1
    if kind == 'plex':
        from tests.test_plex_estatisticas import _fonte, _filme
        api, server = _fonte([_filme(librarySectionID='7')])
        server.library = SimpleNamespace(sections=lambda: [SimpleNamespace(key=7,title=name)])
        return api, '77', 170
    from tests.test_jellyfin_estatisticas import _fonte, _item, GUID, QUANDO
    item = _item(Type='Episode', SeriesId='wrong', ParentId='season', Path='/video/series/A/B.mkv',
                 UserData={'LastPlayedDate':'2026-09-12T20:23:28Z','Played':True})
    plugin = [[QUANDO,GUID,'item-1','Episode','A','web','PC',600]] if kind == 'reporting' else None
    api, backend = _fonte([item], plugin, {GUID:[item]})
    get = backend.conn.api.get

    def request(path, **kwargs):
        if path == '/Library/VirtualFolders':
            if broken:
                raise TimeoutError()
            return [dict(ItemId='7', Name=name, Locations=['/video/series']),
                    dict(ItemId='8', Name='Filmes', Locations=['/video'])]
        return get(path, **kwargs)
    monkeypatch.setattr(backend.conn.api,'get',request)
    return api, GUID, 10 if plugin else 170


@pytest.mark.parametrize('kind', ['tautulli','plex','reporting','jellyfin'])
@pytest.mark.parametrize('include,exclude,ok', [
    ('Filmes, SÉRIES','', True), ('7','Filmes',True), ('Séries','7',False),
    ('7','séries',False), ('season, wrong','',False), ('Filmes','',False)])
def test_filtros_entre_fontes(setup, monkeypatch, kind, include, exclude, ok):
    api, uid, value = source('Séries',kind,monkeypatch)
    c = dict(XP_PROTECT=True, XP_MINUTES=0, XP_LIBRARIES=include, XP_SKIP_LIBRARIES=exclude)
    assert sync(setup, api, c, uid) == (value if ok else 0)
    e = E.query.one()
    assert e.details['library'] == dict(id='7',name='Séries',source=kind,resolved=True)
    assert e.reason == (None if ok else 'library')


@pytest.mark.parametrize('name', NAMES)
def test_nome_completo_acentos_e_emoji(setup, name):
    assert sync(setup, [play(library_name=name)], dict(XP_LIBRARIES=name.lower())) == 1


def test_sem_identificacao_nao_pontua(setup):
    assert sync(setup, [play()], dict(XP_PROTECT=True,XP_SKIP_LIBRARIES='Filmes')) == 0
    assert E.query.one().reason == 'library_unknown'


@pytest.mark.parametrize('kind',['reporting','jellyfin'])
def test_falha_de_catalogo_permite_retomada(setup, kind, monkeypatch):
    api, uid, value = source('Séries',kind,monkeypatch,True)
    with pytest.raises(TimeoutError):
        sync(setup, api, dict(XP_LIBRARIES='7'), uid)
    assert not E.query.count()
    api, uid, value = source('Séries',kind,monkeypatch)
    assert sync(setup, api, dict(XP_LIBRARIES='7'), uid) == value


def test_impede_salvar_filtros_que_excluem_tudo(setup, client, monkeypatch):
    monkeypatch.setattr(extensions.media_server, 'get_libraries', lambda: [dict(key='7',title='Séries')])
    _autenticar(client,1,'admin')
    assert client.get('/api/xp/libraries').json['rows'][0]['name'] == 'Séries'
    url = '/api/system/settings'
    c = dict(XP_LIBRARIES='séries', XP_PROTECT=True, XP_SKIP_LIBRARIES='7')
    assert client.post(url,json=c).status_code == 400
    assert client.post(url,json=dict(c,XP_SKIP_LIBRARIES='')).status_code == 200
    assert client.get(url).json['XP_LIBRARIES'] == 'séries'


@pytest.mark.parametrize('kind', ['plex', 'tautulli'])
def test_catalogo_plex_temporariamente_indisponivel(setup, monkeypatch, kind):
    from tests.test_xp_ledger import History
    if kind == 'plex':
        api, uid, _ = source('Filmes', kind, monkeypatch)
        api._plex.library.sections = lambda: []
    else:
        class External(History):
            def xp_libraries(self):
                return None
        api, uid = External([play(section_id='7')]), '2'
    with pytest.raises(ValueError):
        sync(setup, api, dict(XP_LIBRARIES='Filmes'), uid)
    assert E.query.count() == 0


def test_jellyfin_resolve_itens_sem_caminho_em_blocos():
    from tests.test_jellyfin_estatisticas import _fonte
    api, backend = _fonte()
    calls = []

    def get(path,params):
        calls.append(params)
        assert path == '/Items' and len(params['Ids'].split(',')) <= 100
        return {'Items': [dict(Id=k) for k in params['Ids'].split(',')] if params['ParentId']=='7' else []}

    backend.conn.api.get = get
    rows = [dict(rating_key=str(n), xp_parent='temporada') for n in range(205)]
    api.xp_libraries(rows, [dict(ItemId='7'),dict(ItemId='8')])
    assert len(calls)==6 and all(r['section_id']=='7' for r in rows)
