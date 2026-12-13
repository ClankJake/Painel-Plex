"""Concorrência e retomada após falhas, com SQLite e sessões independentes."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from unittest.mock import Mock

import pytest

from app import extensions, scheduler, sockets
from app.models import PixPayment
from app.services import pendencias
from app.services.media_server.reativacao import confirmar_retorno
from tests.test_reativacao_seerr import plex, confirmar
from tests.test_users_api_authorization import _autenticar


def disputar(app, func):
    inicio = Barrier(2)

    def executar(i):
        with app.test_request_context('/'):
            inicio.wait(timeout=5)
            return func(i)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(executar, (0, 1)))


def test_reserva_consumo_e_conclusao_concorrentes(app, data_manager):
    dados = data_manager
    dados.set_user_profile('1', {'username': 'ana', 'referral_credit': 10})

    def reservar(i):
        try:
            dados.create_pix_payment(str(i), '1', 'ana', 12, 'EFI', 2, 'ref', referral_credit_used=8)
            return str(i)
        except ValueError:
            return None

    txid, = filter(None, disputar(app, reservar))
    assert dados.get_available_referral_credit('1') == 2
    assert sum(disputar(app, lambda i: dados.consume_referral_credit('1', 5))) == 2
    dados.update_pix_payment_status(txid, 'PROCESSANDO')
    assert sum(disputar(app, lambda i: dados.concluir_pagamento_pix(txid))) == 1
    assert dados.get_user_profile('1')['referral_credit'] == 0


def test_seerr_persiste_e_revalida_permissoes(app, plex, data_manager, monkeypatch):
    monkeypatch.setattr(scheduler, '_app', app)
    dados = data_manager
    dados.set_user_profile('42', dict(allow_downloads=True, screen_limit=3, libraries='["Cinema"]'))
    plex.pedido.side_effect = ConnectionError()
    plex.servidor.renew_subscription('42', 1)
    extensions.db.session.remove()
    assert pendencias.pendentes('seerr') == ['42']
    perfil = dados.get_user_profile('42')
    assert perfil['expiration_date'] and perfil['allow_downloads'] and perfil['screen_limit'] == 3
    assert 'Cinema' in perfil['libraries']
    plex.pedido.side_effect = None
    scheduler.recuperar_seerr()
    scheduler.recuperar_seerr()
    assert plex.pedido.call_count == 2
    assert pendencias.pendentes('seerr') == []
    dados.set_user_profile('42', {'status': 'inactive'})
    plex.pedido.return_value = {'success': False}
    confirmar_retorno(plex.servidor, dados, dados.get_user_profile('42'))
    dados.set_user_profile('42', {'overseerr_access': False})
    scheduler.recuperar_seerr()
    assert [c.args[0] for c in plex.pedido.call_args_list] == ['POST', 'POST', 'POST', 'GET']
    assert not pendencias.pendentes('seerr')
    assert pendencias.pendentes('seerr_remover') == ['42']
    plex.pedido.return_value = {'success': True, 'data': {'results': []}}
    scheduler.recuperar_seerr()
    assert not pendencias.pendentes('seerr_remover')


def test_login_sincronizacao_e_convite_concorrentes(app, plex, data_manager):
    perfil = data_manager.get_user_profile('42')
    disputar(app, lambda i: confirmar_retorno(plex.servidor, data_manager, perfil))
    assert plex.pedido.call_count == 1
    data_manager.set_user_profile('42', {'pending_invite_link': 'https://plex.test'})
    respostas = disputar(app, lambda i: confirmar(app.test_client(), plex).status_code)
    assert respostas == [200, 200]
    assert plex.pedido.call_count == 2
    assert plex.servidor.invites.accept_invite_via_token.call_count == 1


@pytest.fixture
def pago(app, plex, data_manager, monkeypatch):
    from app.blueprints.api import payments

    monkeypatch.setattr(scheduler, '_app', app)
    monkeypatch.setattr(payments, '_processar_indicacoes_apos_pagamento', Mock())
    monkeypatch.setattr(payments, '_avisar_renovacao', Mock())
    monkeypatch.setattr(plex.servidor, 'notifier_manager', Mock(link_shortener=None))
    data_manager.add_referral_credit('42', 10)
    data_manager.create_coupon(dict(code='PROMO', discount_type='fixed', value=2, max_uses=2))
    data_manager.create_pix_payment('p', '42', 'ana', 20, 'EFI', 2, 'ref', coupon_code='PROMO',
                                    referral_credit_used=8)
    with monkeypatch.context() as patch:
        patch.setattr(payments, 'threading', Mock())
        resultado = disputar(app, lambda i: payments._process_successful_payment('p'))
    assert resultado.count(True) == 1
    assert pendencias.pendentes('pix') == ['p']
    return plex


def test_retomada_depois_de_rollback_e_sem_repetir(app, client, pago, data_manager, monkeypatch):
    from app.blueprints.api import payments

    dados = data_manager
    with monkeypatch.context() as patch:
        patch.setattr(dados, '_registrar_cupom', Mock(side_effect=RuntimeError()))
        patch.setattr(extensions.data_manager, '_registrar_cupom', Mock(side_effect=RuntimeError()))
        scheduler.recuperar_pix()
    extensions.db.session.remove()
    assert not dados.get_user_profile('42')['expiration_date']
    assert dados.get_user_profile('42')['referral_credit'] == 10
    estado = client.get('/api/payments/status/p').get_json()
    assert estado['financial_confirmed'] and not estado['applied']
    disputar(app, lambda i: payments._run_payment_processing_in_thread(app, 'p'))
    extensions.db.session.remove()
    perfil = dados.get_user_profile('42')
    assert perfil['expiration_date'] and perfil['referral_credit'] == 2
    assert dados.get_coupon_by_code('PROMO')['use_count'] == 1
    assert dados.get_pix_payment('p')['status'] == 'CONCLUIDA'
    assert not pendencias.pendentes('pix')
    scheduler.recuperar_pix()
    assert perfil['expiration_date'] == dados.get_user_profile('42')['expiration_date']
    assert pago.servidor.invites.send_invite.call_count == 1


def test_indisponibilidade_e_convite_pendente(app, pago, data_manager):
    convites = pago.servidor.invites.send_invite
    convites.return_value = {'success': False}
    scheduler.recuperar_pix()
    assert data_manager.get_pix_payment('p')['status'] == 'PROCESSANDO'
    convites.return_value = {'success': True, 'invite_token': 'pendente'}
    scheduler.recuperar_pix()
    assert data_manager.get_pix_payment('p')['status'] == 'CONCLUIDA'
    perfil = data_manager.get_user_profile('42')
    assert perfil['pending_invite_link'] and perfil['payment_token'] == pago.token
    pago.pedido.assert_not_called()


def test_conciliacao_tardia_valida_total_e_sobrevive_limpeza(app, data_manager, monkeypatch):
    from app.blueprints.api import payments

    dados = data_manager
    dados.set_user_profile('1', {'username': 'ana'})
    dados.create_pix_payment('tardia', '1', 'ana', 10, 'EFI', 1, 'ref')
    antiga = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    PixPayment.query.update({'created_at': antiga})
    extensions.db.session.commit()
    dados.delete_old_pending_payments(3)
    consulta = Mock(return_value=dict(success=True, data=dict(status='CONCLUIDA', pix=[dict(valor='1.00')])))
    monkeypatch.setattr(extensions.efi_manager, 'detail_pix_charge', consulta)
    monkeypatch.setattr(payments, 'threading', Mock())
    with app.test_request_context('/'):
        payments.conciliar_cobrancas()
        assert dados.get_pix_payment('tardia')['status'] == 'ATIVA'
        consulta.return_value['data']['pix'][0]['valor'] = '10.00'
        payments.conciliar_cobrancas()
    assert dados.get_pix_payment('tardia')['status'] == 'PROCESSANDO'
    assert not dados.delete_old_pending_payments(3)
    assert pendencias.pendentes('pix') == ['tardia']


@pytest.mark.parametrize('logout', [True, False])
def test_revoga_socket(app, client, config_file, monkeypatch, logout):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1')
    _autenticar(client, '1', 'admin')
    with client.session_transaction() as sessao:
        import secrets
        sessao['dashboard_id'] = secrets.token_hex()
    monkeypatch.setattr(sockets, 'background_task_greenlet', True)
    socket = extensions.socketio.test_client(app, namespace='/dashboard', flask_test_client=client)
    assert socket.is_connected('/dashboard')
    if logout:
        with app.test_request_context():
            from flask import url_for
            rota = url_for('auth.logout')
        client.get(rota)
    else:
        config_file(ADMIN_USER_ID='2')
        extensions.socketio.emit('dashboard_update', {}, namespace='/dashboard')
    assert not socket.is_connected('/dashboard')


@pytest.mark.parametrize('automatico', [False, True])
def test_reaplicar_horarios(client, app, db_session, config_file, monkeypatch, automatico):
    from app.blueprints.api import system

    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', CLEANUP_TIME='02:00', BACKUP_ENABLED=False)
    _autenticar(client, '1', 'admin')
    agenda = Mock()
    agenda.reschedule_job.side_effect = [RuntimeError(), None]
    agenda.add_job.side_effect = [RuntimeError(), None]
    monkeypatch.setattr(system, 'scheduler', agenda)
    dados = dict(CLEANUP_TIME='04:15', BACKUP_ENABLED=True, BACKUP_TIME='03:15')
    client.post('/api/system/settings', json=dados)
    assert set(pendencias.pendentes('horario')) == {'cleanup_job', 'backup_job'}
    if automatico:
        monkeypatch.setattr(scheduler, '_app', app)
        scheduler.recuperar_horarios()
    else:
        client.post('/api/system/settings', json=dados)
    assert not pendencias.pendentes('horario')
    assert agenda.add_job.call_count == agenda.reschedule_job.call_count == 2


def test_confirmacao_tardia_nao_toma_reserva_de_outra_cobranca(app, data_manager, monkeypatch):
    from app.blueprints.api import payments

    dados = data_manager
    dados.set_user_profile('1', {'username': 'ana', 'referral_credit': 10})
    dados.create_pix_payment('antiga', '1', 'ana', 2, 'EFI', 1, 'a', referral_credit_used=8)
    PixPayment.query.update({'created_at': (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()})
    extensions.db.session.commit()
    dados.create_pix_payment('nova', '1', 'ana', 2, 'EFI', 1, 'b', referral_credit_used=8)
    monkeypatch.setattr(payments, 'threading', Mock())
    with app.test_request_context('/'):
        assert payments._process_successful_payment('antiga')
        assert payments._process_successful_payment('nova')
    assert dados.get_reserved_referral_credit('1') == 8
    assert pendencias.pendentes('pix_sem_saldo') == ['antiga']
    assert dados.concluir_pagamento_pix('nova')
    with pytest.raises(ValueError):
        dados.garantir_reserva_pix('antiga', '1', 8)
    assert dados.get_user_profile('1')['referral_credit'] == 2
    assert not dados.delete_pix_payment('antiga')
    assert not dados.update_pix_payment_status('nova', 'ATIVA')
    dados.add_referral_credit('1', 6)
    dados.garantir_reserva_pix('antiga', '1', 8)
    assert dados.concluir_pagamento_pix('antiga')
    assert dados.get_user_profile('1')['referral_credit'] == 0


def test_reversao_interrompe_recuperacao(pago, data_manager):
    assert data_manager.update_pix_payment_status('p', 'REVERTIDO')
    assert not data_manager.update_pix_payment_status('p', 'PROCESSANDO')
    scheduler.recuperar_pix()
    assert not pendencias.pendentes('pix')
    assert not data_manager.get_user_profile('42')['expiration_date']
    assert data_manager.get_available_referral_credit('42') == 10


def test_gates2b_exige_assinatura_da_cobranca_e_confere_valor(
        app, client, data_manager, config_file, monkeypatch):
    from app.blueprints.api import payments
    from app.services.gates2b_manager import assinatura_retorno

    config_file(IS_CONFIGURED=True)
    data_manager.set_user_profile('1', {'username': 'ana'})
    data_manager.create_pix_payment('g', '1', 'ana', 20, 'GATES2B', 2, 'ref')
    monkeypatch.setattr(payments, 'threading', Mock())
    url = '/api/payments/webhook/gates2b'
    corpo = dict(id='tentativa', chargeId='g', status='PAID', grossAmount='20.00')
    assert client.post(url, json=corpo).status_code == 403
    assert client.post(url, json=corpo, query_string=dict(assinatura=assinatura_retorno('outra'))).status_code == 403
    assinatura = dict(assinatura=assinatura_retorno('ref'))
    client.post(url, json=dict(corpo, grossAmount='1.00'), query_string=assinatura)
    assert data_manager.get_pix_payment('g')['status'] == 'ATIVA'
    for _ in range(2):
        assert client.post(url, json=corpo, query_string=assinatura).status_code == 200
    assert data_manager.get_pix_payment('g')['status'] == 'PROCESSANDO'
    payments.threading.Thread.assert_called_once()


@pytest.mark.parametrize('proporcional,total', [(True, 500), (False, 2200)])
def test_previa_e_envio_ao_gateway(client, data_manager, config_file, monkeypatch, proporcional, total):
    config_file(IS_CONFIGURED=True, SCREEN_PRICES={'1': 20, '3': 60}, REFERRAL_ENABLED=True, EFI_ENABLED=True)
    data_manager.set_user_profile('42', dict(username='ana', screen_limit=1, referral_credit=8, email='ana@test'))
    data_manager.create_coupon(dict(code='METADE', discount_type='percentage', value=50, max_uses=1))
    _autenticar(client, '42', 'user')
    gateway = Mock(return_value={'success': True})
    monkeypatch.setattr(extensions.efi_manager, 'create_pix_charge', gateway)
    monkeypatch.setattr(extensions.pricing_manager, 'requires_proration_for_upgrade', lambda p: False)
    monkeypatch.setattr(extensions.pricing_manager, 'calculate_upgrade_proration',
                        lambda uid, telas: dict(eligible=True, amount=10, is_free=False))
    ip = {'REMOTE_ADDR': '192.0.2.91' if proporcional else '192.0.2.92'}
    plano = dict(screens='3', proration=proporcional)
    previa = client.post('/api/payments/validate-coupon', json=dict(plano, code='metade'), environ_base=ip)
    assert previa.get_json()['discounted_price'] == total / 100
    cobranca = dict(plano, coupon_code='METADE', expected_cents=total, provider='EFI')
    url = '/api/payments/create-charge'
    assert client.post(url, json=dict(cobranca, expected_cents=total + 1), environ_base=ip).status_code == 409
    gateway.assert_not_called()
    assert client.post(url, json=cobranca, environ_base=ip).get_json()['success']
    assert gateway.call_args.args[1:] == (total / 100, 3, 'METADE')
    assert gateway.call_args.kwargs == dict(is_proration=proporcional, referral_credit_used=0 if proporcional else 8)


def test_upgrade_gratuito_valida_antes_de_alterar(client, data_manager, config_file, monkeypatch):
    config_file(IS_CONFIGURED=True, SCREEN_PRICES={'1': 15, '2': 30})
    data_manager.set_user_profile('42', dict(username='ana', screen_limit=1, email='ana@test'))
    _autenticar(client, '42', 'user')
    monkeypatch.setattr(extensions.pricing_manager, 'calculate_upgrade_proration',
                        lambda uid, telas: dict(eligible=True, amount=0.25, is_free=True))
    alterar = Mock()
    monkeypatch.setattr(extensions.media_server, 'update_screen_limit', alterar)
    ip = {'REMOTE_ADDR': '192.0.2.93'}
    url = '/api/payments/create-charge'
    plano = dict(screens='2', proration=True, expected_cents=0)
    assert client.post(url, json=dict(plano, expected_cents=25), environ_base=ip).status_code == 409
    assert client.post(url, json=dict(plano, coupon_code='INVALIDO'), environ_base=ip).status_code == 400
    alterar.assert_not_called()
    assert client.post(url, json=plano, environ_base=ip).get_json()['free_upgrade']
    assert data_manager.get_user_profile('42')['screen_limit'] == 2
    assert not data_manager.get_user_profile('42')['expiration_date']


def test_falha_apos_commit_nao_renova_de_novo(pago, data_manager, monkeypatch):
    from app.blueprints.api import payments

    monkeypatch.setattr(payments, '_avisar_renovacao', Mock(side_effect=ConnectionError()))
    scheduler.recuperar_pix()
    vencimento = data_manager.get_user_profile('42')['expiration_date']
    assert vencimento and data_manager.get_pix_payment('p')['status'] == 'CONCLUIDA'
    scheduler.recuperar_pix()
    assert data_manager.get_user_profile('42')['expiration_date'] == vencimento
    assert data_manager.get_user_profile('42')['referral_credit'] == 2
    assert pago.servidor.invites.send_invite.call_count == 1


def test_lista_anterior_ao_pagamento_nao_desfaz_reativacao(client, pago, data_manager, monkeypatch):
    _autenticar(client, '1', 'admin')
    monkeypatch.setattr(pago.servidor, 'is_connected', lambda: True)
    monkeypatch.setattr(pago.servidor, 'get_libraries', lambda: [])

    def consultar(force_refresh=False):
        scheduler.recuperar_pix()
        return []

    monkeypatch.setattr(pago.servidor, 'get_all_users', consultar)
    resposta = client.get('/api/users/status')
    assert resposta.status_code == 200
    assert resposta.get_json()['users'][0]['status'] == 'active'
    perfil = data_manager.get_user_profile('42')
    assert perfil['expiration_date'] and perfil['status'] == 'active'
    assert perfil['screen_limit'] == 2 and perfil['overseerr_access']


def test_aceite_login_e_pix_disputam_o_mesmo_retorno(app, pago, data_manager):
    from app.blueprints.api import payments

    anterior = data_manager.get_user_profile('42')

    def executar(i):
        if i:
            return payments._run_payment_processing_in_thread(app, 'p')
        return confirmar_retorno(pago.servidor, data_manager, anterior)

    disputar(app, executar)
    assert data_manager.get_pix_payment('p')['status'] == 'CONCLUIDA'
    assert data_manager.get_user_profile('42')['status'] == 'active'
    assert pago.servidor.invites.send_invite.call_count <= 1
    assert pago.pedido.call_count == 1


def test_meio_centavo_e_arredondado_antes_do_credito(data_manager, config_file):
    config_file(SCREEN_PRICES={'1': 19.99}, REFERRAL_ENABLED=True)
    data_manager.set_user_profile('42', dict(username='ana', referral_credit=3))
    data_manager.create_coupon(dict(code='METADE', discount_type='percentage', value=50, max_uses=1))
    preco = extensions.pricing_manager.calculate_price('1', 'METADE', '42', apply_referral_credit=True)
    assert preco['referral_credit_applied'] == 3
    assert preco['discounted_price'] == 7
