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
