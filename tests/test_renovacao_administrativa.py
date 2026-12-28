"""Renovação pela rota real, com banco temporário e efeitos externos simulados."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import extensions
from app.services.media_server.plex import subscription_manager
from tests.test_subscription_manager import SchedulerEspiao
from tests.test_users_api_authorization import _autenticar

PERFIL = '/api/users/profile/22'
RENOVAR = '/api/users/renew/22'
JANEIRO = '2027-01-15T18:00:00+00:00'
ABRIL = '2027-04-15T18:00:00+00:00'
MAIO = '2027-05-15T18:00:00+00:00'


class Relogio(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2027, 1, 10, 12, tzinfo=timezone.utc).astimezone(tz)


@pytest.fixture()
def painel(client, data_manager, config_file, monkeypatch):
    from app.blueprints.api import decorators, users
    from app.services import audit
    from app.services.media_server.plex.backend import PlexManager

    config_file(IS_CONFIGURED=True, ADMIN_USER='utilizador-1', ADMIN_USER_ID='1',
                UNIVERSAL_EXPIRATION_ENABLED=False, SCREEN_PRICES={'2': '15,50'}, WHATSAPP_ENABLED=True)
    extensions.limiter.reset()
    _autenticar(client, 1, 'admin')
    agenda = SchedulerEspiao()
    agenda.timezone = timezone.utc
    agenda.jobs['antes'] = {}
    gestor = subscription_manager.PlexSubscriptionManager(data_manager, scheduler=agenda)
    servidor = SimpleNamespace(SERVER_TYPE='plex', subscriptions=gestor, notifier_manager=Mock(),
                               get_user_by_id=lambda uid: dict(id=uid, username='ana'),
                               restaurar_acesso=Mock(return_value=dict(success=True)),
                               unblock_user=Mock(), block_user=Mock())
    servidor.renew_subscription = PlexManager.renew_subscription.__get__(servidor)
    gestor.plex_manager = servidor
    for modulo in (extensions, decorators):
        monkeypatch.setattr(modulo, 'media_server', servidor)
    monkeypatch.setattr(extensions, 'scheduler', agenda)
    monkeypatch.setattr(extensions, 'socketio', Mock())
    monkeypatch.setattr(audit, 'registar', Mock())
    monkeypatch.setattr(subscription_manager, 'datetime', Relogio)
    monkeypatch.setattr(users, 'datetime', Relogio)
    data_manager.set_user_profile('22', dict(username='ana', screen_limit=2, expiration_date=JANEIRO,
                                  expiration_job_id='antes', billing_day=15, libraries='["Filmes"]',
                                  allow_downloads=True))
    return SimpleNamespace(dados=data_manager, servidor=servidor, agenda=agenda, auditoria=audit.registar)


def _pedido(client, **campos):
    return dict(months=1, base='expiry_date', version=client.get(PERFIL).json.get('renewal_version')) | campos


def _pix(dados):
    dados.create_pix_payment('pix', '22', 'ana', 46.5, 'EFI', 2, 'ref')
    dados.update_pix_payment_status('pix', 'PROCESSANDO')
    dados.salvar_renovacao_pix('pix', '22', dict(expiration_date=ABRIL))


def test_pix_entre_abertura_e_renovacao(painel, client):
    antigo = _pedido(client, base_date='2027-01-15')
    _pix(painel.dados)
    antes = painel.dados.get_user_profile('22')
    r = client.post(RENOVAR, json=antigo)
    assert painel.dados.get_user_profile('22')['expiration_date'] == ABRIL
    assert r.status_code == 409 and r.json['reason'] == 'profile_changed'
    assert painel.dados.get_user_profile('22') == antes
    assert painel.agenda.jobs == {'antes': {}}
    assert len(painel.dados.get_payments_by_user('22')) == 1
    assert not painel.dados.get_notifications()
    painel.servidor.notifier_manager.send_renewal_notification.assert_not_called()
    painel.servidor.restaurar_acesso.assert_not_called()
    painel.servidor.unblock_user.assert_not_called()
    painel.auditoria.assert_not_called()
    assert client.post(RENOVAR, json=_pedido(client)).status_code == 200
    atual = painel.dados.get_user_profile('22')
    assert atual['expiration_date'] == MAIO
    for campo in ('billing_day', 'payment_token', 'libraries', 'allow_downloads', 'screen_limit', 'status'):
        assert atual[campo] == antes[campo]
    assert painel.dados.get_pix_payment('pix')['status'] == 'CONCLUIDA'


@pytest.mark.parametrize('politica', [dict(plugin=True, default=3), dict(plugin=True, default=None),
                                       dict(plugin=None, default=None), dict(plugin=False, default=None), None])
def test_remocao_depende_da_politica_atual(painel, client, politica):
    servidor = painel.servidor
    servidor.informar_limites = Mock(return_value=politica)
    servidor.update_screen_limit = Mock(return_value=dict(success=True, reason='applied'))
    client.get(PERFIL)
    servidor.informar_limites.assert_not_called()
    leitura = client.get(PERFIL + '?limit_policy=true').json
    assert leitura['stream_policy'] == politica
    pedido = dict(media_user_id='22', screens=0, version=leitura['removal_version'])
    if politica is not None:
        servidor.informar_limites.return_value = dict(plugin=True, default=4)
        conflito = client.post('/api/users/update-limit', json=pedido)
        assert conflito.status_code == 409 and conflito.json['reason'] == 'profile_changed'
        servidor.update_screen_limit.assert_not_called()
        pedido['version'] = client.get(PERFIL + '?limit_policy=true').json['removal_version']
    else:
        assert pedido['version'] == leitura['limit_version']
    assert client.post('/api/users/update-limit', json=pedido).status_code == 200
    servidor.update_screen_limit.assert_called_once_with('22', 0)
