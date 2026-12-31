"""A rede pode cair entre a emissão no banco e a resposta ao assinante."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

from app import extensions
from app.models import PixPayment
from tests.test_users_api_authorization import _autenticar

pytestmark = pytest.mark.integration
CRIAR = '/api/payments/create-charge'
OPCOES = '/api/payments/options'
STATUS = '/api/payments/status/'


@pytest.fixture
def pedido(config_file, data_manager, request, client, monkeypatch):
    indice = request.session.items.index(request.node)
    monkeypatch.setitem(client.environ_base, 'REMOTE_ADDR', f'198.18.{indice // 256}.{indice % 256}')
    config_file(IS_CONFIGURED=True, EFI_ENABLED=True, MERCADOPAGO_ENABLED=True, GATES2B_ENABLED=True,
                SCREEN_PRICES={'2': '40.00'}, REFERRAL_ENABLED=True)
    perfil = data_manager.set_user_profile('77', dict(username='Ana', email='ana@test', screen_limit=2, referral_credit=5))
    return dict(screens='2', provider='EFI', token=perfil['payment_token'], expected_cents=3500)


def test_timeout_recarregar_e_retomar_sem_emitir_novamente(app, client, pedido, monkeypatch, data_manager):
    efi = Mock()
    monkeypatch.setattr(extensions.efi_manager, 'efi', efi)
    efi.pix_create_charge.side_effect = TimeoutError()
    chave = {'Idempotency-Key': 'pedido-unico'}
    resposta = client.post(CRIAR, json=pedido, headers=chave).get_json()
    assert resposta['uncertain']
    txid = resposta['txid']
    assert client.post(CRIAR, json=pedido, headers=chave).get_json()['txid'] == txid
    diferente = client.post(CRIAR, json=dict(pedido, provider='MERCADOPAGO'))
    assert diferente.status_code == 409 and 'pix_copy_paste' not in diferente.get_json()
    assert data_manager.get_available_referral_credit('77') == 0
    efi.pix_create_charge.assert_called_once()
    outro = app.test_client()
    assert outro.get(STATUS + txid).status_code == 404
    com_link = outro.get(OPCOES, query_string={'token': pedido['token']}).get_json()
    assert com_link['pending']['value'] == 35
    efi.pix_detail_charge.return_value = dict(status='ATIVA', txid=txid, pixCopiaECola='copia',
        calendario=dict(criacao='2099-01-01T00:00:00-03:00', expiracao=300))
    pix = outro.get(STATUS + txid, headers={'X-Resume-Pix': '1'}).get_json()
    assert pix['expires_at'] == '2099-01-01T03:05:00+00:00'
    assert pix['pix_copy_paste'] == 'copia' and pix['qr_code_image'].startswith('data:image/png')
    assert not pix['financial_confirmed'] and not pix['applied']
    assert 'pix_code' not in data_manager.get_pix_payment(txid)


@pytest.mark.parametrize('estado,local', [('cancelled', 'CANCELADA'), ('expired', 'EXPIRADA'), ('rejected', 'FALHOU')])
def test_terminal_liberado_apenas_pelo_banco(client, pedido, monkeypatch, data_manager, estado, local):
    sdk = Mock()
    monkeypatch.setattr(extensions.mercado_pago_manager, 'sdk', sdk)
    pedido['provider'] = 'MERCADOPAGO'
    sdk.payment.return_value.create.side_effect = TimeoutError()
    txid = client.post(CRIAR, json=pedido).get_json()['txid']
    sdk.payment.return_value.search.return_value = dict(status=200, response=dict(results=[dict(id=123, external_reference=txid)]))
    sdk.payment.return_value.get.return_value = dict(status=200, response=dict(id=123, external_reference=txid,
        payment_method_id='pix', transaction_amount=35, currency_id='BRL', status=estado))
    retorno = client.get(STATUS + txid).get_json()
    assert retorno['status'] == local and retorno['can_retry']
    assert data_manager.get_available_referral_credit('77') == 5
    assert PixPayment.query.one().txid == '123'
    assert 'pending' not in client.get(OPCOES, query_string={'token': pedido['token']}).get_json()


def test_token_vazio_expirado_ou_plano_removido(client, pedido, data_manager):
    _autenticar(client, '77', 'user')
    assert client.get(OPCOES + '?token=').status_code == 400
    assert client.post(CRIAR, json=dict(pedido, token='')).status_code == 400
    data_manager.set_user_profile('77', dict(screen_limit=4))
    assert client.post(CRIAR, json=pedido).status_code == 400
    data_manager.set_user_profile('77', dict(payment_token_expires_at=datetime.now(timezone.utc)-timedelta(days=1)))
    resposta = client.get(OPCOES, query_string={'token': pedido['token']})
    assert resposta.status_code == 410 and 'Ana' not in resposta.text
    assert PixPayment.query.count() == 0


def test_essencial_independente_de_servicos(client, pedido, monkeypatch):
    _autenticar(client, '77', 'user')
    indisponivel = Mock(side_effect=ConnectionError())
    monkeypatch.setattr(extensions.media_server, 'get_user_by_id', indisponivel)
    monkeypatch.setattr(extensions.media_server, 'get_user_libraries', indisponivel)
    monkeypatch.setattr(extensions.stats_manager, 'get_user_watch_details', indisponivel)
    conta = '/api/users/account/details?part='
    assert client.get(conta + 'essential').get_json()['screens'] == 2
    perfil = '/api/users/public-profile-by-token/' + pedido['token']
    assert client.get(perfil + '?part=essential').get_json()['profile']['screens'] == 2
    indisponivel.assert_not_called()
    for parte in ('libraries', 'avatar', 'stats'):
        assert client.get(conta + parte).status_code == 503
    assert client.get(OPCOES).get_json()['prices']['2']


def test_historico_paginado_ordenacao_e_erro(client, pedido, data_manager, monkeypatch):
    _autenticar(client, '77', 'user')
    for chave in ('b', 'a', 'c'):
        data_manager.add_manual_payment('77', 'Ana', 20, 'Plano', '2026-01-01', txid=chave)
    data_manager.delete_pix_payment('b')
    url = '/api/users/payments/77?limit=1&page='
    for page, chave in enumerate(('c', 'a'), 1):
        body = client.get(url + str(page)).get_json()
        item, = body['payments']
        assert item['txid'] == chave and 'external_reference' not in item
        assert body['pagination']['has_more'] == (page == 1)
    monkeypatch.setattr(extensions.data_manager, 'get_payments_by_user', Mock(side_effect=RuntimeError()))
    assert client.get(url + '1').status_code == 503


def test_aba_anterior_a_renovacao_exige_nova_confirmacao(pedido, data_manager, client, monkeypatch):
    _autenticar(client, '77', 'user')
    gerar = Mock(return_value={'success': False})
    monkeypatch.setattr(extensions.efi_manager, 'create_pix_charge', gerar)
    pedido.pop('token')
    pedido['quote_revision'] = client.get(OPCOES).get_json()['quote_revision']
    data_manager.add_manual_payment('77', 'Ana', 40, 'Renovação', '2026-04-20', txid='renovou')
    tentativa = client.post(CRIAR, json=pedido)
    assert tentativa.status_code == 409 and tentativa.get_json()['code'] == 'subscription_changed'
    gerar.assert_not_called()
    pedido['quote_revision'] = client.get(OPCOES).get_json()['quote_revision']
    assert client.post(CRIAR, json=pedido).get_json()['uncertain']
    gerar.assert_called_once()


def test_divergencia_nao_oferece_segundo_pix(pedido, client, monkeypatch):
    efi = Mock()
    monkeypatch.setattr(extensions.efi_manager, 'efi', efi)
    efi.pix_create_charge.side_effect = lambda params, body: dict(**params, pixCopiaECola='copia')
    txid = client.post(CRIAR, json=pedido).get_json()['txid']
    efi.pix_detail_charge.return_value = dict(status='CONCLUIDA', txid=txid, pix=[{'valor': '34.99'}])
    resposta = client.get(STATUS + txid, headers={'X-Resume-Pix': '1'}).get_json()
    assert resposta['requires_review'] and not resposta['financial_confirmed']
    assert not resposta['can_retry'] and 'pix_copy_paste' not in resposta
    efi.pix_detail_charge.return_value = dict(status='REMOVIDA_PELO_PSP')
    assert client.get(STATUS + txid).get_json()['requires_review']
    assert PixPayment.query.one().status == 'ATIVA'
    assert extensions.data_manager.get_available_referral_credit('77') == 0
    assert client.post(CRIAR, json=pedido).status_code == 409
    efi.pix_create_charge.assert_called_once()


def test_concorrencia_entre_sessoes_reserva_somente_um_pix(app, pedido, data_manager):
    from tests.test_recuperacao import disputar

    def emitir(i):
        chave = 'operacao' + str(i)
        try:
            data_manager.create_pix_payment(chave, '77', 'Ana', 40, 'EFI', 2, chave, operation_id=chave)
            return True
        except ValueError:
            return False

    assert sum(disputar(app, emitir)) == 1
    assert PixPayment.query.count() == 1


def test_ultima_vaga_do_cupom_entre_contas(app, pedido, data_manager):
    from tests.test_recuperacao import disputar
    data_manager.set_user_profile('78', dict(username='Bia', screen_limit=2))
    data_manager.create_coupon(dict(code='UNICO', discount_type='fixed', value=5, max_uses=1))

    def emitir(i):
        chave = 'operacao' + str(i)
        try:
            data_manager.create_pix_payment(chave, str(77 + i), 'Assinante', 35, 'EFI', 2, chave,
                                            coupon_code='UNICO', operation_id=chave)
            return True
        except ValueError:
            return False

    assert sum(disputar(app, emitir)) == 1
    assert data_manager.get_reserved_coupon_uses('UNICO') == 1


def test_gates_timeout_webhook_duplicado(pedido, client, monkeypatch):
    from app.blueprints.api import payments
    from app.services.gates2b_manager import assinatura_retorno
    from app.services import pendencias

    emitir = Mock(side_effect=TimeoutError())
    monkeypatch.setattr(extensions.gates2b_manager, 'create_pix_charge', emitir)
    monkeypatch.setattr(payments, 'threading', Mock())
    pedido['provider'] = 'GATES2B'
    ref = client.post(CRIAR, json=pedido).get_json()['txid']
    assert client.post(CRIAR, json=pedido).status_code == 409
    url = '/api/payments/webhook/gates2b?assinatura=' + assinatura_retorno(ref)
    for _ in range(2):
        assert client.post(url, json=dict(chargeId='remoto', externalReference=ref,
                           status='PAID', grossAmount='35.00', currency='BRL')).status_code == 200
    dados = client.get(STATUS + ref).get_json()
    assert dados['financial_confirmed'] and not dados['applied'] and not dados['requires_review']
    assert pendencias.pendentes('pix') == ['remoto']
    payments.threading.Thread.assert_called_once()
    emitir.assert_called_once()


@pytest.mark.parametrize('servidor', ['plex', 'jellyfin'])
def test_aviso_e_dia_da_conta_no_fuso_do_painel(monkeypatch, servidor, config_file):
    from app.services.media_server.plex.backend import PlexManager
    from app.services.media_server.jellyfin.backend import JellyfinManager
    from app.services import resumo_da_conta

    monkeypatch.setenv('TZ', 'America/Manaus')
    config_file(DAYS_TO_NOTIFY_EXPIRATION=1)
    agora = datetime(2030, 8, 2, 3, 58, tzinfo=timezone.utc)
    relogio = Mock(wraps=datetime)
    relogio.now.return_value = agora
    monkeypatch.setattr(resumo_da_conta, 'datetime', relogio)
    gestor = PlexManager if servidor == 'plex' else JellyfinManager
    teste = Mock()
    perfis = {'77': dict(expiration_date='2030-08-02T04:03:00'),
              '78': dict(expiration_date='2030-08-02T03:50:00Z'),
              '79': dict(expiration_date='2030-08-03T04:01:00Z')}
    teste.data_manager.get_all_user_expirations.return_value = perfis
    teste.data_manager.get_user_profile.return_value = perfis['77']
    assert gestor.get_users_within_notification_window(teste) == ['77']
    gestor.send_expiration_notification_if_needed(teste, {'id': '77'})
    teste.notifier_manager.send_expiration_notification.assert_called_once_with({'id': '77'}, 1, perfis['77'])


def test_efi_recusa_autenticacao_antes_de_emitir(pedido, client, data_manager, monkeypatch):
    from efipay.exceptions import UnauthorizedError

    sdk = Mock()
    sdk.pix_create_charge.return_value = UnauthorizedError(401)
    monkeypatch.setattr(extensions.efi_manager, 'efi', sdk)
    retorno = client.post(CRIAR, json=pedido).get_json()
    assert not retorno['success'] and 'txid' not in retorno
    assert PixPayment.query.one().status == 'FALHOU'
    assert data_manager.get_available_referral_credit('77') == 5


def test_renovacao_gratuita_com_cupom_chave_duplicada(client, pedido, data_manager, monkeypatch):
    from app.services.media_server.plex.subscription_manager import PlexSubscriptionManager

    _autenticar(client, '77', 'user')
    data_manager.create_coupon(dict(code='GRATIS', discount_type='percentage', value=100, max_uses=1))
    renovar = Mock(wraps=PlexSubscriptionManager(data_manager).renew_subscription)
    monkeypatch.setattr(extensions.media_server, 'renew_subscription', renovar)
    monkeypatch.setattr(extensions.media_server.notifier_manager, 'send_renewal_notification', Mock())
    gerar = Mock()
    monkeypatch.setattr(extensions.efi_manager, 'create_pix_charge', gerar)
    campos = dict(screens='2', coupon_code='GRATIS', expected_cents=0)
    for _ in range(2):
        resp = client.post(CRIAR, json=campos, headers={'Idempotency-Key': 'gratuito'})
        assert resp.get_json()['free_renewal']
    renovar.assert_called_once()
    gerar.assert_not_called()
    assert data_manager.get_coupon_by_code('GRATIS')['use_count'] == 1
    assert data_manager.get_available_referral_credit('77') == 5
    assert PixPayment.query.count() == 1


def test_migracao_de_pagamentos_em_instalacao_existente(tmp_path):
    import sqlite3
    from tests.test_arranque_migracoes import executar

    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'c50ae81f94d2')
    caminho = tmp_path / 'app_data.db'
    with sqlite3.connect(caminho) as conn:
        conn.executemany("""INSERT INTO pix_payments
          (txid, media_user_id, username, value, provider, created_at, screens, external_reference,
           status, coupon_code, referral_credit_used, is_proration, deleted_at)
           VALUES (?, '77', 'Assinante', 25.5, 'EFI', '2025-09-30', 2, ?, ?, 'TESTE', 2, 0, ?)""",
           [('a', 'antiga1', 'ATIVA', None), ('b', 'antiga2', 'CONCLUIDA', None),
            ('c', 'antiga3', 'FALHOU', '2025-10-02')])
        colunas = ','.join(c[1] for c in conn.execute('PRAGMA table_info(pix_payments)'))
        consulta = f'SELECT {colunas} FROM pix_payments ORDER BY txid'
        originais = conn.execute(consulta).fetchall()
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    with sqlite3.connect(caminho) as conn:
        assert conn.execute(consulta).fetchall() == originais
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
        assert conn.execute('SELECT count(operation_id), count(pix_code) FROM pix_payments').fetchone() == (0, 0)
    executar(tmp_path, '-m', 'flask', 'db', 'downgrade', 'c50ae81f94d2')
    with sqlite3.connect(caminho) as conn:
        assert conn.execute(consulta).fetchall() == originais


@pytest.mark.parametrize('provedor', ['MERCADOPAGO', 'GATES2B'])
def test_codigo_disponivel_apenas_na_consulta(pedido, client, monkeypatch, provedor):
    from app.services import pix

    pedido['provider'] = provedor
    emitir = Mock(return_value=dict(success=True, txid='1234'))
    detalhes = Mock()
    if provedor == 'MERCADOPAGO':
        monkeypatch.setattr(extensions.mercado_pago_manager, 'create_pix_payment', emitir)
        monkeypatch.setattr(extensions.mercado_pago_manager, 'get_payment_details', detalhes)
    else:
        monkeypatch.setattr(extensions.gates2b_manager, 'create_pix_charge', emitir)
        monkeypatch.setattr(extensions.gates2b_manager, 'detail_pix_charge', detalhes)
    assert client.post(CRIAR, json=pedido).get_json()['uncertain']
    ref = PixPayment.query.one().operation_id
    if provedor == 'MERCADOPAGO':
        dados = dict(id=1234, status='pending', external_reference=ref, payment_method_id='pix',
                     transaction_amount=35, currency_id='BRL',
                     point_of_interaction={'transaction_data': {'qr_code': 'copia'}})
    else:
        dados = dict(id='1234', status='PENDING', externalReference=ref, currency='BRL',
                     grossAmount='35.00', checkoutMeta={'qr_text': 'copia'})
    detalhes.return_value = dict(success=True, data=dados)
    resposta = client.get(STATUS + '1234', headers={'X-Resume-Pix': '1'}).get_json()
    assert resposta['pix_copy_paste'] == 'copia' and resposta['expires_at'] is None
    assert 'pix_copy_paste' not in client.get(STATUS + '1234').get_json()
    emitir.assert_called_once()
    assert extensions.data_manager.confirmar_recebimento_pix('1234')
    pix.vincular(ref, '1234', 'resposta atrasada')
    assert PixPayment.query.one().pix_code is None


def test_cancelamento_repetido_nao_vira_estorno(client, pedido, monkeypatch):
    sdk = Mock()
    monkeypatch.setattr(extensions.mercado_pago_manager, 'sdk', sdk)
    monkeypatch.setattr(extensions.mercado_pago_manager, 'validate_webhook_signature', Mock(return_value=(True, None)))
    sdk.payment.return_value.create.return_value = dict(status=201, response=dict(id=123,
        point_of_interaction={'transaction_data': {'qr_code': 'copia'}}))
    pedido['provider'] = 'MERCADOPAGO'
    assert client.post(CRIAR, json=pedido).get_json()['txid'] == '123'
    sdk.payment.return_value.get.return_value = dict(status=200, response=dict(status='cancelled', id=123))
    for _ in range(2):
        resposta = client.post('/api/payments/webhook/mercadopago', json={'type': 'payment', 'data': {'id': 123}})
        assert resposta.status_code == 200
    assert PixPayment.query.one().status == 'CANCELADA'
    assert client.get(STATUS + '123').get_json()['can_retry']


def test_consultas_concorrentes_apos_pagamento(app, client, pedido, monkeypatch, data_manager):
    from app.blueprints.api import payments
    from app.services import pendencias
    from tests.test_recuperacao import disputar

    sdk = Mock()
    monkeypatch.setattr(extensions.efi_manager, 'efi', sdk)
    monkeypatch.setattr(payments, 'threading', Mock())
    sdk.pix_create_charge.side_effect = lambda params, body: dict(**params, pixCopiaECola='copia')
    txid = client.post(CRIAR, json=pedido).get_json()['txid']
    sdk.pix_detail_charge.return_value = dict(txid=txid, status='CONCLUIDA', pix=[{'valor': '35.00'}])
    def consulta(i):
        navegador = app.test_client()
        _autenticar(navegador, '77', 'user')
        return navegador.get(STATUS + txid, environ_base={'REMOTE_ADDR': f'192.0.2.{150 + i}'}).get_json()

    for retorno in disputar(app, consulta):
        assert retorno['financial_confirmed'] and not retorno['applied'] and not retorno['can_retry']
    assert pendencias.pendentes('pix') == [txid]
    payments.threading.Thread.assert_called_once()
    assert data_manager.concluir_pagamento_pix(txid)
    assert not data_manager.concluir_pagamento_pix(txid)
    assert data_manager.get_user_profile('77')['referral_credit'] == 0


def test_conta_plex_incorreta_nao_aceita_convite(pedido, client, data_manager, monkeypatch):
    from app.services.media_server.plex import invite_manager
    data_manager.set_user_profile('77', dict(status='inactive', pending_invite_link='https://plex.tv/convite'))
    aceitar = Mock()
    gestor = Mock()
    gestor.accept_invite_via_token = invite_manager.PlexInviteManager.accept_invite_via_token.__get__(gestor)
    gestor._accept_invite_v2 = aceitar
    monkeypatch.setattr(extensions.media_server, 'invites', gestor)
    monkeypatch.setattr(invite_manager, 'MyPlexAccount', Mock(return_value=Mock(id=99)))
    resposta = client.post('/api/users/public/finalize-reactivation',
        json=dict(payment_token=pedido['token'], plex_token='simulado'))
    assert resposta.status_code == 400
    aceitar.assert_not_called()
    assert data_manager.get_user_profile('77')['status'] == 'inactive'


def test_resumo_administrativo_separa_divergencia_de_expiracao(pedido, data_manager, client, config_file):
    config_file(IS_CONFIGURED=True, ADMIN_USER='dono', ADMIN_USER_ID='1')
    _autenticar(client, '1', 'admin')
    for txid in ('velha', 'nova'):
        data_manager.create_pix_payment(txid, '77', 'Ana', 35, 'EFI', 2, txid, operation_id=txid)
        if txid == 'velha':
            data_manager.update_pix_payment_status(txid, 'EXPIRADA')
        else:
            data_manager.registrar_divergencia_pix(txid)
    item, = client.get('/api/payments/financial/summary').get_json()['pending_review']
    assert item['txid'] == 'nova' and item['amount_mismatch'] and not item['confirmed_for_review']


def test_lote_prioriza_ativas_e_continua_revisando_as_antigas(pedido, data_manager, monkeypatch):
    from app.blueprints.api import payments

    monkeypatch.setattr(payments, '_cursor_conciliacao', '')
    monkeypatch.setattr(payments, '_cursor_legados', '')
    for i in range(10):
        for prefixo in ('antiga', 'nova'):
            chave = prefixo + str(i)
            data_manager.create_pix_payment(chave, '77', 'Ana', 25, 'EFI', 2, chave)
            if prefixo == 'antiga':
                data_manager.update_pix_payment_status(chave, 'EXPIRADA')
    consultas = []
    monkeypatch.setattr(payments, '_consultar_gateway', lambda item: consultas.append(item['txid']))
    payments.conciliar_cobrancas()
    assert consultas == [f'nova{i}' for i in range(6)] + ['antiga0', 'antiga1']
    payments.conciliar_cobrancas()
    assert consultas[8:] == [f'nova{i}' for i in range(6, 10)] + [f'antiga{i}' for i in range(2, 6)]
