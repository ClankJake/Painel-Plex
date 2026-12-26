"""Encaminhamento, assinaturas e relógio durante uma espera real no diário SQLite."""
from unittest.mock import Mock

import pytest
import requests

from app.models import UserProfile
from app.services.campanhas import plano
from tests.test_campanhas import API, DADOS, confirmar, enviar, lote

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
