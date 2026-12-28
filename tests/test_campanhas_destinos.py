"""Encaminhamento, assinaturas e relógio durante uma espera real no diário SQLite."""
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
import requests

from app.models import UserProfile, BulkTarget, PixPayment
from app.services.campanhas import plano, execucao as fila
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
    transporte.enviar('2', canal, transporte.montar('2', canal, dados.valores('2')))
    payload = post.call_args.kwargs['json']
    if canal == 'webhook':
        assert payload['envelope']['conta'] == '222'
        monkeypatch.setattr(dados, 'render', lambda *a: {'envelope': {'conta':'333'}})
    else:
        assert payload['dest']['tel'] == '5511999999999@c.us'
        monkeypatch.setattr(transporte.gestor, '_build_whatsapp_request',
                            lambda *a: ('https://wa.test', {}, {'dest': {'tel': 'outro'}}))
    with pytest.raises(plano.Alterada):
        transporte.montar('2', canal, dados.valores('2'))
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


@pytest.mark.parametrize('mudanca', ['relogio', 'pagamento', 'renovacao', 'preco'])
def test_virada_da_meia_noite(lote, monkeypatch, mudanca):
    agora = datetime(2026, 6, 8, 2, 59, tzinfo=timezone.utc)
    class Relogio(datetime):
        @classmethod
        def now(cls, tz=None):
            return agora.astimezone(tz)
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    monkeypatch.setattr(plano, 'datetime', Relogio)
    monkeypatch.setattr(fila, 'agora_utc', lambda: agora.replace(tzinfo=None))
    gateway(lote, SCREEN_PRICES={'2':'19.90'})
    UserProfile.query.update(dict(expiration_date='2026-06-10T10:00:00+00:00'))
    lote.db.commit()
    post = Mock(side_effect=[Mock(status_code=429, headers={'Retry-After':'240'}),
                             Mock(status_code=204, json=lambda: {})])
    monkeypatch.setattr(requests.Session, 'post', post)
    pai = enviar(lote, dict(WEB, message='{days_left} dias • {greeting} • {date_time}'))
    assert pai['status'] == 'pending'
    assert post.call_args.kwargs['json']['text'].startswith('3 dias')
    if mudanca == 'pagamento':
        lote.db.add(PixPayment(txid='pix', media_user_id='2', username='Ana', value=20,
                               status='CONCLUIDA', created_at=agora.isoformat()))
    if mudanca == 'renovacao':
        UserProfile.query.update(dict(expiration_date='2026-07-10T10:00:00+00:00'))
    if mudanca == 'preco':
        lote.config(SCREEN_PRICES={'2':'35'})
    lote.db.commit()
    agora += timedelta(minutes=4)
    fila.processar_fila()
    if mudanca == 'relogio':
        assert fila.buscar(pai['task_id'])[1].status == 'completed'
        assert post.call_args.kwargs['json']['text'] == '2 dias • Boa noite • 08/06/2026 00:03'
    else:
        assert fila.buscar(pai['task_id'])[1].status == 'interrupted'
        post.assert_called_once()


def test_saudacao_acompanha_o_fuso_sem_invalidar_a_assinatura(lote, monkeypatch):
    class Relogio(datetime):
        hora = 14
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 6, 8, cls.hora, tzinfo=timezone.utc).astimezone(tz)
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    monkeypatch.setattr(plano, 'datetime', Relogio)
    pedido = confirmar(lote, dict(DADOS, message='{greeting} {date_time}'))
    Relogio.hora = 15
    assert lote.client.post(API, json=pedido).status_code == 202
    assert 'Boa tarde 08/06/2026 12:00' in lote.bot.send_message.call_args.kwargs['text']


@pytest.mark.parametrize('modelo,caminho', [
    ('{"phone":"{telegram_id}","text":"{message}"}', ''),
    ('{"to":"{telegram_id}","groupId":"fixo","body":"{message}"}', ''),
    ('{"metadata":{"id":"{media_user_id}"},"text":"{message}"}', 'metadata.id'),
    ('{"recipient":{"to":"{telegram_id}","id":"fixo"},"msg":"{message}"}', 'recipient.to'),
    ('{"recipients":"{telegram_id}","text":"{message}"}', 'recipients'),
])
def test_configuracao_recusa_rotas_ambiguas(lote, modelo, caminho):
    resposta = lote.client.post('/api/system/settings', json=dict(
        WEBHOOK_URL='https://teste.invalid', BULK_WEBHOOK_INDIVIDUAL=True,
        WEBHOOK_BULK_MESSAGE_TEMPLATE=modelo, BULK_WEBHOOK_DESTINATION_PATH=caminho))
    assert resposta.status_code == 400 and 'encaminhamento' in resposta.json['message']


def test_pagamento_entre_duas_reservas(lote):
    lote.config(SCREEN_PRICES={'2':'19.90'})
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', telegram_user='123', screen_limit=2))
    lote.db.commit()
    def pagar(**kwargs):
        lote.db.add(PixPayment(txid='pix', media_user_id=GUID, username='Bia', value=20,
                               status='CONCLUIDA', created_at='2026-06-08'))
        lote.db.commit()
    lote.bot.send_message.side_effect = pagar
    resumo = enviar(lote, dict(DADOS, message='{price}'))
    assert resumo['status'] == 'interrupted' and resumo['totals']['review_required']
    assert resumo['totals']['accepted'] == 1
    lote.bot.send_message.assert_called_once()


def test_usuario_removido_durante_espera(lote, monkeypatch):
    gateway(lote)
    agora = datetime(2026, 6, 8)
    monkeypatch.setattr(fila, 'agora_utc', lambda: agora)
    post = Mock(return_value=Mock(status_code=429, headers={'Retry-After': '60'}))
    monkeypatch.setattr(requests.Session, 'post', post)
    tid = enviar(lote, WEB)['task_id']
    lote.usuarios.pop(0)
    agora += timedelta(seconds=61)
    fila.processar_fila()
    status = lote.client.get(API+'/'+tid).json
    assert status['status'] == 'interrupted' and status['totals']['review_required']
    post.assert_called_once()


def test_continuacao_confere_o_chat_privado(lote, monkeypatch):
    monkeypatch.setattr(fila, 'disparar', Mock())
    tid = enviar(lote)['task_id']
    fila.cancelar(tid)
    UserProfile.query.update(dict(telegram_user='777'))
    lote.db.commit()
    assert lote.client.post(API+'/preview', json=dict(parent_id=tid, resume=True)).status_code == 409
    lote.bot.send_message.assert_not_called()


def test_push_troca_de_titular_antes_da_reserva(lote, monkeypatch):
    from app import extensions as ext
    from app.models import PushSubscription
    from app.services import web_push
    lote.config(PUSH_ENABLED=True)
    push = Mock(disponivel=True)
    monkeypatch.setattr(ext, 'push_manager', push)
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia'))
    lote.db.flush()
    lote.db.add(PushSubscription(media_user_id='2', endpoint='https://fcm.googleapis.com/wp/ficticio',
                                 auth=web_push.b64url(b'a'*16), p256dh=web_push.gerar_par_de_chaves()['publica']))
    lote.db.commit()
    def transferir(**kwargs):
        PushSubscription.query.update(dict(media_user_id=GUID))
        lote.db.commit()
    lote.bot.send_message.side_effect = transferir
    status = enviar(lote, dict(DADOS, message='Aviso', channels=['telegram','push']))
    assert status['status'] == 'interrupted' and status['totals']['review_required']
    push.entregar_campanha.assert_not_called()


def test_json_divergente_nao_conta_como_tentativa(lote, monkeypatch):
    from app.models import BulkDelivery
    gateway(lote)
    original = plano.Plano.render
    def adulterar(self, canal, valores, limites=None):
        corpo = original(self, canal, valores, limites)
        if valores.get('telegram_id') == '222':
            corpo['recipient']['id'] = '333'
        return corpo
    monkeypatch.setattr(plano.Plano, 'render', adulterar)
    status = enviar(lote, WEB)
    requests.Session.post.assert_not_called()
    assert not BulkDelivery.query.count()
    assert status['status'] == 'failed' and status['totals']['review_required']


def test_apenas_aparelho_administrativo_confirmado(lote, monkeypatch):
    from app import extensions as ext
    from app.models import PushSubscription
    from app.services import web_push

    lote.config(PUSH_ENABLED=True, TELEGRAM_ENABLED=False, TELEGRAM_CHAT_ID='')
    push = Mock(disponivel=True)
    monkeypatch.setattr(ext, 'push_manager', push)
    monkeypatch.setattr(ext.media_server, 'get_all_users', Mock(side_effect=AssertionError()))
    teste = dict(message='Aviso {price}', test=True, channels=['push'])
    assert lote.client.get(API+'/test/channels').json['channels']['push']
    for i, dono in enumerate([None, None, '2'], 1):
        lote.db.add(PushSubscription(id=i, media_user_id=dono, endpoint=f'https://fcm.googleapis.com/wp/{i}',
                    auth=web_push.b64url(b'a'*16), p256dh=web_push.gerar_par_de_chaves()['publica']))
    lote.db.commit()
    opcoes = lote.client.get(API+'/test/channels').json
    assert [d['id'] for d in opcoes['devices']] == [1, 2] and 'googleapis' not in str(opcoes)
    for id_invalido in [None, 3, True]:
        assert lote.client.post(API+'/preview', json=dict(teste, device_id=id_invalido)).status_code == 400
    pedido = dict(confirmar(lote, dict(teste, device_id=2)), confirm=True)
    assert lote.client.post(API+'/test', json=dict(pedido, device_id=1)).status_code == 409
    assert lote.client.post(API+'/test', json=pedido).status_code == 202
    push.entregar_campanha.assert_called_once()
    aparelho, payload = push.entregar_campanha.call_args.args[:2]
    assert aparelho['id'] == 2 and 'Teste' in payload['title'] and '29,90' not in str(payload)
    lote.db.expire_all()
    assert lote.db.get(PushSubscription, 2).last_success_at
    push.entregar_campanha.side_effect = web_push.PushExpirado()
    expirado = dict(confirmar(lote, dict(teste, device_id=1), 'teste-expirado'), confirm=True)
    assert lote.client.post(API+'/test', json=expirado).status_code == 202
    lote.db.expire_all()
    assert lote.db.get(PushSubscription, 1) is None
    assert lote.db.get(PushSubscription, 3)
    ext.media_server.get_all_users.assert_not_called()


def test_teste_impede_mudanca_do_webhook_e_destino_individual(lote):
    gateway(lote)
    dados = dict(message='Aviso', test=True, channels=['webhook'])
    assert lote.client.post(API+'/preview', json=dados).status_code == 400
    lote.config(BULK_WEBHOOK_INDIVIDUAL=False, WEBHOOK_BULK_MESSAGE_TEMPLATE='{"action":"charge","text":"{message}"}')
    assert lote.client.post(API+'/preview', json=dados).status_code == 400
    lote.config(WEBHOOK_BULK_MESSAGE_TEMPLATE='{"text":"{message}"}')
    pedido = dict(confirmar(lote, dados), confirm=True, confirm_shared=True)
    lote.config(WEBHOOK_URL='https://outro.invalid')
    assert lote.client.post(API+'/test', json=pedido).status_code == 409
    requests.Session.post.assert_not_called()


def test_telefone_cifrado_e_revalidacao_antes_do_teste(lote, monkeypatch):
    from app import extensions as ext
    from app.models import Task

    lote.config(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='waha')
    monkeypatch.setattr(ext.socketio, 'start_background_task', lambda f: None)
    teste = dict(message='Aviso', channels=['whatsapp'], phone='5511999999999', test=True)
    pedido = dict(confirmar(lote, teste), confirm=True)
    assert lote.client.post(API+'/test', json=dict(pedido, phone='5511988888888')).status_code == 409
    resposta = lote.client.post(API+'/test', json=pedido)
    assert resposta.status_code == 202
    assert teste['phone'] not in Task.query.one().payload
    lote.config(WHATSAPP_API_URL='https://novo.test')
    fila.consumir(resposta.json['task_id'])
    lote.db.expire_all()
    assert 'sealed_phone' not in Task.query.one().payload
    assert lote.client.get(API+'/'+resposta.json['task_id']).json['status'] == 'failed'
    requests.Session.post.assert_not_called()
