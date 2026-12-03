import hmac
import json
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app import extensions
from app.models import UserProfile

ROTA = '/api/whatsapp/webhook'
SEGREDO = 'segredo-apenas-para-testes'
NUMERO = '5511988887777'
JID = NUMERO + '@s.whatsapp.net'
DISPOSITIVO = '5511988881111@s.whatsapp.net'


def evento(texto, **campos):
    return dict(event='message', device_id=DISPOSITIVO, session_id='painel', payload={
        'chat_id': JID, 'from': JID, 'is_from_me': False,
        'id': uuid4().hex, 'body': texto, **campos})


@pytest.fixture
def gowa(client, db_session, config_file, monkeypatch):
    config_file(IS_CONFIGURED=True, WHATSAPP_AUTO_ENABLED=True, WHATSAPP_PROVIDER='gowa',
                WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://gowa.example',
                WHATSAPP_WEBHOOK_SECRET=SEGREDO, WHATSAPP_REQUESTS_URL='https://pedidos.example',
                WHATSAPP_API_KEY='usuario:senha', OVERSEERR_ENABLED=True)
    saida = Mock()
    monkeypatch.setattr(extensions.notifier_manager._http, 'post', saida)

    def entregar(dados, segredo=SEGREDO):
        corpo = json.dumps(dados, ensure_ascii=False).encode()
        assinatura = 'sha256=' + hmac.digest(segredo.encode(), corpo, 'sha256').hex()
        return client.post(ROTA, data=corpo, content_type='application/json',
                           headers={'X-Hub-Signature-256': assinatura})
    return entregar, saida


def test_menu_link_e_reentrega(gowa):
    entregar, saida = gowa
    msg = evento('Olá')
    assert entregar(msg).status_code == 204
    assert entregar(msg).status_code == 204
    saida.assert_called_once()
    args, kwargs = saida.call_args
    assert args == ('https://gowa.example/send/message',)
    assert kwargs['json']['phone'] == JID
    assert '3 — Acompanhar meus pedidos' in kwargs['json']['message']
    assert kwargs['headers']['Authorization'] == 'Basic dXN1YXJpbzpzZW5oYQ=='
    assert kwargs['headers']['X-Device-Id'] == 'painel'
    assert entregar(evento('2')).status_code == 204
    assert 'https://pedidos.example' in saida.call_args.kwargs['json']['message']


def test_refaz_envio_apos_falha(gowa):
    from requests import ConnectionError
    entregar, saida = gowa
    msg = evento('menu')
    saida.side_effect = [ConnectionError(), Mock()]
    assert entregar(msg).status_code == 502
    assert entregar(msg).status_code == 204
    assert saida.call_count == 2


def test_entrega_simultanea_aguarda_primeiro_envio(gowa):
    entregar, saida = gowa
    msg = evento('menu')
    def reentregar(*args, **kwargs):
        assert entregar(msg).status_code == 503
        return Mock()
    saida.side_effect = reentregar
    assert entregar(msg).status_code == 204
    assert entregar(msg).status_code == 204
    saida.assert_called_once()


def test_ignora_eventos_fora_de_conversa_privada(gowa, client):
    entregar, saida = gowa
    assert client.post(ROTA, json=evento('menu')).status_code == 403
    assert entregar(evento('menu'), segredo='outro').status_code == 403
    for dados in [
        evento('menu', chat_id='123@g.us'), evento('menu', chat_id='status@broadcast'),
        evento('menu', is_from_me=True), evento('menu', **{'from': DISPOSITIVO}),
        evento('menu', **{'from': '12345@lid'}), evento(''), evento('menu', id=None),
        {**evento('menu'), 'event': 'message.ack'}, {'event': 'message', 'payload': []}, [],
    ]:
        assert entregar(dados).status_code == 204
    saida.assert_not_called()


def test_lid_resolvido_e_formato_anterior(gowa):
    entregar, saida = gowa
    assert entregar(evento('menu', chat_id='1234@lid', from_lid='1234@lid')).status_code == 204
    assert saida.call_args.kwargs['json']['phone'] == JID
    antigo = {'from': JID, 'sender_id': NUMERO, 'chat_id': NUMERO,
              'message': {'id': uuid4().hex, 'text': 'menu'}}
    assert entregar(antigo).status_code == 204
    assert saida.call_count == 2
    assert 'X-Device-Id' not in saida.call_args.kwargs['headers']
    assert entregar({**antigo, 'chat_id': '12345', 'from': JID + ' in 12345@g.us'}).status_code == 204
    assert saida.call_count == 2


def test_consultas_do_titular_e_numero_ambiguo(gowa, db_session, monkeypatch):
    entregar, saida = gowa
    perfil = UserProfile(media_user_id='23', username='assinante', phone_number='(11) 98888-7777',
                         expiration_date='2027-05-16', screen_limit=2)
    db_session.add(perfil)
    db_session.commit()
    pedidos = Mock(return_value={'success': True, 'requests': [{'title': 'Filme', 'status_text': 'Aprovado'}]})
    monkeypatch.setattr(extensions.overseerr_manager, 'get_user_requests', pedidos)
    assert entregar(evento('1')).status_code == 204
    texto = saida.call_args.kwargs['json']['message']
    assert 'Ativa' in texto and '16/05/2027' in texto and 'Telas simultâneas: 2' in texto
    assert entregar(evento('3')).status_code == 204
    pedidos.assert_called_once_with(None, username='assinante', limit=5, conta_de_midia=('plex', '23'))
    assert 'Filme — Aprovado' in saida.call_args.kwargs['json']['message']
    db_session.add(UserProfile(media_user_id='24', username='segundo', phone_number=NUMERO))
    db_session.commit()
    assert entregar(evento('3')).status_code == 204
    assert 'identificar sua conta' in saida.call_args.kwargs['json']['message']
    pedidos.assert_called_once()
    fora = '14155552671@s.whatsapp.net'
    assert entregar(evento('1', chat_id=fora, **{'from': fora})).status_code == 204
    assert 'identificar sua conta' in saida.call_args.kwargs['json']['message']
    assert saida.call_args.kwargs['json']['phone'] == fora


@pytest.mark.parametrize('alteracao', [
    {'WHATSAPP_AUTO_ENABLED': False}, {'WHATSAPP_ENABLED': False}, {'WHATSAPP_PROVIDER': 'waha'},
])
def test_ativacao_independente(gowa, config_file, alteracao):
    entregar, saida = gowa
    config_file(**alteracao)
    assert entregar(evento('menu')).status_code == 204
    saida.assert_not_called()


def test_configuracao_no_painel(client, gowa, config_file):
    from flask import g
    config_file(ADMIN_USER_ID='1', ADMIN_USER='dono', APP_BASE_URL='https://painel.example')
    g.pop('_login_user', None)
    with client.session_transaction() as sessao:
        sessao['user_details'] = dict(id='1', username='dono', role='admin', email='admin@example.test')
        sessao['_user_id'] = '1'
        sessao['_fresh'] = True
    pagina = client.get('/settings')
    assert b'WHATSAPP_AUTO_ENABLED' in pagina.data and ROTA.encode() in pagina.data
    settings = '/api/system/settings'
    assert client.get(settings).json['WHATSAPP_WEBHOOK_SECRET'] == {'is_set': True, 'length': len(SEGREDO)}
    for invalido in ({'WHATSAPP_WEBHOOK_SECRET': 'secret'}, {'WHATSAPP_AUTO_ENABLED': 'true'},
                     {'WHATSAPP_REQUESTS_URL': 'javascript:alert(1)'}):
        assert client.post(settings, json=invalido).status_code == 400
    assert client.post(settings, json={'WHATSAPP_REQUESTS_URL': 'https://site.example/pedidos'}).status_code == 200
    entregar, saida = gowa
    assert entregar(evento('site')).status_code == 204
    assert 'https://site.example/pedidos' in saida.call_args.kwargs['json']['message']


@pytest.mark.parametrize('conta,usuario,corresponde', [
    (('plex', '12'), {'id': 6, 'plexId': 12}, True),
    (('jellyfin', 'abc123'), {'id': 6, 'jellyfinUserId': 'ABC-123'}, True),
    (('plex', '12'), {'id': 6, 'plexId': 34}, False),
    (('plex', '12'), {'id': 6}, False),
    (('plex', '12'), {'plexId': 12}, False),
])
def test_pedidos_exigem_identidade_do_servidor(gowa, monkeypatch, conta, usuario, corresponde):
    seerr = extensions.overseerr_manager
    monkeypatch.setattr(seerr, '_get_config', lambda: True)
    monkeypatch.setattr(seerr, 'find_user', lambda **kw: usuario)
    consulta = Mock(return_value={'success': True, 'data': {'results': []}})
    monkeypatch.setattr(seerr, '_make_request', consulta)
    resultado = seerr.get_user_requests(None, username='assinante', conta_de_midia=conta)
    assert resultado['success'] is corresponde
    if corresponde:
        assert consulta.call_args.kwargs['params']['requestedBy'] == 6
    else:
        consulta.assert_not_called()
