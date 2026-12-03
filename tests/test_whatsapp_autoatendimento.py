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
                WHATSAPP_WEBHOOK_SECRET=SEGREDO, OVERSEERR_URL='https://pedidos.example',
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
    {'WHATSAPP_AUTO_ENABLED': False}, {'WHATSAPP_ENABLED': False}, {'WHATSAPP_PROVIDER': 'custom'},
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
                     {'WHATSAPP_AUTO_MESSAGES': {'conta': '{chave_invalida}'}}):
        assert client.post(settings, json=invalido).status_code == 400
    assert client.post(settings, json={'OVERSEERR_URL': 'https://site.example/pedidos',
                                       'WHATSAPP_AUTO_MESSAGES': {'site': 'Peça aqui {url}'}}).status_code == 200
    entregar, saida = gowa
    assert entregar(evento('site')).status_code == 204
    assert saida.call_args.kwargs['json']['message'] == 'Peça aqui https://site.example/pedidos'
    assert client.get(settings).json['WHATSAPP_AUTO_MESSAGES']['site'] == 'Peça aqui {url}'
    assert client.post(settings, json={'WHATSAPP_AUTO_MESSAGES': {}}).status_code == 200
    entregar(evento('site'))
    assert saida.call_args.kwargs['json']['message'].startswith('Faça seu pedido')
    assert b'WHATSAPP_REQUESTS_URL' not in pagina.data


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


def post_provedor(client, provedor, evento, segredo=SEGREDO):
    corpo = json.dumps(evento, ensure_ascii=False).encode()
    if provedor == 'evolution':
        headers = {'X-Webhook-Secret': segredo}
    else:
        headers = {'X-Webhook-Hmac': hmac.digest(segredo.encode(), corpo, 'sha512').hex(),
                   'X-Webhook-Hmac-Algorithm': 'sha512'}
    return client.post(ROTA, data=corpo, headers=headers, content_type='application/json')


@pytest.mark.parametrize('provedor', ['evolution', 'waha'])
def test_menu_dos_provedores(client, gowa, config_file, provedor):
    _, saida = gowa
    config_file(WHATSAPP_PROVIDER=provedor, WHATSAPP_INSTANCE='painel',
                WHATSAPP_API_URL='https://provedor.example', WHATSAPP_API_KEY='credencial-envio',
                WHATSAPP_AUTO_MESSAGES={'menu': 'Olá, escolha uma consulta!'})
    if provedor == 'evolution':
        entrada = {'event': 'messages.upsert', 'instance': 'painel', 'data': {
            'key': {'remoteJid': JID, 'fromMe': False, 'id': uuid4().hex},
            'message': {'extendedTextMessage': {'text': 'menu'}}}}
        identidade = entrada['data']['key']
        campo_chat, campo_sessao = 'remoteJid', 'instance'
        rota = '/message/sendText/painel'
        esperado = {'number': NUMERO, 'text': 'Olá, escolha uma consulta!'}
    else:
        entrada = {'event': 'message', 'session': 'painel', 'payload': {
            'id': uuid4().hex, 'from': NUMERO + '@c.us', 'fromMe': False, 'body': 'menu'}}
        identidade = entrada['payload']
        campo_chat, campo_sessao = 'from', 'session'
        rota = '/api/sendText'
        esperado = {'session': 'painel', 'chatId': NUMERO + '@c.us', 'text': 'Olá, escolha uma consulta!'}

    assert post_provedor(client, provedor, entrada, 'incorreto').status_code == 403
    assert client.post(ROTA, json=entrada).status_code == 403
    assert post_provedor(client, provedor, {**entrada, campo_sessao: 'outra'}).status_code == 204
    assert post_provedor(client, provedor, {**entrada, 'event': 'message.ack'}).status_code == 204
    identidade['fromMe'] = True
    assert post_provedor(client, provedor, entrada).status_code == 204
    identidade['fromMe'] = False
    original = identidade[campo_chat]
    for chat in ('123@g.us', 'status@broadcast', '123@newsletter'):
        identidade[campo_chat] = chat
        assert post_provedor(client, provedor, entrada).status_code == 204
    saida.assert_not_called()
    identidade[campo_chat] = original
    for _ in range(2):
        assert post_provedor(client, provedor, entrada).status_code == 204
    saida.assert_called_once()
    assert saida.call_args.args == ('https://provedor.example' + rota,)
    assert saida.call_args.kwargs['json'] == esperado
    assert 'X-Device-Id' not in saida.call_args.kwargs['headers']


def test_evolution_aceita_telefone_alternativo_apenas_em_conversa_lid(client, gowa, config_file):
    _, saida = gowa
    config_file(WHATSAPP_PROVIDER='evolution', WHATSAPP_INSTANCE='painel')
    chave = {'remoteJid': '111@lid', 'remoteJidAlt': JID, 'fromMe': False, 'id': uuid4().hex}
    entrada = {'event': 'messages.upsert', 'instance': 'painel', 'data': {
        'key': chave, 'message': {'conversation': '2'}}}
    post_provedor(client, 'evolution', entrada)
    assert saida.call_args.kwargs['json']['number'] == NUMERO
    chave.update(remoteJid='111@g.us', id=uuid4().hex)
    post_provedor(client, 'evolution', entrada)
    saida.assert_called_once()


def test_waha_consulta_conta_com_lid(client, gowa, db_session, config_file, monkeypatch):
    _, saida = gowa
    config_file(WHATSAPP_PROVIDER='waha', WHATSAPP_INSTANCE='', WHATSAPP_API_URL='https://waha.example',
                WHATSAPP_AUTO_MESSAGES={'conta': 'Olá {nome}, você tem {telas} telas.'})
    db_session.add(UserProfile(media_user_id='8', username='ana', phone_number=NUMERO, screen_limit=3))
    db_session.commit()
    lid = '123456789@lid'
    retorno = Mock(status_code=200)
    retorno.json.return_value = {'lid': lid, 'pn': NUMERO + '@c.us'}
    consulta = Mock(return_value=retorno)
    monkeypatch.setattr(extensions.notifier_manager._http, 'get', consulta)
    dados = {'id': uuid4().hex, 'fromMe': False, 'from': lid, 'body': '1'}
    entrada = {'event': 'message', 'session': 'default', 'payload': dados}
    post_provedor(client, 'waha', entrada)
    assert consulta.call_args.args == ('https://waha.example/api/default/lids/' + lid,)
    assert saida.call_args.kwargs['json'] == {'chatId': lid, 'session': 'default', 'text': 'Olá ana, você tem 3 telas.'}
    dados['id'] = uuid4().hex
    retorno.json.return_value = {'lid': lid, 'pn': None}
    post_provedor(client, 'waha', entrada)
    assert 'identificar sua conta' in saida.call_args.kwargs['json']['text']


def test_link_seerr_e_mensagens_de_pedidos(gowa, config_file, db_session, monkeypatch):
    entregar, saida = gowa
    config_file(OVERSEERR_URL='https://nome:senha@interna.example',
                WHATSAPP_AUTO_MESSAGES={'sem_site': 'Site indisponível', 'pedidos': 'Sua lista: {pedidos}',
                                        'item': '{situacao} · {titulo}', 'vazio': 'Lista vazia!'})
    entregar(evento('site'))
    assert saida.call_args.kwargs['json']['message'] == 'Site indisponível'
    db_session.add(UserProfile(media_user_id='21', username='ana', phone_number=NUMERO))
    db_session.commit()
    monkeypatch.setattr(extensions.overseerr_manager, 'get_user_requests', Mock(side_effect=[
        {'success': True, 'requests': []},
        {'success': True, 'requests': [{'title': 'Filme', 'status_text': 'Disponível'}]}]))
    entregar(evento('3'))
    assert saida.call_args.kwargs['json']['message'] == 'Lista vazia!'
    entregar(evento('pedidos'))
    assert saida.call_args.kwargs['json']['message'] == 'Sua lista: Disponível · Filme'


def test_aplicar_gowa_protege_webhook_existente_e_segredo(client, gowa, config_file, monkeypatch):
    from flask import g
    from app.services import gowa as provedor

    rota = '/api/whatsapp/gowa/aplicar'
    config_file(ADMIN_USER_ID='1', ADMIN_USER='dono', APP_BASE_URL='https://painel.example', WHATSAPP_INSTANCE='')
    get = Mock()
    patch = Mock()
    monkeypatch.setattr(provedor.requests, 'get', get)
    monkeypatch.setattr(provedor.requests, 'patch', patch)
    assert client.post(rota, json={}).status_code != 200
    get.assert_not_called()
    g.pop('_login_user', None)
    with client.session_transaction() as s:
        s['user_details'] = dict(id='1', username='dono', role='admin', email='admin@example.test')
        s['_user_id'] = '1'
        s['_fresh'] = True
    assert client.post(rota).status_code == 415
    def resposta(results):
        retorno = Mock(status_code=200)
        retorno.json.return_value = {'code': 'SUCCESS', 'results': results}
        return retorno
    webhook = 'https://painel.example' + ROTA
    lista = resposta([{'id': 'painel'}])
    get.side_effect = [resposta([{'id': 'um'}, {'id': 'dois'}]), lista,
                       resposta({'webhook_url': 'https://outro.example'}), lista,
                       resposta({'webhook_url': webhook, 'webhook_events': 'message.ack'})]
    assert client.post(rota, json={}).status_code == 400
    assert client.post(rota, json={}).status_code == 409
    patch.assert_not_called()
    patch.return_value = resposta({'webhook_secret': SEGREDO})
    result = client.post(rota, json={})
    assert result.status_code == 200 and SEGREDO.encode() not in result.data
    assert patch.call_args.args == ('https://gowa.example/devices/painel/webhook',)
    assert patch.call_args.kwargs['json'] == dict(webhook_url=webhook, webhook_secret=SEGREDO,
                                                  webhook_events='message.ack,message', webhook_insecure_skip_verify=False)
    assert patch.call_args.kwargs['headers']['Authorization'].startswith('Basic ')
    assert patch.call_args.kwargs['allow_redirects'] is False
