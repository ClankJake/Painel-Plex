"""O Seerr só volta a receber a conta quando o acesso ao servidor é reposto."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import extensions
from app.services.media_server.plex import PlexManager
from app.services.overseerr_manager import OverseerrManager

pytestmark = pytest.mark.integration


@pytest.fixture
def plex(data_manager, config_file, monkeypatch):
    config_file(IS_CONFIGURED=True, ADMIN_USER='dono', ADMIN_USER_ID='1',
                OVERSEERR_ENABLED=True, OVERSEERR_URL='https://seerr.test', OVERSEERR_API_KEY='teste')
    seerr = OverseerrManager()
    seerr._make_request = Mock(return_value={'success': True})
    servidor = PlexManager(data_manager, None, None, seerr)
    servidor.subscriptions.scheduler = Mock()
    conta = SimpleNamespace(id=42, username='ana', email='ana@exemplo.test', thumb=None)
    servidor.get_user_by_id = Mock(return_value=vars(conta))
    servidor.users.list_users = Mock(return_value=[vars(conta)])
    servidor.users.invalidate_user_cache = Mock()
    servidor.invites.send_invite = Mock(return_value={'success': True, 'invite_token': 'ACCEPTED'})
    servidor.invites.accept_invite_via_token = Mock(return_value={'success': True, 'user': conta})
    monkeypatch.setattr(extensions, 'media_server', servidor)
    monkeypatch.setattr(extensions, 'overseerr_manager', seerr)
    perfil = data_manager.set_user_profile('42', {
        'username': conta.username, 'email': conta.email, 'status': 'inactive', 'overseerr_access': True,
    })
    return SimpleNamespace(servidor=servidor, pedido=seerr._make_request, conta=conta,
                           token=perfil['payment_token'])


def confirmar(client, plex):
    return client.post('/api/users/public/finalize-reactivation', json={
        'plex_token': 'teste', 'payment_token': plex.token,
    })


def test_renovacao_reativa_e_reimporta_uma_vez(plex):
    plex.servidor.renew_subscription('42', 1)
    plex.servidor.renew_subscription('42', 1)
    plex.pedido.assert_called_once_with('POST', '/user/import-from-plex', json={'plexIds': ['42']})


def test_reativacao_manual(client, plex):
    with client.session_transaction() as sessao:
        sessao['user_details'] = {'id': '1', 'username': 'dono', 'role': 'admin', 'email': 'dono@exemplo.test'}
        sessao['_user_id'] = '1'
        sessao['_fresh'] = True

    resposta = client.post('/api/users/reactivate', json={'media_user_id': '42', 'libraries': ['Filmes']})
    assert resposta.get_json()['success']
    plex.pedido.assert_called_once_with('POST', '/user/import-from-plex', json={'plexIds': ['42']})


def test_aguarda_aceite_da_conta_certa_antes_de_importar(client, plex, data_manager):
    plex.servidor.invites.send_invite.return_value['invite_token'] = 'pendente'
    plex.servidor.renew_subscription('42', 1)
    plex.pedido.assert_not_called()
    assert data_manager.get_user_profile('42')['pending_invite_link']

    plex.conta.id = 99
    assert confirmar(client, plex).status_code == 409
    plex.pedido.assert_not_called()

    plex.conta.id = 42
    assert confirmar(client, plex).get_json()['success']
    assert confirmar(client, plex).get_json()['success']
    plex.pedido.assert_called_once_with('POST', '/user/import-from-plex', json={'plexIds': ['42']})
    assert data_manager.get_user_profile('42')['pending_invite_link'] is None


@pytest.mark.parametrize('origem', ['login', 'painel', 'sincronizacao'])
def test_aceite_fora_do_painel(plex, data_manager, app, monkeypatch, origem):
    from app.blueprints import auth
    from app.blueprints.api.users import _sync_plex_and_local_profiles

    data_manager.set_user_profile('42', {'pending_invite_link': 'https://plex.test/convite'})
    monkeypatch.setattr(auth, 'media_server', plex.servidor)
    with app.test_request_context('/'):
        for _ in range(2):
            if origem == 'login':
                auth._autorizar_e_iniciar_sessao(plex.conta, {})
            elif origem == 'painel':
                _sync_plex_and_local_profiles([vars(plex.conta)], 'dono')
            else:
                plex.servidor.sync_profiles_from_server()

    plex.pedido.assert_called_once_with('POST', '/user/import-from-plex', json={'plexIds': ['42']})
    perfil = data_manager.get_user_profile('42')
    assert perfil['status'] == 'active'
    assert perfil['pending_invite_link'] is None


@pytest.mark.parametrize('motivo', ['sem_permissao', 'falha_no_servidor', 'desativado'])
def test_nao_importa_sem_permissao_ou_sem_acesso(plex, data_manager, config_file, motivo):
    if motivo == 'sem_permissao':
        data_manager.set_user_profile('42', {'overseerr_access': False})
    elif motivo == 'falha_no_servidor':
        plex.servidor.invites.send_invite.return_value = {'success': False}
    else:
        config_file(OVERSEERR_ENABLED=False)

    plex.servidor.renew_subscription('42', 1)
    plex.pedido.assert_not_called()


def test_falha_do_seerr_preserva_a_renovacao_e_a_permissao(plex, data_manager):
    plex.pedido.side_effect = RuntimeError('indisponível')
    vencimento = plex.servidor.renew_subscription('42', 1)
    plex.pedido.assert_called_once()
    perfil = data_manager.get_user_profile('42')
    assert perfil['status'] == 'active'
    assert perfil['expiration_date'] == vencimento.isoformat()
    assert perfil['overseerr_access'] is True


def test_bloqueio_impede_reimportacao(plex, data_manager):
    data_manager.add_blocked_user('42', 'ana', reason='manual')
    plex.servidor.renew_subscription('42', 1)
    plex.pedido.assert_not_called()


def test_recriacao_no_jellyfin_importa_o_novo_identificador(data_manager, config_file):
    from app.services.media_server.jellyfin import JellyfinManager

    config_file(MEDIA_SERVER_TYPE='jellyfin', OVERSEERR_ENABLED=True)
    antigo, novo = 'a' * 32, 'b' * 32
    data_manager.set_user_profile(antigo, {
        'username': 'ana', 'status': 'inactive', 'overseerr_access': True, 'telegram_user': '123',
    })
    seerr = OverseerrManager()
    seerr._make_request = Mock(return_value={'success': True})
    servidor = JellyfinManager(data_manager, requests_manager=seerr)
    servidor.subscriptions.scheduler = Mock()
    servidor.get_user_by_id = Mock(return_value=None)
    servidor.invites.create_account = Mock(return_value={'success': True, 'user_id': novo})
    servidor.update_screen_limit = Mock()
    servidor.get_base_url = Mock(return_value='https://jellyfin.test')

    servidor.renew_subscription(antigo, 1)

    seerr._make_request.assert_called_once_with(
        'POST', '/user/import-from-jellyfin', json={'jellyfinUserIds': [novo]},
    )
