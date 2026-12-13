"""Regressões para falhas entre o commit financeiro e os serviços externos."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from app import extensions, scheduler
from app.models import PixPayment
from app.services import pendencias
from app.services.media_server.reativacao import tentar_importacao
from tests.test_reativacao_seerr import plex  # noqa: F401
from tests.test_recuperacao import disputar


@pytest.fixture
def api(app, monkeypatch, config_file):
    from app.blueprints.api import payments
    config_file(IS_CONFIGURED=True)
    monkeypatch.setattr(scheduler, '_app', app)
    monkeypatch.setattr(payments, '_cursor_conciliacao', '')
    monkeypatch.setattr(payments, 'threading', Mock())
    monkeypatch.setattr(payments, '_avisar_upgrade', Mock())
    monkeypatch.setattr(payments, '_avisar_renovacao', Mock())
    return payments


def cobranca(dados, gateway='GATES2B', estado='ATIVA', upgrade=False):
    dados.set_user_profile('42', {'username': 'ana', 'screen_limit': 1, 'status': 'active'})
    dados.create_pix_payment('tx', '42', 'ana', 20, gateway, 3, 'reg123', is_proration=upgrade)
    if estado != 'ATIVA':
        PixPayment.query.filter_by(txid='tx').update({'status': estado})
        extensions.db.session.commit()


@pytest.mark.parametrize('gateway', ['GATES2B', 'BPIX'])
@pytest.mark.parametrize('origem', ['status', 'agendador'])
def test_consulta_real_e_confirmacao_unica(api, data_manager, client, monkeypatch, gateway, origem):
    from app.services import gates2b_manager

    cobranca(data_manager, gateway)
    monkeypatch.setattr(extensions.gates2b_manager, 'auth_token', 'teste')
    if gateway == 'GATES2B':
        caminho = 'charge/me/tx'
        corpo = dict(id='tx', grossAmount='20.00', currency='BRL', status='PAID',
                     externalReference='reg123', refundedAmount='0.00')
    else:
        caminho = 'payments/reg123'
        corpo = dict(id='reg123', transaction_pix_id='tx', amount=20, international_status='PAYMENT_RECEIVED')
    resposta = Mock(status_code=200)
    resposta.json.return_value = corpo
    consulta = Mock(return_value=resposta)
    monkeypatch.setattr(gates2b_manager.requests, 'get', consulta)
    if origem == 'status':
        assert client.get('/api/payments/status/tx').get_json()['financial_confirmed']
    else:
        scheduler.conciliar_pix()
    scheduler.conciliar_pix()
    consulta.assert_called_once_with('https://api.gates2b.com/' + caminho,
                                     headers={'Authorization': 'Bearer teste'}, timeout=10, allow_redirects=False)
    assert data_manager.get_pix_payment('tx')['status'] == 'PROCESSANDO'
    assert pendencias.pendentes('pix') == ['tx']
    api.threading.Thread.assert_called_once()


@pytest.mark.parametrize('alteracao', [
    dict(grossAmount=None), dict(grossAmount='19.99'), dict(grossAmount='NaN'), dict(currency='USD'),
    dict(id='outro'), dict(status='PARTIAL'), dict(refundedAmount='10.00'),
    dict(refundedAmount='erro'), dict(lastConfirmedAttempt={'status': 'FAILED'}),
    dict(externalReference='outro'), dict(lastConfirmedAttempt={'paymentMethod': 'CARD'}),
])
def test_detalhe_incompativel_nao_confirma(api, data_manager, monkeypatch, alteracao):
    from app.services import gates2b_manager

    cobranca(data_manager)
    monkeypatch.setattr(extensions.gates2b_manager, 'auth_token', 'teste')
    resposta = Mock(status_code=200)
    resposta.json.return_value = dict(dict(id='tx', status='PAID', grossAmount='20.00'), **alteracao)
    monkeypatch.setattr(gates2b_manager.requests, 'get', Mock(return_value=resposta))
    scheduler.conciliar_pix()
    assert data_manager.get_pix_payment('tx')['status'] == 'ATIVA'
    api.threading.Thread.assert_not_called()


def test_webhook_sem_valor_nao_inventa_o_total(api, client, data_manager):
    from app.services.gates2b_manager import assinatura_retorno

    cobranca(data_manager)
    client.post('/api/payments/webhook/gates2b', json=dict(id='tx', status='PAID'),
                query_string=dict(assinatura=assinatura_retorno('reg123')))
    assert data_manager.get_pix_payment('tx')['status'] == 'ATIVA'
    api.threading.Thread.assert_not_called()


@pytest.mark.parametrize('estado', ['FALHOU', 'PROCESSANDO', 'REVERTIDO', 'CONCLUIDA'])
def test_legado_exige_revisao_sem_reabrir(api, data_manager, estado, monkeypatch, client):
    cobranca(data_manager, estado=estado)
    consulta = Mock(return_value=dict(success=True, data=dict(id='tx', status='PAID', grossAmount='20')))
    monkeypatch.setattr(extensions.gates2b_manager, 'detail_pix_charge', consulta)
    for _ in range(2):
        scheduler.conciliar_pix()
        scheduler.recuperar_pix()
    revisar = estado in ('FALHOU', 'PROCESSANDO')
    assert consulta.call_count == int(revisar)
    assert pendencias.existe('pix_revisao', 'tx') == revisar
    assert not pendencias.pendentes('pix')
    assert data_manager.get_pix_payment('tx')['status'] == estado
    assert not data_manager.get_user_profile('42')['expiration_date']
    if revisar:
        status = client.get('/api/payments/status/tx').get_json()
        assert status['financial_confirmed'] and status['requires_review'] and status['applied'] is None
    api.threading.Thread.assert_not_called()


@pytest.mark.parametrize('falha', [ConnectionError(), False, {'success': False}])
def test_upgrade_recupera_apenas_telas_e_respeita_plano_atual(api, data_manager, monkeypatch, falha):
    cobranca(data_manager, upgrade=True)
    data_manager.confirmar_recebimento_pix('tx')
    sincronizar = Mock(side_effect=[falha, True])
    monkeypatch.setattr(extensions.media_server, 'update_screen_limit', sincronizar)
    scheduler.recuperar_pix()
    assert data_manager.get_pix_payment('tx')['status'] == 'CONCLUIDA'
    assert data_manager.get_user_profile('42')['screen_limit'] == 3
    assert pendencias.pendentes('telas') == ['42']
    assert not pendencias.pendentes('pix')
    extensions.db.session.remove()
    data_manager.set_user_profile('42', {'screen_limit': 4})
    scheduler.recuperar_pix()
    scheduler.recuperar_pix()
    assert [c.args for c in sincronizar.call_args_list] == [('42', 3), ('42', 4)]
    assert not pendencias.pendentes('telas')
    assert not data_manager.get_user_profile('42')['expiration_date']


def test_token_aguarda_convite_e_retomada_e_atomica(api, data_manager, app, monkeypatch):
    cobranca(data_manager)
    anterior = data_manager.get_user_profile('42')['payment_token']
    data_manager.confirmar_recebimento_pix('tx')
    data_manager.salvar_renovacao_pix('tx', '42', dict(pending_invite_link='convite'))
    scheduler.recuperar_pix()
    assert data_manager.get_user_profile('42')['payment_token'] == anterior
    data_manager.set_user_profile('42', dict(pending_invite_link=None))
    with monkeypatch.context() as patch:
        patch.setattr(extensions.data_manager, 'rodar_payment_token', Mock(side_effect=ConnectionError()))
        scheduler.recuperar_pix()
    assert pendencias.pendentes('pix_token') == ['tx']
    extensions.db.session.remove()
    disputar(app, lambda i: api.recuperar_efeito('pix_token', 'tx'))
    novo = data_manager.get_user_profile('42')['payment_token']
    assert novo != anterior
    scheduler.recuperar_pix()
    assert data_manager.get_user_profile('42')['payment_token'] == novo
    assert not pendencias.pendentes('pix_token')


def test_link_mais_recente_nao_e_invalidado(api, data_manager):
    cobranca(data_manager)
    data_manager.confirmar_recebimento_pix('tx')
    data_manager.salvar_renovacao_pix('tx', '42', {})
    novo = data_manager.rodar_payment_token('42')
    scheduler.recuperar_pix()
    assert data_manager.get_user_profile('42')['payment_token'] == novo
    assert not pendencias.pendentes('pix_token')


def test_credito_da_indicacao_apos_queda_nao_duplica(api, data_manager, config_file, monkeypatch):
    config_file(REFERRAL_ENABLED=True, REFERRAL_REWARD_TYPE='credit', REFERRAL_REWARD_CREDIT=5)
    cobranca(data_manager)
    data_manager.set_user_profile('10', dict(username='bia'))
    data_manager.add_manual_payment('10', 'bia', 10, 'Plano', '2026-01-01')
    extensions.db.session.commit()
    assert data_manager.vincular_indicacao('42', '10')
    data_manager.confirmar_recebimento_pix('tx')
    data_manager.salvar_renovacao_pix('tx', '42', {})
    extensions.db.session.remove()  # queda antes de notificar e premiar
    gestor = extensions.referral_manager
    with monkeypatch.context() as patch:
        patch.setattr(gestor, 'reward_referrer_on_payment', Mock(return_value={'success': False}))
        scheduler.recuperar_pix()
    assert pendencias.pendentes('pix_indicacoes') == ['tx']
    with monkeypatch.context() as patch:
        patch.setattr(gestor, 'liberar_recompensas_retidas', Mock(side_effect=ConnectionError()))
        scheduler.recuperar_pix()
    assert data_manager.get_user_profile('10')['referral_credit'] == 5
    assert pendencias.pendentes('pix_indicacoes') == ['tx']
    scheduler.recuperar_pix()
    assert not pendencias.pendentes('pix_indicacoes')
    assert data_manager.get_user_profile('10')['referral_credit'] == 5


@pytest.mark.parametrize('operacao', ['bloqueio', 'revogacao'])
def test_importacao_em_andamento_perde_para_revogacao(api, app, plex, data_manager, operacao):
    servidor = plex.servidor
    seerr = servidor.requests_manager
    iniciou, continuar = Event(), Event()

    def importar(*args):
        iniciou.set()
        assert continuar.wait(5)
        return {'success': True}

    seerr.import_user = Mock(side_effect=importar)
    seerr.remove_user = Mock(side_effect=[{'success': False}, {'success': True}])
    data_manager.set_user_profile('42', dict(status='active'), reimportar=True)

    def executar(func):
        with app.test_request_context('/'):
            return func()

    with ThreadPoolExecutor(max_workers=2) as pool:
        tentativa = pool.submit(executar, lambda: tentar_importacao(servidor, '42'))
        assert iniciou.wait(5)
        if operacao == 'bloqueio':
            data_manager.add_blocked_user('42', 'ana')
        else:
            servidor.users.get_user_by_id = Mock(return_value=vars(plex.conta))
            revogar = pool.submit(executar, lambda: servidor.toggle_overseerr_access('42', False))
        continuar.set()
        tentativa.result(timeout=5)
        if operacao == 'revogacao':
            assert not revogar.result(timeout=5)['success']
    extensions.db.session.remove()
    assert pendencias.pendentes('seerr_remover') == ['42']
    scheduler.recuperar_seerr()
    scheduler.recuperar_seerr()
    assert not pendencias.pendentes('seerr_remover')
    assert not pendencias.pendentes('seerr')
    assert seerr.import_user.call_count == 1
    assert seerr.remove_user.call_count == 2
    assert data_manager.get_user_profile('42')['overseerr_access'] == (operacao == 'bloqueio')


def test_copia_anterior_a_revogacao_nao_restaura_acesso(api, data_manager):
    data_manager.set_user_profile('42', dict(username='ana', overseerr_access=True))
    perfil = data_manager.get_user_profile('42')
    data_manager.definir_permissao_seerr('42', False)
    data_manager.set_user_profile('42', perfil, reimportar=True)
    assert not data_manager.get_user_profile('42')['overseerr_access']
    assert not pendencias.existe('seerr', '42')
    assert pendencias.existe('seerr_remover', '42')


def test_bloqueio_durante_concessao_explicita(api, plex, data_manager):
    servidor = plex.servidor
    servidor.users.get_user_by_id = Mock(return_value=vars(plex.conta))
    seerr = servidor.requests_manager

    def importar(*args):
        data_manager.add_blocked_user('42', 'ana')
        return {'success': True}

    data_manager.set_user_profile('42', dict(status='active', overseerr_access=False))
    seerr.import_user = Mock(side_effect=importar)
    seerr.remove_user = Mock(return_value={'success': True})
    assert not servidor.toggle_overseerr_access('42', True)['success']
    seerr.remove_user.assert_called_once()
    assert not data_manager.get_user_profile('42')['overseerr_access']


def test_resumo_distingue_legado_confirmado(api, client, data_manager, config_file):
    config_file(IS_CONFIGURED=True, ADMIN_USER='dono', ADMIN_USER_ID='1')
    with client.session_transaction() as sessao:
        sessao['user_details'] = {'id': '1', 'username': 'dono', 'role': 'admin', 'email': 'dono@exemplo.test'}
        sessao['_user_id'] = '1'
        sessao['_fresh'] = True
    cobranca(data_manager, estado='FALHOU')
    assert data_manager.registrar_revisao_pix('tx', 'FALHOU')
    resposta = client.get('/api/payments/financial/summary').get_json()
    assert resposta['pending_review'][0]['confirmed_for_review'] is True
