"""Disputas com transações independentes, sem usar atrasos como sincronização."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from app.locks import trava_por_chave
from app.services.media_server import administracao as adm


@pytest.mark.parametrize('mudanca,bibliotecas', [
    ({'screen_limit': 4}, False), ({'expiration_date': '2035-06-11'}, False),
    ({'libraries': '["Filmes", "Filmes 4K"]'}, True), ({'allow_downloads': True}, True),
])
def test_alteracao_durante_lote(app, data_manager, monkeypatch, mudanca, bibliotecas):
    dados = data_manager
    perfil = dados.set_user_profile('99', dict(username='Ana', screen_limit=1, media_server_type='plex'))
    versoes = {'99': adm.versao_perfil(perfil, bibliotecas)}
    chegou, concluiu = Event(), Event()
    aplicar = Mock()

    def esperar(*args, **kwargs):
        # Carregar a versão antiga também na sessão que fará a atualização.
        from app.extensions import db
        from app.models import UserProfile
        anterior = db.session.get(UserProfile, '99')
        chegou.set()
        assert concluiu.wait(5)
        assert anterior.screen_limit == 1
        return trava_por_chave(*args, **kwargs)

    monkeypatch.setattr(adm, 'trava_por_chave', esperar)

    def executar():
        with app.app_context():
            return adm.executar_lote(['99'], 0, dados, 'plex', aplicar,
                                     versoes=versoes, bibliotecas=bibliotecas)

    with ThreadPoolExecutor(max_workers=1) as pool:
        futuro = pool.submit(executar)
        assert chegou.wait(5)
        with trava_por_chave('acesso', '99'):
            dados.set_user_profile('99', mudanca)
        concluiu.set()
        resultado = futuro.result(timeout=5)
    assert resultado['conflicts'] == 1 and not resultado['retry_ids']
    aplicar.assert_not_called()


def test_prazo_trava_e_contadores(data_manager, monkeypatch):
    dados = data_manager
    for uid in ('1', '2', '3', '4', '5', '6'):
        dados.set_user_profile(uid, dict(username=uid, media_server_type='plex'))
    motivos = {'2': 'local_pending', '3': 'remote_unknown', '4': 'timeout', '5': 'plugin_unreachable'}
    def aplicar(uid):
        return dict(success=uid == '1', reason=motivos.get(uid))
    with trava_por_chave('acesso', '6'):
        r = adm.executar_lote(list('123456'), 3, dados, 'plex', aplicar)
    assert r['processed'] == 5 and r['failed'] == 2 and r['busy'] == 1
    assert r['pending'] == 3 and r['updated'] == 1 and r['partial']
    assert r['total'] == sum(r[k] for k in ('updated', 'skipped', 'failed', 'conflicts', 'pending', 'not_started'))
    assert r['retry_ids'] == ['4', '6']
    monkeypatch.setattr(adm, 'PRAZO_LOTE', 0)
    r = adm.executar_lote(['1', '2'], 0, dados, 'plex', aplicar)
    assert r['not_started'] == 2 and r['processed'] == 0 and r['updated'] == 0
    assert r['retry_ids'] == ['1', '2']
