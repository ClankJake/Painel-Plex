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


@pytest.mark.parametrize('mudanca', [
    dict(screen_limit=4), dict(billing_day=20), dict(expiration_job_id='outro'),
    dict(trial_end_date=ABRIL), dict(status='inactive'), dict(last_reactivation_time=123),
    dict(pending_invite_link='convite')
])
def test_mudanca_relevante_invalida_ambas_as_edicoes(painel, client, mudanca):
    leitura = client.get(PERFIL).json
    painel.dados.set_user_profile('22', mudanca)
    atual = painel.dados.get_user_profile('22')
    for rota, corpo in (
        (RENOVAR, dict(months=1, base='expiry_date', version=leitura['renewal_version'])),
        (PERFIL, dict(expiration_datetime_local=None, version=leitura['expiration_version'], confirm_replace=True)),
    ):
        resposta = client.post(rota, json=corpo)
        assert resposta.status_code == 409 and resposta.json['reason'] == 'profile_changed'
    assert painel.dados.get_user_profile('22') == atual
    assert painel.agenda.jobs == {'antes': {}}
    assert not painel.dados.get_payments_by_user('22')
    assert not painel.dados.get_notifications()


def test_contato_independente_e_remocao_explicita(painel, client):
    versao = client.get(PERFIL).json['expiration_version']
    _pix(painel.dados)
    edicao = dict(expiration_datetime_local=None, version=versao, confirm_replace=True)
    assert client.post(PERFIL, json=edicao).status_code == 409
    assert client.post(PERFIL, json=dict(name='Apelido', phone_number='11999999999')).status_code == 200
    atual = painel.dados.get_user_profile('22')
    assert atual['expiration_date'] == ABRIL and atual['name'] == 'Apelido' and atual['phone_number']
    assert atual['expiration_job_id'] == 'antes'
    leitura = client.get(PERFIL).json
    edicao.update(version=leitura['renewal_version'])
    assert client.post(PERFIL, json=edicao).status_code == 409
    edicao.update(version=leitura['expiration_version'], confirm_replace=False)
    assert client.post(PERFIL, json=edicao).json['reason'] == 'confirm_replace'
    edicao.update(confirm_replace=True)
    assert client.post(PERFIL, json=edicao).status_code == 200
    assert painel.dados.get_user_profile('22')['expiration_date'] is None
    assert not painel.agenda.jobs
    assert painel.dados.get_pix_payment('pix')['status'] == 'CONCLUIDA'


@pytest.mark.parametrize('base,extras,esperado', [
    ('today', {}, '2027-02-15'),
    ('custom', dict(base_date='2027-02-23'), '2027-03-23')
])
def test_substituir_exige_confirmacao(painel, client, base, extras, esperado):
    _pix(painel.dados)
    pedido = _pedido(client, base=base, **extras)
    assert client.post(RENOVAR, json=pedido).json['reason'] == 'confirm_replace'
    assert painel.dados.get_user_profile('22')['expiration_date'] == ABRIL
    assert client.post(RENOVAR, json=pedido | dict(confirm_replace=True)).status_code == 200
    assert painel.dados.get_user_profile('22')['expiration_date'].startswith(esperado)


@pytest.mark.parametrize('ano,ultimo', [(2027, 28), (2028, 29)])
def test_ancora_e_hora_local(painel, client, monkeypatch, ano, ultimo):
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(subscription_manager, 'get_localzone', lambda: ZoneInfo('America/Sao_Paulo'))
    monkeypatch.setattr(subscription_manager, 'load_or_create_config', lambda: dict(
        UNIVERSAL_EXPIRATION_ENABLED=True, UNIVERSAL_EXPIRATION_TIME='23:59'))
    painel.dados.set_user_profile('22', dict(expiration_date=f'{ano}-02-01T02:59:00+00:00', billing_day=31))
    for mes_dia in (f'02-{ultimo}', '03-31', '04-30', '05-31'):
        assert client.post(RENOVAR, json=_pedido(client, expiration_time='12:00')).status_code == 200
        perfil = painel.dados.get_user_profile('22')
        assert perfil['expiration_date'] == f'{ano}-{mes_dia}T23:59:00-03:00'
        assert perfil['billing_day'] == 31
        assert list(painel.agenda.jobs) == [perfil['expiration_job_id']]


@pytest.mark.parametrize('estado', ['vencido', 'teste', 'convite', 'inativo', 'sem_acesso'])
def test_transicao_de_assinatura(painel, client, monkeypatch, estado):
    monkeypatch.setattr(subscription_manager, 'reimportar_no_seerr', Mock())
    campos = dict(expiration_date='2026-12-15T12:00:00+00:00')
    if estado == 'teste':
        campos.update(expiration_date=None, trial_end_date=JANEIRO, trial_job_id='teste')
        painel.agenda.jobs['teste'] = {}
    elif estado == 'convite':
        campos.update(pending_invite_link='convite')
    elif estado in ('inativo', 'sem_acesso'):
        campos.update(status='inactive')
        if estado == 'sem_acesso':
            painel.servidor.restaurar_acesso.return_value = dict(success=False)
    painel.dados.set_user_profile('22', campos)
    resp = client.post(RENOVAR, json=_pedido(client))
    assert resp.status_code == 200 and resp.json['pending'] == (estado == 'sem_acesso')
    perfil = painel.dados.get_user_profile('22')
    assert perfil['expiration_date'].startswith('2027-02-')
    assert not perfil['trial_job_id'] and not perfil['trial_end_date']
    assert list(painel.agenda.jobs) == [perfil['expiration_job_id']]
    assert perfil['pending_invite_link'] == campos.get('pending_invite_link')
    assert perfil['status'] == ('inactive' if estado == 'sem_acesso' else 'active')
    assert len(painel.dados.get_payments_by_user('22')) == 1


@pytest.mark.parametrize('metodo', ['add_manual_payment', '_criar_notificacao', 'add_job'])
def test_falha_intermediaria_preserva_pagamento_e_tarefa(painel, client, monkeypatch, metodo):
    _pix(painel.dados)
    alvo = painel.agenda if metodo == 'add_job' else painel.dados
    monkeypatch.setattr(alvo, metodo, Mock(side_effect=RuntimeError('falha simulada')))
    antes = painel.dados.get_user_profile('22')
    r = client.post(RENOVAR, json=_pedido(client))
    assert r.status_code == 500 and r.json['reason'] == 'unknown'
    assert painel.dados.get_user_profile('22') == antes
    assert painel.agenda.jobs == {'antes': {}}
    assert len(painel.dados.get_payments_by_user('22')) == 1
    assert painel.dados.get_pix_payment('pix')['status'] == 'CONCLUIDA'
    assert not painel.dados.get_notifications()
    painel.servidor.notifier_manager.send_renewal_notification.assert_not_called()
    painel.auditoria.assert_not_called()


def test_reenvio_apos_perda_de_resposta(painel, client):
    enviar = painel.servidor.notifier_manager.send_renewal_notification
    enviar.side_effect = TimeoutError()
    pedido = _pedido(client)
    assert client.post(RENOVAR, json=pedido).status_code == 200
    assert client.post(RENOVAR, json=pedido).status_code == 409
    assert len(painel.dados.get_payments_by_user('22')) == 1
    assert len(painel.dados.get_notifications()) == 1
    enviar.assert_called_once()
    painel.auditoria.assert_called_once()


@pytest.mark.parametrize('pix', [False, True])
def test_renovacoes_concorrentes_aguardam_a_mesma_trava(painel, app, client, monkeypatch, pix):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services.media_server import reativacao

    pedido = _pedido(client)
    trava = reativacao.trava_por_chave
    encontro = Barrier(3, timeout=5)

    def aguardar(tipo, uid):
        assert (tipo, str(uid)) == ('acesso', '22')
        encontro.wait()
        return trava(tipo, uid)

    def enviar():
        with app.test_client() as aba:
            _autenticar(aba, 1, 'admin')
            return aba.post(RENOVAR, json=pedido).status_code

    monkeypatch.setattr(reativacao, 'trava_por_chave', aguardar)
    with ThreadPoolExecutor(max_workers=2) as pool:
        with trava('acesso', '22'):
            respostas = [pool.submit(enviar) for _ in range(2)]
            encontro.wait()
            if pix:
                _pix(painel.dados)
        assert sorted(r.result(timeout=5) for r in respostas) == ([409, 409] if pix else [200, 409])
    extensions.db.session.expire_all()
    assert len(painel.dados.get_payments_by_user('22')) == 1
    assert len(painel.dados.get_notifications()) == (0 if pix else 1)
    assert painel.servidor.notifier_manager.send_renewal_notification.call_count == (0 if pix else 1)
    assert painel.dados.get_user_profile('22')['expiration_date'] == (ABRIL if pix else '2027-02-15T18:00:00+00:00')


def test_remover_e_voltar_a_renovar_nao_reutiliza_recibo(painel, client):
    for _ in range(2):
        leitura = client.get(PERFIL).json
        remocao = dict(expiration_datetime_local=None, confirm_replace=True, version=leitura['expiration_version'])
        assert client.post(PERFIL, json=remocao).status_code == 200
        pedido = _pedido(client)
        assert client.post(RENOVAR, json=pedido).status_code == 200
        assert client.post(RENOVAR, json=pedido).status_code == 409
    assert len(painel.dados.get_payments_by_user('22')) == 2


def test_versao_mudou_mesmo_que_o_pagamento_tenha_escolhido_a_mesma_data(painel, client):
    versao = client.get(PERFIL).json['expiration_version']
    _pix(painel.dados)
    resposta = client.post(PERFIL, json=dict(expiration_datetime_local=ABRIL, version=versao))
    assert resposta.status_code == 409 and resposta.json['reason'] == 'profile_changed'
    assert painel.agenda.jobs == {'antes': {}}


@pytest.mark.parametrize('limpar', [True, False])
def test_tarefa_antiga_que_nao_foi_cancelada_nao_bloqueia(painel, client, app, monkeypatch, limpar):
    from app import scheduler
    monkeypatch.setattr(scheduler, '_app', app)
    monkeypatch.setattr(scheduler, 'datetime', Relogio)
    monkeypatch.setattr(painel.agenda, 'remove_job', Mock(side_effect=RuntimeError()))
    if limpar:
        versao = client.get(PERFIL).json['expiration_version']
        pedido = dict(expiration_datetime_local=None, confirm_replace=True, version=versao)
        assert client.post(PERFIL, json=pedido).status_code == 200
    else:
        assert client.post(RENOVAR, json=_pedido(client)).status_code == 200
    atual = painel.dados.get_user_profile('22')
    assert 'antes' in painel.agenda.jobs
    scheduler.end_subscription_job('22')
    painel.servidor.block_user.assert_not_called()
    assert painel.dados.get_user_profile('22') == atual
