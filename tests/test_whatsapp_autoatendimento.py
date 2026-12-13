import hashlib
import hmac
import json
import re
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
    assert '5 — Receber link de pagamento' in kwargs['json']['message']
    assert kwargs['headers']['Authorization'] == 'Basic dXN1YXJpbzpzZW5oYQ=='
    assert kwargs['headers']['X-Device-Id'] == 'painel'
    assert entregar(evento('2')).status_code == 204
    assert saida.call_args.kwargs['json']['message'].splitlines()[-1] == 'https://pedidos.example'


def test_pagamento_somente_da_conta_identificada(client, gowa, config_file, db_session):
    from datetime import timedelta
    from app.models import PixPayment, agora_utc

    receber, saida = gowa
    config_file(APP_BASE_URL='https://painel.example',
                WHATSAPP_AUTO_MESSAGES={'pagamento': 'Renove sua assinatura aqui.'})
    perfil = UserProfile(media_user_id='77', username='ana', phone_number=NUMERO,
                         payment_token='antigo', payment_token_expires_at=agora_utc() - timedelta(days=1))
    db_session.add(perfil)
    db_session.commit()
    assert receber(evento('5', chat_id='123@g.us')).status_code == 204
    assert receber(evento('pagamento'), segredo='incorreto').status_code == 403
    saida.assert_not_called()
    receber(evento('menu'))
    assert perfil.payment_token == 'antigo'
    pedido = evento('pagamento')
    for comando in (pedido, pedido, evento('5')):
        assert receber(comando).status_code == 204
    assert saida.call_count == 3  # menu, primeiro pedido e novo pedido pelo número da opção
    resposta = saida.call_args.kwargs['json']['message']
    assert saida.call_args_list[-2].kwargs['json']['message'] == resposta
    assert perfil.payment_token != 'antigo'
    assert resposta == f'Renove sua assinatura aqui.\nhttps://painel.example/pay/{perfil.payment_token}'
    assert client.get('/pay/' + perfil.payment_token).status_code == 200
    assert extensions.data_manager.perfil_por_payment_token('antigo') is None
    assert PixPayment.query.count() == 0

    db_session.add(UserProfile(media_user_id='78', username='bia', phone_number=NUMERO))
    db_session.commit()
    for jid in (JID, '14155552671@s.whatsapp.net'):
        receber(evento('renovar', chat_id=jid, **{'from': jid}))
        texto = saida.call_args.kwargs['json']['message']
        assert 'identificar sua conta' in texto and '/pay/' not in texto


@pytest.mark.parametrize('base', ['', 'http://painel.example', 'https://nome:senha@painel.example'])
def test_pagamento_sem_url_publica(gowa, config_file, db_session, monkeypatch, base):
    receber, saida = gowa
    db_session.add(UserProfile(media_user_id='77', username='ana', phone_number=NUMERO))
    db_session.commit()
    config_file(APP_BASE_URL=base)
    emissao = Mock()
    monkeypatch.setattr(extensions.data_manager, 'garantir_payment_token', emissao)
    receber(evento('link de pagamento'))
    assert 'indisponível' in saida.call_args.kwargs['json']['message']
    emissao.assert_not_called()


def test_dois_pedidos_simultaneos_entregam_o_mesmo_link_valido(app, config_file, db_session, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services import data_manager
    from app.services.whatsapp_autoatendimento import responder

    cfg = config_file(APP_BASE_URL='https://painel.example')
    db_session.add(UserProfile(media_user_id='77', username='ana', phone_number=NUMERO))
    db_session.commit()
    barreira = Barrier(2)
    validade = data_manager._validade_do_payment_token

    def calcular_validade():
        barreira.wait(timeout=10)
        return validade()

    monkeypatch.setattr(data_manager, '_validade_do_payment_token', calcular_validade)
    def enviar(comando):
        with app.test_request_context():
            return responder(cfg, NUMERO, comando)

    with ThreadPoolExecutor(max_workers=2) as executor:
        respostas = list(executor.map(enviar, ('pagamento', '5')))
    perfil = db_session.get(UserProfile, '77')
    assert respostas[0] == respostas[1]
    assert perfil.payment_token and respostas[0].endswith('/pay/' + perfil.payment_token)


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
    assert b'WHATSAPP_GOWA_BUTTONS' in pagina.data
    # Mesmo se o PWA ainda servir handlers.js da versão anterior, o import
    # relativo de config.js deve carregar os campos da versão do formulário.
    mapa = re.search(r'<script type="importmap" nonce="[^"]+">(.*?)</script>', pagina.get_data(as_text=True), re.S)
    assert mapa is not None
    campos = '/static/js/settings_modules/config.js'
    url_campos = json.loads(mapa[1])['imports'][campos]
    modulo = client.get(url_campos)
    assert modulo.status_code == 200 and b'WHATSAPP_GOWA_BUTTONS' in modulo.data
    assert url_campos == campos + '?v=' + hashlib.sha256(modulo.data).hexdigest()[:16]
    settings = '/api/system/settings'
    assert client.get(settings).json['WHATSAPP_WEBHOOK_SECRET'] == {'is_set': True, 'length': len(SEGREDO)}
    for invalido in ({'WHATSAPP_WEBHOOK_SECRET': 'secret'}, {'WHATSAPP_AUTO_ENABLED': 'true'},
                     {'WHATSAPP_GOWA_BUTTONS': 'false'},
                     {'WHATSAPP_AUTO_MESSAGES': {'conta': '{chave_invalida}'}}):
        assert client.post(settings, json=invalido).status_code == 400
    assert client.post(settings, json={'OVERSEERR_URL': 'https://site.example/pedidos', 'WHATSAPP_GOWA_BUTTONS': True,
                                       'WHATSAPP_AUTO_MESSAGES': {'site': 'Peça aqui {url}'}}).status_code == 200
    entregar, saida = gowa
    assert entregar(evento('site')).status_code == 204
    assert saida.call_args.kwargs['json']['message'] == 'Peça aqui https://site.example/pedidos'
    assert client.get(settings).json['WHATSAPP_GOWA_BUTTONS'] is True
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
    config_file(WHATSAPP_PROVIDER=provedor, WHATSAPP_INSTANCE='painel', WHATSAPP_GOWA_BUTTONS=True,
                WHATSAPP_API_URL='https://provedor.example', WHATSAPP_API_KEY='credencial-envio',
                WHATSAPP_AUTO_MESSAGES={'menu': 'Olá, escolha uma consulta!'})
    if provedor == 'evolution':
        entrada = {'event': 'messages.upsert', 'instance': 'painel', 'data': {
            'key': {'remoteJid': JID, 'fromMe': False, 'id': uuid4().hex},
            'message': {'extendedTextMessage': {'text': 'menu'}}}}
        identidade = entrada['data']['key']
        campo_chat, campo_sessao = 'remoteJid', 'instance'
        rota = '/message/sendText/painel'
        esperado = {'number': NUMERO, 'text': 'Olá, escolha uma consulta!\n5 — Receber link de pagamento'}
    else:
        entrada = {'event': 'message', 'session': 'painel', 'payload': {
            'id': uuid4().hex, 'from': NUMERO + '@c.us', 'fromMe': False, 'body': 'menu'}}
        identidade = entrada['payload']
        campo_chat, campo_sessao = 'from', 'session'
        rota = '/api/sendText'
        esperado = {'session': 'painel', 'chatId': NUMERO + '@c.us',
                    'text': 'Olá, escolha uma consulta!\n5 — Receber link de pagamento'}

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


def test_evolution_aceita_telefone_alternativo_apenas_em_conversa_lid(client, gowa, config_file, db_session):
    _, saida = gowa
    config_file(WHATSAPP_PROVIDER='evolution', WHATSAPP_INSTANCE='painel', APP_BASE_URL='https://painel.example')
    db_session.add(UserProfile(media_user_id='8', username='ana', phone_number=NUMERO))
    db_session.commit()
    chave = {'remoteJid': '111@lid', 'remoteJidAlt': JID, 'fromMe': False, 'id': uuid4().hex}
    entrada = {'event': 'messages.upsert', 'instance': 'painel', 'data': {
        'key': chave, 'message': {'conversation': 'pagamento'}}}
    post_provedor(client, 'evolution', entrada)
    assert saida.call_args.kwargs['json']['number'] == NUMERO
    token = db_session.get(UserProfile, '8').payment_token
    assert token and saida.call_args.kwargs['json']['text'].endswith('/pay/' + token)
    chave.update(remoteJid='111@g.us', id=uuid4().hex)
    post_provedor(client, 'evolution', entrada)
    saida.assert_called_once()


def test_waha_consulta_conta_com_lid(client, gowa, db_session, config_file, monkeypatch):
    _, saida = gowa
    config_file(WHATSAPP_PROVIDER='waha', WHATSAPP_INSTANCE='', WHATSAPP_API_URL='https://waha.example',
                APP_BASE_URL='https://painel.example',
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
    dados.update(id=uuid4().hex, body='5')
    post_provedor(client, 'waha', entrada)
    token = db_session.get(UserProfile, '8').payment_token
    assert token and saida.call_args.kwargs['json']['text'].endswith('/pay/' + token)
    assert saida.call_args.kwargs['json']['chatId'] == lid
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


@pytest.fixture
def oferta_whatsapp(config_file, monkeypatch):
    from app.services.whatsapp_autoatendimento import responder

    config = config_file(WHATSAPP_AUTO_TRIAL=True, WHATSAPP_AUTO_LIBRARIES='Filmes',
                         WHATSAPP_AUTO_DURATION=120, WHATSAPP_AUTO_VALIDITY=30, WHATSAPP_AUTO_SCREENS=1,
                         APP_BASE_URL='https://painel.example')
    monkeypatch.setattr(extensions.media_server, 'get_libraries', lambda: [{'title': 'Filmes'}])
    # A cache de confirmação é compartilhada pelos workers.
    extensions.cache.clear()
    return lambda texto, numero=NUMERO: responder(config, numero, texto)


def test_convite_privado_reutilizado_nos_tres_provedores(client, gowa, oferta_whatsapp, config_file, db_session):
    from app.models import Invitation

    entregar, saida = gowa
    config_file(WHATSAPP_AUTO_MESSAGES={'convite': 'Aqui está seu teste.'})
    entregar(evento('menu'))
    assert '4 — Solicitar convite' in saida.call_args.kwargs['json']['message']
    entregar(evento('4', chat_id='123@g.us'))
    entregar(evento('confirmar teste'), segredo='incorreto')
    assert saida.call_count == 1
    entregar(evento('4'))
    assert '120 min' in saida.call_args.kwargs['json']['message']
    assert 'CONFIRMAR TESTE' in saida.call_args.kwargs['json']['message']
    assert not Invitation.query.count()
    entregar(evento('CONFIRMAR TESTE'))
    resposta = saida.call_args.kwargs['json']['message']
    convite = Invitation.query.one()
    assert resposta == 'Aqui está seu teste.\nhttps://painel.example/invite/' + convite.code
    assert convite.screen_limit == convite.max_uses == 1 and not convite.allow_downloads
    assert convite.trial_duration_minutes == 120 and json.loads(convite.libraries) == ['Filmes']
    assert not convite.telegram_id and NUMERO not in convite.origem_autoatendimento
    assert convite.whatsapp_numero == NUMERO and convite.whatsapp_sessao_gowa == 'painel'
    config_file(WHATSAPP_PROVIDER='evolution', WHATSAPP_INSTANCE='painel')
    post_provedor(client, 'evolution', {'event': 'messages.upsert', 'instance': 'painel', 'data': {
        'key': {'remoteJid': JID, 'fromMe': False, 'id': uuid4().hex}, 'message': {'conversation': 'confirmar teste'}}})
    assert saida.call_args.kwargs['json']['text'] == resposta

    config_file(WHATSAPP_PROVIDER='waha')
    post_provedor(client, 'waha', {'event': 'message', 'session': 'painel', 'payload': {
        'id': uuid4().hex, 'fromMe': False, 'from': NUMERO + '@c.us', 'body': 'confirmar teste'}})
    assert saida.call_args.kwargs['json']['text'] == resposta
    assert Invitation.query.count() == 1
    assert extensions.data_manager.reserve_invitation_use(convite.code, 'ana', '22')
    assert not extensions.data_manager.reserve_invitation_use(convite.code, 'outro', '23')
    assert 'já utilizou' in oferta_whatsapp('confirmar teste')


@pytest.mark.parametrize('servidor,provedor,cenario', [
    ('plex', 'gowa', 'normal'), ('jellyfin', 'waha', 'normal'), ('plex', 'evolution', 'normal'),
    ('jellyfin', 'gowa', 'falha_no_envio'), ('plex', 'gowa', 'contato_em_uso'), ('plex', 'gowa', 'desligado'),
])
def test_resgate_vincula_numero_e_confirma_o_teste(client, gowa, oferta_whatsapp, db_session, config_file,
                                                  monkeypatch, servidor, provedor, cenario):
    from types import SimpleNamespace
    from requests import ConnectionError
    from tzlocal import get_localzone
    from app.blueprints.api import invites
    from app.models import Invitation
    from app.services.media_server.plex.invite_manager import PlexInviteManager
    from app.services.media_server.jellyfin.account_manager import JellyfinAccountManager
    from app.utils.periodo_de_teste import fim_do_teste

    receber, saida = gowa
    receber(evento('4'))
    receber(evento('confirmar teste'))
    convite = Invitation.query.one()
    assert saida.call_count == 2 and '/invite/' in saida.call_args.kwargs['json']['message']
    saida.reset_mock()
    # A oferta mudou depois da emissão. Vale o tempo concedido no convite.
    config_file(WHATSAPP_AUTO_DURATION=90, WHATSAPP_PROVIDER=provedor, WHATSAPP_ENABLED=cenario != 'desligado',
                WHATSAPP_INSTANCE='painel' if provedor != 'gowa' else '',
                WHATSAPP_AUTO_MESSAGES={'resgate_concluido': 'Teste ativado por {duracao} min, até {fim}.'})
    uid = '88' if servidor == 'plex' else 'd' * 32
    conta = SimpleNamespace(id=uid, username='ana', email='ana@example.test', password='senha-de-teste')
    if servidor == 'plex':
        gestor = PlexInviteManager(None, Mock(), extensions.data_manager, Mock(), None, None)
        monkeypatch.setattr(gestor, 'send_invite', Mock(return_value={'success': True}))
        monkeypatch.setattr(gestor, '_accept_invite_v2', Mock(return_value={'success': True}))
        monkeypatch.setattr(gestor, '_apply_online_media_preferences', Mock())
    else:
        gestor = JellyfinAccountManager(SimpleNamespace(api=SimpleNamespace(base_url='https://jellyfin.example')),
                                        Mock(), extensions.data_manager, Mock())
        monkeypatch.setattr(gestor, 'create_account', Mock(return_value={'success': True, 'user_id': uid}))
    monkeypatch.setattr(invites, 'media_server', gestor)
    monkeypatch.setattr(gestor, 'conta_a_partir_de_credenciais', lambda dados: (conta, None))
    if cenario == 'falha_no_envio':
        saida.side_effect = ConnectionError()
    if cenario == 'contato_em_uso':
        extensions.data_manager.set_user_profile('99', {'username': 'bia', 'phone_number': NUMERO[2:]})
    pedido = {'code': convite.code, 'whatsapp': '14155552671'}
    assert NUMERO.encode() not in client.get('/api/invites/details/' + convite.code).data
    resposta = client.post('/api/invites/claim', json=pedido)
    assert resposta.json['success'] and NUMERO.encode() not in resposta.data
    perfil = db_session.get(UserProfile, uid)
    if cenario == 'contato_em_uso':
        assert perfil.phone_number is None
        saida.assert_not_called()
        return
    assert perfil.phone_number == NUMERO
    assert 'whatsapp' not in resposta.json['user_data']['contact_channels']
    assert client.post('/api/invites/claim/contacts', json={'whatsapp': '14155552671'}).json['success']
    assert perfil.phone_number == NUMERO
    assert not client.post('/api/invites/claim', json=pedido).json['success']
    if cenario == 'desligado':
        saida.assert_not_called()
        return
    saida.assert_called_once()
    corpo = saida.call_args.kwargs['json']
    fim = fim_do_teste(perfil).astimezone(get_localzone()).strftime('%d/%m/%Y às %H:%M')
    assert (corpo.get('message') or corpo['text']) == f'Teste ativado por 120 min, até {fim}.'
    assert NUMERO in (corpo.get('phone') or corpo.get('number') or corpo['chatId'])
    if provedor == 'gowa':
        assert saida.call_args.kwargs['headers']['X-Device-Id'] == 'painel'


def test_convite_antigo_recupera_numero_apenas_quando_o_remetente_volta(gowa, oferta_whatsapp, db_session):
    from app.models import Invitation

    receber, saida = gowa
    receber(evento('4'))
    receber(evento('confirmar teste'))
    antigo = Invitation.query.one()
    antigo.whatsapp_numero = antigo.whatsapp_sessao_gowa = None
    db_session.commit()
    receber(evento('confirmar teste'))
    assert Invitation.query.one().code == antigo.code
    assert antigo.whatsapp_numero == NUMERO
    assert saida.call_args.kwargs['json']['message'].endswith('/invite/' + antigo.code)


def test_confirmacao_pessoal_conta_existente_e_lid(oferta_whatsapp, db_session, monkeypatch):
    from app.models import Invitation

    oferta_whatsapp('4')
    outro = '5511988887778'
    # Um número não pode confirmar com a autorização de outro.
    assert 'CONFIRMAR TESTE' in oferta_whatsapp('confirmar teste', outro)
    extensions.cache.clear()
    assert 'CONFIRMAR TESTE' in oferta_whatsapp('confirmar teste')
    monkeypatch.setattr(extensions.notifier_manager, 'telefone_do_lid_waha', lambda *_: None)
    assert 'confirmar seu número' in oferta_whatsapp('confirmar teste', '123@lid')
    db_session.add_all([UserProfile(media_user_id='21', username='ana', phone_number=NUMERO),
                        UserProfile(media_user_id='22', username='bruno', phone_number='(11) 98888-7777')])
    db_session.commit()
    assert 'já tem uma conta' in oferta_whatsapp('confirmar teste')
    assert not Invitation.query.count()


def test_limite_por_numero_revogacao_e_limpeza(oferta_whatsapp, db_session):
    from datetime import datetime, timedelta, timezone
    from app.models import Invitation

    oferta_whatsapp('4')
    codigos = set()
    agora = datetime.now(timezone.utc)
    for _ in range(3):
        link = oferta_whatsapp('confirmar teste')
        assert link == oferta_whatsapp('confirmar teste')
        code = link.rsplit('/', 1)[-1]
        assert code not in codigos
        codigos.add(code)
        convite = db_session.get(Invitation, code)
        convite.expires_at = (agora - timedelta(minutes=1)).isoformat()
        db_session.commit()
        assert not extensions.data_manager.reserve_invitation_use(code, 'bruno')
    assert 'limite' in oferta_whatsapp('confirmar teste')
    for convite in Invitation.query.all():
        convite.created_at = (agora - timedelta(hours=25)).isoformat()
    db_session.commit()
    assert extensions.data_manager.limpar_convites_antigos(1) == 3
    novo = oferta_whatsapp('confirmar teste').rsplit('/', 1)[-1]
    assert novo not in codigos
    assert extensions.data_manager.delete_invitation(novo)
    assert not extensions.data_manager.reserve_invitation_use(novo, 'bruno')
    convite = db_session.get(Invitation, novo)
    convite.created_at = (agora - timedelta(days=20)).isoformat()
    db_session.commit()
    assert not extensions.data_manager.limpar_convites_antigos(1)
    assert 'revogado' in oferta_whatsapp('confirmar teste')


@pytest.mark.parametrize('mesma_pessoa', [True, False])
def test_emissao_simultanea_respeita_contato_e_cota_global(app, oferta_whatsapp, config_file, db_session,
                                                          monkeypatch, mesma_pessoa):
    from concurrent.futures import ThreadPoolExecutor
    from datetime import datetime, timezone
    from threading import Barrier
    from app.models import Invitation
    from app.services import convites_autoatendimento as convites
    from app.services.telegram_autoatendimento import responder as telegram

    # Lê o saldo em duas sessões antes de qualquer uma delas poder emitir.
    barreira = Barrier(2)
    def bibliotecas():
        barreira.wait(timeout=10)
        return [{'title': 'Filmes'}]
    monkeypatch.setattr(extensions.media_server, 'get_libraries', bibliotecas)
    cfg = config_file(AUTO_BOT_TRIAL=True, AUTO_BOT_LIBRARIES='Filmes')
    oferta_whatsapp('4')
    if not mesma_pessoa:
        for n in range(convites.MAX_TOTAL_POR_HORA - 1):
            db_session.add(Invitation(code=str(n), origem_autoatendimento='telegram:' + str(n),
                                      libraries='[]', screen_limit=1, allow_downloads=False,
                                      created_at=datetime.now(timezone.utc).isoformat()))
        db_session.commit()

    def confirmar(indice):
        with app.test_request_context():
            if mesma_pessoa or indice == 0:
                return oferta_whatsapp('confirmar teste')
            texto, botoes = telegram(cfg, '1234567', 'Confirmar teste')
            if 'inline_keyboard' in botoes:
                return botoes['inline_keyboard'][0][0]['url']
            return texto

    with ThreadPoolExecutor(max_workers=2) as executor:
        respostas = list(executor.map(confirmar, range(2)))
    if mesma_pessoa:
        assert respostas[0] == respostas[1] and '/invite/' in respostas[0]
        assert Invitation.query.count() == 1
    else:
        assert sum('limite' in resposta for resposta in respostas) == 1
        assert sum('/invite/' in resposta for resposta in respostas) == 1
        assert Invitation.query.count() == convites.MAX_TOTAL_POR_HORA


def test_configurar_oferta_independente_do_telegram(gowa, client, config_file, db_session):
    from flask import g
    from app.models import Invitation

    entregar, saida = gowa
    entregar(evento('menu'))
    assert '4 —' not in saida.call_args.kwargs['json']['message']
    entregar(evento('confirmar teste'))
    assert 'fechados' in saida.call_args.kwargs['json']['message']
    config_file(ADMIN_USER_ID='1', TELEGRAM_BOT_TOKEN='', APP_BASE_URL='https://painel.example')
    g.pop('_login_user', None)
    with client.session_transaction() as sessao:
        sessao.update(_user_id='1', _fresh=True, user_details={'id': '1', 'username': 'dono', 'role': 'admin'})
    rota = '/api/system/settings'
    assert client.post(rota, json={'WHATSAPP_AUTO_TRIAL': True}).status_code == 400
    oferta = dict(WHATSAPP_AUTO_TRIAL=True, WHATSAPP_AUTO_DURATION=90, WHATSAPP_AUTO_LIBRARIES='Séries',
                  WHATSAPP_AUTO_SCREENS=0, WHATSAPP_AUTO_VALIDITY=0)
    assert client.post(rota, json=oferta).json['success']
    for dados in ({'WHATSAPP_AUTO_DURATION': 0.5}, {'WHATSAPP_AUTO_VALIDITY': -1},
                  {'APP_BASE_URL': 'http://painel.example'}, {'WHATSAPP_AUTO_SCREENS': 7},
                  {'WHATSAPP_AUTO_LIBRARIES': ''}, {'WHATSAPP_AUTO_TRIAL': 'false'}):
        assert client.post(rota, json=dados).status_code == 400
    config = client.get(rota).json
    assert not config['AUTO_BOT_TRIAL'] and all(config[chave] == valor for chave, valor in oferta.items())
    entregar(evento('4'))
    condicoes = saida.call_args.kwargs['json']['message']
    assert all(valor in condicoes for valor in ('90 min', 'ilimitadas', 'Séries', 'sem expiração'))
    assert not Invitation.query.count()


@pytest.fixture
def botoes_gowa(gowa, config_file, monkeypatch):
    config_file(WHATSAPP_GOWA_BUTTONS=True)
    aceite = Mock(status_code=200)
    aceite.json.return_value = {'code': 'SUCCESS', 'results': {'message_id': 'enviada'}}
    interativo = Mock(return_value=aceite)
    monkeypatch.setattr('app.services.notifier_manager.requests.post', interativo)
    receber, textos = gowa
    return receber, textos, interativo


def test_menu_clicavel_e_consultas(botoes_gowa, db_session, config_file, monkeypatch):
    receber, textos, interativo = botoes_gowa
    db_session.add(UserProfile(media_user_id='77', username='ana', phone_number=NUMERO))
    db_session.commit()
    monkeypatch.setattr(extensions.overseerr_manager, 'get_user_requests',
                        lambda *args, **kwargs: {'success': True, 'requests': []})
    config_file(APP_BASE_URL='https://painel.example/assinantes/',
                WHATSAPP_AUTO_MESSAGES={'menu': 'Escolha uma consulta.', 'opcao_pagamento': '5 — Renovar'})
    evento_menu = evento('menu')
    assert receber(evento_menu).status_code == 204
    assert receber(evento_menu).status_code == 204
    interativo.assert_called_once()
    args, kwargs = interativo.call_args
    assert args == ('https://gowa.example/send/interactive',)
    assert kwargs['headers']['X-Device-Id'] == 'painel'
    assert kwargs['headers']['Authorization'].startswith('Basic ')
    assert kwargs['allow_redirects'] is False
    dados = kwargs['json']
    assert dados['phone'] == NUMERO and dados['body'] == 'Escolha uma consulta.\n5 — Renovar'
    lista, = dados['buttons']
    assert lista['name'] == 'single_select' and lista['params']['title'] == 'Escolher opção'
    opcoes = lista['params']['sections'][0]['rows']
    assert [opcao['title'] for opcao in opcoes] == ['Minha conta', 'Site de pedidos', 'Meus pedidos', 'Link de pagamento']
    textos.assert_not_called()
    for opcao, esperado in zip(opcoes, ['Minha conta · ana', 'https://pedidos.example', 'Você ainda não tem pedidos.']):
        # O comando é o ID enviado pelo painel, mesmo que o corpo imite outro botão.
        clique = evento('CONFIRMAR TESTE', selection={'kind': 'list', 'selected_id': opcao['id']})
        assert receber(clique).status_code == 204
        assert esperado in textos.call_args.kwargs['json']['message'].splitlines()
    receber(evento('', selection={'kind': 'list', 'selected_id': opcoes[-1]['id']}))
    token = db_session.get(UserProfile, '77').payment_token
    assert token and textos.call_args.kwargs['json']['message'].endswith(f'https://painel.example/assinantes/pay/{token}')
    assert textos.call_count == 4


def test_clique_de_teste_exige_oferta_do_remetente_e_reutiliza_convite(botoes_gowa, oferta_whatsapp, db_session):
    from app.models import Invitation

    receber, textos, interativo = botoes_gowa
    receber(evento('menu'))
    linhas = interativo.call_args.kwargs['json']['buttons'][0]['params']['sections'][0]['rows']
    teste, = [linha for linha in linhas if linha['title'] == 'Solicitar teste']
    receber(evento('', interactive_reply={'kind': 'list', 'id': teste['id']}))
    condicoes = interativo.call_args.kwargs['json']
    assert '120 min' in condicoes['body'] and 'CONFIRMAR TESTE' in condicoes['body']
    botao, = condicoes['buttons']
    assert botao['name'] == 'quick_reply' and botao['params']['display_text'] == 'Confirmar teste'
    identificador = botao['params']['id']
    resposta = {'kind': 'native_flow', 'name': 'quick_reply', 'response_json': json.dumps({'id': identificador})}
    outro = '5511988884444@s.whatsapp.net'
    receber(evento('', chat_id=outro, interactive_reply=resposta, **{'from': outro}))
    assert interativo.call_args.kwargs['json']['body'] == condicoes['body']
    assert Invitation.query.count() == 0
    clique = evento('', interactive_reply=resposta)
    assert receber(clique).status_code == 204
    assert receber(clique).status_code == 204
    textos.assert_called_once()
    convite = Invitation.query.one()
    assert textos.call_args.kwargs['json']['message'].endswith('/invite/' + convite.code)
    receber(evento('', selection={'kind': 'interactive', 'selected_id': identificador}))
    assert textos.call_args.kwargs['json']['message'].endswith('/invite/' + convite.code)
    assert Invitation.query.count() == 1
    assert extensions.data_manager.reserve_invitation_use(convite.code, 'ana', '77')
    receber(evento('', interactive_reply=resposta))
    assert 'já utilizou' in textos.call_args.kwargs['json']['message']


def test_recusa_do_interativo_envia_texto_uma_vez(botoes_gowa, config_file, caplog):
    receber, textos, interativo = botoes_gowa
    config_file(WHATSAPP_INSTANCE='secundaria')
    interativo.return_value.status_code = 404
    msg = evento('menu')
    del msg['session_id']
    assert receber(msg).status_code == 204
    assert receber(msg).status_code == 204
    interativo.assert_called_once()
    textos.assert_called_once()
    assert textos.call_args.args == ('https://gowa.example/send/message',)
    assert 'HTTP 404' in caplog.text and NUMERO not in caplog.text
    assert interativo.call_args.kwargs['json']['body'] == textos.call_args.kwargs['json']['message']
    for chamada in (textos, interativo):
        assert chamada.call_args.kwargs['headers']['X-Device-Id'] == 'secundaria'


def test_sem_segundo_envio_quando_entrega_incerta(botoes_gowa):
    from requests import Timeout

    receber, textos, interativo = botoes_gowa
    for codigo in (401, 403, 429, 500, 307):
        interativo.return_value.status_code = codigo
        assert receber(evento('menu')).status_code == 502
    interativo.return_value.status_code = 200
    interativo.return_value.json.return_value = {}
    assert receber(evento('menu')).status_code == 502
    interativo.side_effect = Timeout()
    assert receber(evento('menu')).status_code == 502
    textos.assert_not_called()


def test_cliques_desconhecidos_grupos_e_recurso_desligado(botoes_gowa, config_file):
    receber, textos, interativo = botoes_gowa
    for campos in [
        {'selection': {'selected_id': 'outro.id'}},
        {'interactive_reply': {'kind': 'native_flow', 'name': 'quick_reply', 'response_json': '{'}},
        {'interactive_reply': {'kind': 'native_flow', 'name': 'quick_reply', 'response_json': '[]'}},
        {'interactive_reply': {'kind': 'list', 'id': []}},
        {'selection': None},
        {'chat_id': '123@g.us', 'selection': {'kind': 'list', 'selected_id': 'painel.site'}},
        {'is_from_me': True, 'selection': {'kind': 'list', 'selected_id': 'painel.site'}},
    ]:
        assert receber(evento('2', **campos)).status_code == 204
    assert receber(evento('', selection={'selected_id': 'painel.site'}), segredo='outro').status_code == 403
    config_file(WHATSAPP_GOWA_BUTTONS=False)
    assert receber(evento('2', selection={'selected_id': 'painel.site'})).status_code == 204
    textos.assert_not_called()
    interativo.assert_not_called()


def test_menu_texto_e_corpo_longo_preservam_a_mensagem(botoes_gowa, oferta_whatsapp, config_file):
    receber, textos, interativo = botoes_gowa
    receber(evento('menu texto'))
    assert '4 —' in textos.call_args.kwargs['json']['message']
    receber(evento('4'))
    assert 'CONFIRMAR TESTE' in textos.call_args.kwargs['json']['message']
    modelo = 'á' * 3000
    config_file(WHATSAPP_AUTO_TRIAL=False, WHATSAPP_AUTO_MESSAGES={'menu': modelo})
    receber(evento('menu'))
    assert textos.call_args.kwargs['json']['message'] == modelo + '\n5 — Receber link de pagamento'
    interativo.assert_not_called()
