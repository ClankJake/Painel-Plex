"""Encaminhamento, assinaturas e relógio durante uma espera real no diário SQLite."""
from unittest.mock import Mock

import pytest
import requests

from app.models import UserProfile, BulkTarget
from app.services.campanhas import plano
from tests.test_campanhas import API, DADOS, GUID, confirmar, enviar, lote

pytestmark = pytest.mark.integration
WEB = dict(DADOS, channels=['webhook'], target_audience='specific', user_ids=['2'])
ANINHADO = '{"recipient":{"id":"{telegram_id}"},"text":"{message}"}'


def gateway(lote, modelo=ANINHADO, **opcoes):
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://teste.invalid/api',
                BULK_WEBHOOK_INDIVIDUAL=True, WEBHOOK_BULK_MESSAGE_TEMPLATE=modelo, **opcoes)


@pytest.mark.parametrize('modelo', [
    '{"to":"fixo","metadata":"{media_user_id}","body":"{message}"}',
    '{"metadata":{"id":"{telegram_id}"},"body":"{message}"}',
    '{"to":["{telegram_id}","2"],"text":"{message}"}',
    '{"to":"{telegram_id}","cc":"outro","text":"{message}"}',
    '{"to":"fixo","to":"{telegram_id}","text":"{message}"}',
    '{"to":"{telegram_id}","recipients":["3"],"text":"{message}"}',
])
def test_destino_nao_comprovado(lote, modelo):
    gateway(lote, modelo)
    pedido = confirmar(lote, WEB)
    assert lote.client.post(API, json=dict(pedido, acknowledge=True)).status_code == 400
    requests.Session.post.assert_not_called()


def test_whatsapp_fixo_com_metadados(lote):
    lote.config(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='custom',
                WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE='{"to":"fixo","metadata":"{phone}","body":"{message}"}')
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    pedido = confirmar(lote, dict(DADOS, channels=['whatsapp']))
    assert lote.client.post(API, json=pedido).status_code == 400
    requests.Session.post.assert_not_called()


@pytest.mark.parametrize('canal', ['webhook', 'whatsapp'])
def test_caminho_declarado_e_conferencia_do_payload(lote, monkeypatch, canal):
    from app.services.campanhas.entrega import Transporte
    from app.services import settings_validation
    gateway(lote, '{"envelope":{"conta":"{telegram_id}"},"msg":"{message}"}',
            BULK_WEBHOOK_DESTINATION_PATH='envelope.conta',
            WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='custom',
            WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE='{"dest":{"tel":"{phone}@c.us"},"msg":"{message}"}',
            BULK_WHATSAPP_DESTINATION_PATH='dest.tel')
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    dados = plano.Plano(dict(WEB, channels=[canal]))
    assert settings_validation.validar_destinos(dados.config, {}) is None
    invalida = dict(dados.config, BULK_WEBHOOK_DESTINATION_PATH='outro')
    assert settings_validation.validar_destinos(invalida, dados.config)
    transporte = Transporte(dados, 'teste', lambda s: None)
    post = Mock(return_value=Mock(status_code=204, json=lambda: {}))
    monkeypatch.setattr(requests.Session, 'post', post)
    transporte.enviar('2', canal, dados.valores('2'))
    payload = post.call_args.kwargs['json']
    if canal == 'webhook':
        assert payload['envelope']['conta'] == '222'
        monkeypatch.setattr(dados, 'render', lambda *a: {'envelope': {'conta':'333'}})
    else:
        assert payload['dest']['tel'] == '5511999999999@c.us'
        monkeypatch.setattr(transporte.gestor, '_build_whatsapp_request',
                            lambda *a: ('https://wa.test', {}, {'dest': {'tel': 'outro'}}))
    with pytest.raises(plano.Alterada):
        transporte.enviar('2', canal, dados.valores('2'))
    post.assert_called_once()


def test_troca_de_chat_no_reenvio(lote, monkeypatch):
    gateway(lote)
    post = Mock(return_value=Mock(status_code=400))
    monkeypatch.setattr(requests.Session, 'post', post)
    pai = enviar(lote, WEB)
    assert post.call_args.kwargs['json']['recipient']['id'] == '222'
    UserProfile.query.update(dict(telegram_user='333'))
    lote.db.commit()
    r = lote.client.post(API+'/preview', json=dict(parent_id=pai['task_id']))
    assert r.json['totals']['changed'] == 1 and not r.json['totals']['eligible']
    post.assert_called_once()


@pytest.mark.parametrize('mudanca', ['instancia', 'telefone', 'endpoint', 'legada', 'removido'])
def test_destino_original_exigido(lote, monkeypatch, mudanca):
    lote.config(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='waha')
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    post = Mock(return_value=Mock(status_code=400))
    monkeypatch.setattr(requests.Session, 'post', post)
    pai = enviar(lote, dict(DADOS, channels=['whatsapp']))
    if mudanca == 'instancia':
        lote.config(WHATSAPP_INSTANCE='outra')
    elif mudanca == 'telefone':
        UserProfile.query.update(dict(phone_number='5511888888888'))
    elif mudanca == 'endpoint':
        lote.config(WHATSAPP_API_URL='https://outro.test')
    elif mudanca == 'legada':
        BulkTarget.query.update(dict(destination='a'*64))
    else:
        lote.usuarios.pop(0)
    lote.db.commit()
    pedido = dict(parent_id=pai['task_id'])
    previa = lote.client.post(API+'/preview', json=pedido).json
    assert previa['totals']['changed_channels'] == {'whatsapp': 1}
    assert lote.client.post(API, json=dict(pedido, confirmation=previa['confirmation'],
                                         acknowledge=True, idempotency_key='tentativa-02')).status_code == 400
    post.assert_called_once()


def test_reenvio_reduzido_exclui_contato_alterado(lote, monkeypatch):
    gateway(lote)
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', telegram_user='123'))
    lote.db.commit()
    post = Mock(return_value=Mock(status_code=400))
    monkeypatch.setattr(requests.Session, 'post', post)
    pai = enviar(lote, dict(DADOS, channels=['webhook']))
    UserProfile.query.filter_by(media_user_id='2').update(dict(telegram_user='333'))
    lote.db.commit()
    pedido = confirmar(lote, dict(parent_id=pai['task_id']), 'tentativa-02')
    assert lote.client.post(API, json=pedido).status_code == 400
    post.return_value = Mock(status_code=204, json=lambda: {})
    resposta = lote.client.post(API, json=dict(pedido, acknowledge=True))
    assert resposta.status_code == 202
    resumo = lote.client.get(API+'/'+resposta.json['task_id']).json
    assert resumo['totals']['changed'] == resumo['totals']['accepted'] == 1
    assert post.call_count == 3 and post.call_args.kwargs['json']['recipient']['id'] == '123'


def test_reserva_atomica_de_reenvio(app, lote, monkeypatch):
    from threading import Barrier
    from concurrent.futures import ThreadPoolExecutor
    from app.services.campanhas import execucao as fila
    gateway(lote)
    monkeypatch.setattr(requests.Session, 'post', Mock(return_value=Mock(status_code=400)))
    pai = enviar(lote, WEB)
    monkeypatch.setattr(fila, 'disparar', Mock())
    pedido = confirmar(lote, dict(parent_id=pai['task_id']))
    barreira = Barrier(2)
    def reenviar(i):
        with app.test_request_context('/'):
            barreira.wait()
            try:
                return fila.criar(pedido, '1', 'reenvio-' + str(i))[1]
            except plano.Invalida:
                return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(reenviar, range(2))) == 1


def test_mudanca_de_campo_ou_chat_antes_da_execucao(lote, monkeypatch):
    from app.services.campanhas import execucao as fila
    gateway(lote)
    pedido = confirmar(lote, WEB)
    gateway(lote, '{"to":"{telegram_id}","text":"{message}"}')
    assert lote.client.post(API, json=pedido).status_code == 409
    with monkeypatch.context() as contexto:
        contexto.setattr(fila, 'disparar', Mock())
        tid = enviar(lote, WEB)['task_id']
    UserProfile.query.update(dict(telegram_user='444'))
    lote.db.commit()
    fila.processar_fila()
    assert fila.buscar(tid)[1].status == 'failed'
    requests.Session.post.assert_not_called()


def test_mudanca_entre_dois_envios_preserva_o_primeiro(lote):
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', telegram_user='123'))
    lote.db.commit()
    def trocar(**kwargs):
        UserProfile.query.filter_by(media_user_id=GUID).update(dict(telegram_user='456'))
        lote.db.commit()
    lote.bot.send_message.side_effect = trocar
    resumo = enviar(lote)
    assert resumo['status'] == 'interrupted' and resumo['totals']['accepted'] == 1
    lote.bot.send_message.assert_called_once()
