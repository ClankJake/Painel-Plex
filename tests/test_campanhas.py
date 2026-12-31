"""Campanhas com SQLite real e provedores substituídos antes de qualquer POST."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from itertools import count
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

from app import extensions as ext
from app.models import PushSubscription, Task, UserProfile, BulkCampaign, BulkDelivery, agora_utc
from app.services import web_push
from app.services.campanhas import execucao as fila
from app.services.campanhas.entrega import Transporte, Recusada, Incerta
from app.services.campanhas.plano import Plano
from tests.test_users_api_authorization import _autenticar

CLIENTES = count(1)
API = '/api/system/bulk-notify'
GUID = '0c80f9ca-1c75-4d15-8995-7621158429ca'
DADOS = dict(message='Olá {name}', target_audience='all', channels=['telegram'])
pytestmark = pytest.mark.integration


@pytest.fixture
def lote(client, config_file, db_session, monkeypatch):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', ADMIN_USER='admin', TELEGRAM_ENABLED=True,
                TELEGRAM_BOT_TOKEN='123:teste', BULK_SEND_INTERVAL_SECONDS=0,
                DISCORD_ENABLED=False, WEBHOOK_ENABLED=False, WHATSAPP_ENABLED=False, PUSH_ENABLED=False)
    # Cada cenário tem um cliente independente, como nas telas de configurações.
    client.environ_base['REMOTE_ADDR'] = f'2001:db8:504::{next(CLIENTES):x}'
    _autenticar(client, 1, 'admin')
    usuarios = [dict(id=2, username='Ana'), dict(id=GUID, username='Bia')]
    db_session.add(UserProfile(media_user_id=2, username='Ana', telegram_user='222', screen_limit=2))
    db_session.commit()
    monkeypatch.setattr(ext.media_server, 'get_all_users', lambda **kw: usuarios)
    bot = Mock()
    monkeypatch.setattr(ext.notifier_manager, '_get_bot', lambda config: bot)
    monkeypatch.setattr(requests.Session, 'post', Mock(side_effect=AssertionError('rede bloqueada')))
    monkeypatch.setattr(ext.socketio, 'start_background_task', lambda f: f())
    return SimpleNamespace(client=client, bot=bot, usuarios=usuarios, config=config_file, db=db_session)


def confirmar(lote, dados=DADOS, chave='tentativa-01'):
    previa = lote.client.post(API + '/preview', json=dados)
    assert previa.status_code == 200, previa.json
    return dict(dados, confirmation=previa.json['confirmation'], idempotency_key=chave)


def enviar(lote, dados=DADOS, chave='tentativa-01'):
    resposta = lote.client.post(API, json=confirmar(lote, dados, chave))
    assert resposta.status_code == 202, resposta.json
    return lote.client.get(API + '/' + resposta.json['task_id']).json


def test_idempotencia_e_novo_envio(lote):
    pedido = confirmar(lote)
    assert lote.bot.send_message.call_count == 0
    primeira = lote.client.post(API, json=pedido)
    segunda = lote.client.post(API, json=pedido)
    assert primeira.status_code == 202, primeira.json
    assert segunda.status_code == 200 and primeira.json['task_id'] == segunda.json['task_id']
    assert lote.client.post(API, json=dict(pedido, message='outra')).status_code == 409
    assert lote.bot.send_message.call_count == 1
    nova = enviar(lote, chave='tentativa-02')
    assert nova['status'] == 'completed' and nova['task_id'] != primeira.json['task_id']
    assert nova['totals']['accepted'] == nova['totals']['ignored'] == 1
    assert lote.bot.send_message.call_count == 2


@pytest.mark.parametrize('erro', [dict(target_audience='qualquer'), dict(target_audience=[]),
    dict(message='  '), dict(message=0), dict(message='x'*8001), dict(message=None),
    dict(channels=[]), dict(channels=['sms']), dict(channels=['discord']),
    *(dict(target_audience='specific', user_ids=ids) for ids in
      (None, [], {}, '2', [True], [2.0], [' '], ['2', '3'], ['abc']))])
def test_validacao_antes_da_fila(lote, erro):
    resposta = lote.client.post(API, json=dict(DADOS, idempotency_key='pedido-01', **erro))
    assert resposta.status_code == 400
    assert not Task.query.count()


def test_json_invalido_e_persistido(lote):
    assert lote.client.post(API, data='{', content_type='application/json').status_code == 400
    tarefa = Task(name=fila.NOME, payload=json.dumps(dict(DADOS, target_audience='outros')))
    lote.db.add(tarefa)
    lote.db.commit()
    fila.processar_fila()
    assert fila.buscar(tarefa.id)[1].status == 'failed'
    lote.bot.send_message.assert_not_called()


def test_plex_jellyfin_e_templates(lote):
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', name='<B> "{username}"', telegram_user='123'))
    lote.db.commit()
    lote.config(RENEWAL_PRICE='', SCREEN_PRICES={'2': '15.00'}, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://teste.invalid',
                BULK_WEBHOOK_INDIVIDUAL=True, WEBHOOK_BULK_MESSAGE_TEMPLATE='{"id":"{media_user_id}","text":"{message}"}')
    plano = Plano(dict(target_audience='specific', user_ids=[2, '2', GUID, GUID],
                       message='{name}', channels=['telegram','webhook']))
    assert list(plano.destinos) == ['2', GUID]
    com_preco = Plano(dict(DADOS, message='{price} {days_left}'))
    assert not com_preco.destinos and 'days_left' in com_preco.previa()['warnings']
    com_preco = Plano(dict(DADOS, message='{price}'))
    assert 'R$ 15,00' in com_preco.render('telegram', com_preco.valores('2'))
    assert list(com_preco.destinos) == ['2']
    assert '&lt;B&gt; &quot;{username}&quot;' in plano.render('telegram', plano.valores(GUID))
    assert plano.render('webhook', plano.valores(GUID))['text'] == '<B> "{username}"'
    invalida = lote.client.post(API+'/preview', json=dict(DADOS, message='{desconhecido}'))
    assert invalida.status_code == 400 and 'desconhecido' in invalida.json['message']


def test_link_unico_sem_efeitos_na_previa(lote, monkeypatch):
    lote.config(APP_BASE_URL='https://site.test')
    lote.db.query(UserProfile).update(dict(payment_token='ficticio', expiration_date='2030-01-01T00:00:00+00:00'))
    lote.db.commit()
    tokens = Mock(wraps=ext.data_manager.tokens_para_campanha)
    monkeypatch.setattr(ext.data_manager, 'tokens_para_campanha', tokens)
    pedido = confirmar(lote, dict(DADOS, message='{date} {days_left} {paymentlink} {payment_link}'))
    tokens.assert_not_called()
    assert lote.client.post(API, json=pedido).status_code == 202
    tokens.assert_called_once()
    texto = lote.bot.send_message.call_args.kwargs['text']
    assert texto.count('https://site.test/pay/ficticio') == 2 and '01/01/2030' in texto
    assert 'ficticio' not in Task.query.one().payload


def test_somente_push(lote, monkeypatch):
    lote.config(TELEGRAM_ENABLED=False, PUSH_ENABLED=True)
    assinatura = dict(media_user_id=2, endpoint='https://fcm.googleapis.com/wp/teste',
                      auth=web_push.b64url(b'a'*16), p256dh=web_push.gerar_par_de_chaves()['publica'])
    push = Mock(disponivel=True)
    monkeypatch.setattr(ext, 'push_manager', push)
    lote.db.add(PushSubscription(**assinatura))
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', media_server_type='outro'))
    lote.db.flush()
    lote.db.add(PushSubscription(**dict(assinatura, media_user_id=GUID, endpoint=assinatura['endpoint'] + '2')))
    lote.db.commit()
    contatos = lote.client.get(API+'/contacts').json
    assert contatos['users'] == [dict(id='2', username='Ana', channels=['push'])]
    assert enviar(lote, dict(DADOS, channels=['push'], acknowledge=True))['status'] == 'completed'
    push.entregar_campanha.assert_called_once()
    lote.db.expire_all()
    assert PushSubscription.query.filter_by(media_user_id='2').one().last_success_at
    assert PushSubscription.query.filter_by(media_user_id=GUID).one().last_success_at is None
    lote.bot.send_message.assert_not_called()


def test_mudanca_e_falha_de_preparacao(lote, monkeypatch):
    pedido = confirmar(lote)
    lote.usuarios.append(dict(id=3, username='Gui'))
    assert lote.client.post(API, json=pedido).status_code == 409
    monkeypatch.setattr(ext.media_server, 'get_all_users', Mock(side_effect=RuntimeError('secreto')))
    resposta = lote.client.post(API, json=pedido)
    assert resposta.status_code == 503 and b'secreto' not in resposta.data
    assert not Task.query.count()


def test_parcial_e_reenvio(lote, monkeypatch):
    lote.config(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='waha')
    lote.db.query(UserProfile).update(dict(phone_number='5511999999999'))
    lote.db.commit()
    post = Mock(side_effect=[Mock(status_code=400), Mock(status_code=201, json=lambda: {'id': 'wa-1'})])
    monkeypatch.setattr(requests.Session, 'post', post)
    original = enviar(lote, dict(DADOS, channels=['telegram', 'whatsapp']))
    assert original['status'] == 'partial' and original['totals']['partial'] == 1
    assert original['retry_count'] == 1
    nova = enviar(lote, dict(parent_id=original['task_id']), 'tentativa-02')
    assert nova['status'] == 'completed' and nova['channels'] == ['whatsapp']
    assert nova['parent_id'] == original['task_id'] and post.call_count == 2
    assert lote.bot.send_message.call_count == 1
    assert lote.client.post(API+'/preview', json=dict(parent_id=original['task_id'])).status_code == 400


@pytest.mark.parametrize('erro,contador', [(Recusada(), 'failed'), (Incerta(), 'unknown')])
def test_falha_total_ou_incerta(lote, monkeypatch, erro, contador):
    monkeypatch.setattr(Transporte, 'enviar', Mock(side_effect=erro))
    resumo = enviar(lote)
    assert resumo['status'] == 'failed'
    assert resumo['totals'][contador] == resumo['current'] == 1
    assert resumo['retry_count'] == int(contador == 'failed')


def test_retry_after_sem_repetir_timeout(lote):
    pausa = Mock()
    canal = Transporte(Plano(DADOS), 'id', pausa)
    canal.http.post = Mock(side_effect=[Mock(status_code=429, headers={'Retry-After': '3'}),
                                       Mock(status_code=204), requests.ReadTimeout()])
    assert canal.post('https://teste.invalid').status_code == 204
    pausa.assert_called_once_with(3)
    with pytest.raises(Incerta):
        canal.post('https://teste.invalid')
    assert canal.http.post.call_count == 3


def test_cancelar_durante_envio(lote, monkeypatch):
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', telegram_user='456'))
    lote.db.commit()
    def cancelar(transporte, *args):
        fila.cancelar(transporte.tarefa)
    monkeypatch.setattr(Transporte, 'enviar', cancelar)
    resumo = enviar(lote)
    assert resumo['status'] == 'cancelled' and resumo['current'] == 1
    assert BulkDelivery.query.one().status == 'accepted'


def test_disputa_e_reinicio(app, lote, monkeypatch):
    monkeypatch.setattr(fila, 'disparar', lambda *args: None)
    tid = enviar(lote)['task_id']
    barreira = threading.Barrier(2)
    def disputar(_):
        with app.app_context():
            barreira.wait()
            return fila.adquirir(tid)
    with ThreadPoolExecutor(2) as workers:
        assert sum(bool(d) for d in workers.map(disputar, range(2))) == 1
    lote.db.add(BulkDelivery(task_id=tid, media_user_id='2', channel='telegram', status='unknown'))
    BulkCampaign.query.update(dict(heartbeat=agora_utc()-timedelta(minutes=6)))
    lote.db.commit()
    fila.processar_fila()
    resumo = lote.client.get(API+'/'+tid).json
    assert resumo['status'] == 'interrupted' and resumo['totals']['unknown'] == 1
    assert not resumo['retry_count'] and not fila.adquirir(tid)


def test_historico_paginado_e_permissoes(lote):
    lote.db.add_all([Task(name=fila.NOME, payload='{"message":"antiga"}', status='completed') for i in range(12)])
    lote.db.commit()
    assert len(lote.client.get(API+'?page=2&q=antiga&status=completed').json['items']) == 2


def test_nao_administrador(lote):
    _autenticar(lote.client, 2, 'user')
    for url in ('', '/contacts', '/123'):
        assert lote.client.get(API + url).status_code == 403
    for url in ('', '/preview', '/123/cancel'):
        assert lote.client.post(API + url, json={}).status_code == 403


@pytest.mark.parametrize('n', [100, 500, 1000, 5000])
def test_carga_simulada(lote, monkeypatch, n):
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://mock.invalid',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"text":"{message}"}')
    lote.usuarios[:] = [dict(id=i, username=f'Pessoa {i}') for i in range(1, n+1)]
    post = Mock(return_value=Mock(status_code=200, json=lambda: {}))
    monkeypatch.setattr(requests.Session, 'post', post)
    inicio = time.monotonic()
    resumo = enviar(lote, dict(DADOS, message='Aviso geral', channels=['webhook']))
    print(n, round(time.monotonic()-inicio, 3))
    assert resumo['current'] == resumo['totals']['accepted'] == post.call_count == n


def test_telegram_apenas_por_id(lote, monkeypatch):
    monkeypatch.setattr(ext.data_manager, 'perfis_para_campanha',
                        lambda: [dict(media_user_id=2, telegram_id='987')])
    assert enviar(lote)['status'] == 'completed'
    assert lote.bot.send_message.call_args.kwargs['chat_id'] == '987'


def test_upgrade_preserva_campanhas_antigas(tmp_path):
    import sqlite3
    from tests.test_arranque_migracoes import executar
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade', 'b782a71cf104')
    arquivo = tmp_path / 'app_data.db'
    with sqlite3.connect(arquivo) as conn:
        conn.execute("INSERT INTO tasks(id,name,payload,status,progress_current,progress_total) "
                     "VALUES ('antiga','bulk_notification','{}','completed',3,3)")
    executar(tmp_path, '-m', 'flask', 'db', 'upgrade')
    with sqlite3.connect(arquivo) as conn:
        assert conn.execute("SELECT status,progress_current FROM tasks WHERE id='antiga'").fetchone() == ('completed', 3)
        assert conn.execute('SELECT count(*) FROM bulk_deliveries').fetchone() == (0,)
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_corrida_entre_inicio_imediato_e_agendador(app, lote, monkeypatch):
    trabalhos = []
    monkeypatch.setattr(ext.socketio, 'start_background_task', trabalhos.append)
    pedido = confirmar(lote)
    tid = lote.client.post(API, json=pedido).json['task_id']
    fila.processar_fila()
    assert len(trabalhos) == 2
    with ThreadPoolExecutor(2) as pool:
        resultados = [pool.submit(f) for f in trabalhos]
        for resultado in resultados:
            resultado.result()
    lote.bot.send_message.assert_called_once()
    assert fila.buscar(tid)[1].status == 'completed'
    assert BulkDelivery.query.count() == 1


def test_chave_simultanea_em_duas_conexoes(app, lote, monkeypatch):
    pedido = confirmar(lote)
    barreira = threading.Barrier(2)
    iniciar = Mock()
    monkeypatch.setattr(fila, 'disparar', iniciar)

    def criar(_):
        with app.test_request_context('/'):
            barreira.wait()
            return fila.criar(pedido, '1', 'simultanea')
    with ThreadPoolExecutor(2) as pool:
        resultados = list(pool.map(criar, range(2)))
    assert len(set(tid for tid, _nova in resultados)) == 1
    assert sum(nova for _tid, nova in resultados) == 1
    iniciar.assert_called_once()


def test_salas_separadas_e_revogacao(app, lote, monkeypatch):
    from app import sockets
    monkeypatch.setattr(sockets, 'background_task_greenlet', True)
    monkeypatch.setattr(fila, 'disparar', Mock())
    a, b = [enviar(lote, chave=chave)['task_id'] for chave in ('primeiro', 'segundo-2')]
    ns = '/dashboard'
    conexoes = [ext.socketio.test_client(app, namespace=ns, flask_test_client=lote.client) for _ in range(2)]
    try:
        for cliente, tid in zip(conexoes, (a, b)):
            assert cliente.emit('bulk_watch', dict(task_id=tid), namespace=ns, callback=True)
        fila.emitir(a, 'end', 'completed', {})
        eventos = conexoes[0].get_received(ns)
        assert eventos[0]['args'][0]['task_id'] == a
        assert not conexoes[1].get_received(ns)
        lote.config(ADMIN_USER_ID='9')
        fila.emitir(b, 'progress', 'running', {})
        assert not any(cliente.is_connected(ns) for cliente in conexoes)
    finally:
        for cliente in conexoes:
            if cliente.is_connected(ns):
                cliente.disconnect(namespace=ns)


def test_cancelar_entre_canais_nao_conta_sucesso_integral(lote, monkeypatch):
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.test')
    UserProfile.query.update(dict(discord_user_id='123'))
    lote.db.commit()
    def interromper(transporte, uid, canal, valores):
        fila.cancelar(transporte.tarefa)
    monkeypatch.setattr(Transporte, 'enviar', interromper)
    resumo = enviar(lote, dict(DADOS, message='Aviso geral', channels=['telegram', 'discord']))
    assert resumo['status'] == 'cancelled'
    assert resumo['totals']['partial'] == 1 and resumo['totals']['accepted'] == 0
    assert BulkDelivery.query.count() == 1


def test_reenvio_na_fila_nao_repete_telegram(lote, monkeypatch):
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.test')
    UserProfile.query.update(dict(discord_user_id='123'))
    lote.db.commit()
    post = Mock(side_effect=[Mock(status_code=400), Mock(status_code=204, json=lambda: {})])
    monkeypatch.setattr(requests.Session, 'post', post)
    original = enviar(lote, dict(DADOS, message='Aviso geral', channels=['telegram', 'discord']))
    with monkeypatch.context() as contexto:
        contexto.setattr(fila, 'disparar', Mock())
        pedido = confirmar(lote, dict(parent_id=original['task_id']), 'reenviar')
        tid = lote.client.post(API, json=pedido).json['task_id']
        assert lote.client.post(API, json=dict(pedido, idempotency_key='reenviar-2')).status_code == 400
    fila.processar_fila()
    assert fila.buscar(tid)[1].status == 'completed'
    assert lote.bot.send_message.call_count == 1 and post.call_count == 2


def test_mensagem_dividida_com_falha_na_segunda_parte(lote):
    lote.bot.send_message.side_effect = [True, False]
    dados = enviar(lote, dict(DADOS, message='x'*5000))
    assert dados['totals']['unknown'] == 1 and dados['retry_count'] == 0


def test_filtros_e_retencao(lote):
    dados = enviar(lote)
    assert lote.client.get(API+'?channel=push').json['items'] == []
    assert len(lote.client.get(API+'?channel=telegram&from=2000-01-01&to=2099-01-01&q=Olá').json['items']) == 1
    Task.query.update(dict(completed_at=agora_utc()-timedelta(days=92)))
    lote.db.commit()
    fila.limpar_historico()
    historico = lote.client.get(API+'/'+dados['task_id']).json
    assert historico['totals'] == dados['totals'] and not historico['message']
    assert BulkDelivery.query.count() == 0


def test_publicos_e_webhook_dependente_de_telefone(lote):
    lote.usuarios[1]['is_disabled'] = True
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://hook.test',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"to":"{phone_number}","body":"{message}"}')
    assert not Plano(dict(DADOS, message='Aviso geral', channels=['webhook'])).destinos
    lote.config(WEBHOOK_BULK_MESSAGE_TEMPLATE='{"text":"{message}"}')
    assert list(Plano(dict(DADOS, message='Aviso geral', target_audience='active', channels=['webhook'])).destinos) == ['2']
    assert list(Plano(dict(DADOS, message='Aviso geral', target_audience='blocked', channels=['webhook'])).destinos) == [GUID]


def test_rotacao_em_lote_e_privacidade(lote):
    vencido = agora_utc()-timedelta(days=1)
    UserProfile.query.update(dict(payment_token='antigo', payment_token_expires_at=vencido))
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', payment_token='atual',
                            payment_token_expires_at=agora_utc()+timedelta(days=5)))
    lote.db.commit()
    tokens = ext.data_manager.tokens_para_campanha(['2', GUID], {})
    assert tokens['2'] != 'antigo' and tokens[GUID] == 'atual'
    assert tokens == ext.data_manager.tokens_para_campanha(['2', GUID], {})
    assert 'payment_token' not in next(iter(ext.data_manager.perfis_para_campanha()))
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://teste.invalid',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"token":"segredo","text":"{message}"}')
    previa = lote.client.post(API+'/preview', json=dict(DADOS, message='Aviso geral', channels=['webhook']))
    assert previa.status_code == 200 and b'segredo' not in previa.data
    assert lote.client.post(API+'/preview', json=dict(DADOS, message='https://site.test/pay/privado')).status_code == 400


def test_cancelamento_pendente_exige_confirmacao(lote, monkeypatch):
    monkeypatch.setattr(fila, 'disparar', Mock())
    tid = enviar(lote)['task_id']
    url = API+'/'+tid+'/cancel'
    assert lote.client.post(url, json={}).status_code == 400
    assert lote.client.post(url, json={'confirm': True}).status_code == 200
    assert not fila.adquirir(tid)
    assert lote.client.get(API+'/'+tid).json['status'] == 'cancelled'


def test_sem_contatos_nao_cria_tarefa(lote):
    dados = dict(DADOS, target_audience='specific', user_ids=[GUID])
    assert lote.client.post(API, json=confirmar(lote, dados)).status_code == 400
    assert not Task.query.count()


def test_meio_indisponivel_depois_da_previa(lote):
    pedido = confirmar(lote)
    lote.config(TELEGRAM_ENABLED=False)
    assert lote.client.post(API, json=pedido).status_code == 400
    assert not Task.query.count()


def test_whatsapp_sem_confirmacao_nao_pode_ser_reenviado(lote, monkeypatch):
    lote.config(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='waha')
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    monkeypatch.setattr(requests.Session, 'post', Mock(return_value=Mock(status_code=200, json=lambda: {})))
    resumo = enviar(lote, dict(DADOS, channels=['whatsapp']))
    assert resumo['totals']['unknown'] == 1 and resumo['retry_count'] == 0


def test_polling_de_campanha_longa_nao_esgota_limite_padrao(lote, monkeypatch):
    monkeypatch.setattr(fila, 'disparar', Mock())
    tid = enviar(lote)['task_id']
    assert fila.adquirir(tid)
    Task.query.update(dict(started_at=agora_utc()-timedelta(minutes=8)))
    lote.db.commit()
    for _ in range(55):
        resposta = lote.client.get(API+'/'+tid)
        assert resposta.status_code == 200 and resposta.json['status'] == 'running'
        assert resposta.json['duration'] >= 480


def test_catalogo_push_separa_credenciais_modelos_e_inscricoes(lote, monkeypatch):
    from app.services.push_manager import PushManager
    gestor = PushManager(ext.data_manager)
    monkeypatch.setattr(ext, 'push_manager', gestor)

    def catalogo(**config):
        lote.config(**config)
        return lote.client.get(API + '/contacts').json

    assert not catalogo(PUSH_ENABLED=False)['push']['enabled']
    sem_chaves = catalogo(PUSH_ENABLED=True, PUSH_VAPID_PUBLIC_KEY='', PUSH_VAPID_PRIVATE_KEY='')
    assert 'VAPID' in sem_chaves['channels']['push']
    chaves = web_push.gerar_par_de_chaves()
    # Simula uma gravação em outro processo. O gestor não recebeu reload.
    ligado = catalogo(PUSH_VAPID_PUBLIC_KEY=chaves['publica'], PUSH_VAPID_PRIVATE_KEY=chaves['privada'],
                      PUSH_BULK_TITLE_TEMPLATE='', PUSH_BULK_MESSAGE_TEMPLATE='')
    assert gestor.disponivel and ligado['channels']['push'] is None
    assert ligado['push'] == dict(users=0, devices=0, enabled=True, available=True, operational=True)
    assert chaves['privada'] not in str(ligado)
    assert 'inválido' in catalogo(PUSH_BULK_MESSAGE_TEMPLATE='texto')['channels']['push']
    assert 'inválido' in catalogo(PUSH_BULK_MESSAGE_TEMPLATE='{message}',
                                  PUSH_BULK_TITLE_TEMPLATE='{inexistente}')['channels']['push']
    lote.config(PUSH_BULK_TITLE_TEMPLATE='')
    dados = dict(DADOS, channels=['push'], message='Aviso')
    assert lote.client.post(API + '/preview', json=dados).json['totals']['eligible'] == 0
    assert lote.client.post(API, json=confirmar(lote, dados)).status_code == 400
    assert not Task.query.count()
    assert not catalogo(PUSH_ENABLED=False)['push']['operational'] and not gestor.disponivel


def test_push_diretorio_sem_perfil_dispositivos_invalidos_e_outro_servidor(lote, monkeypatch):
    lote.config(TELEGRAM_ENABLED=False, PUSH_ENABLED=True, MEDIA_SERVER_TYPE='plex')
    monkeypatch.setattr(ext, 'push_manager', Mock(disponivel=True))
    aparelho = dict(auth=web_push.b64url(b'a'*16), p256dh=web_push.gerar_par_de_chaves()['publica'])
    def inscricao(i, dono):
        return dict(aparelho, id=i, media_user_id=dono, endpoint=f'https://fcm.googleapis.com/wp/{i}')
    itens = [inscricao(1, '2'), inscricao(2, 2), inscricao(3, None), inscricao(4, GUID),
             inscricao(5, '55'), dict(inscricao(6, 2), endpoint='https://exemplo.invalid/'),
             dict(inscricao(7, 2), auth='xxx')]
    monkeypatch.setattr(ext.data_manager, 'get_all_push_subscriptions', lambda: itens)
    monkeypatch.setattr(ext.data_manager, 'perfis_para_campanha',
                        lambda: [dict(media_user_id=GUID, media_server_type='jellyfin')])
    resposta = lote.client.get(API + '/contacts').json
    assert resposta['users'] == [dict(id='2', username='Ana', channels=['push'])]
    assert resposta['push']['users'] == 1 and resposta['push']['devices'] == 2
    assert 'fcm.googleapis' not in str(resposta)
    itens[:] = itens[-2:]
    assert lote.client.get(API + '/contacts').json['push']['devices'] == 0


def test_metadados_de_todas_as_variaveis(lote):
    from app.services.campanhas.privacidade import VARIAVEIS
    lista = lote.client.get(API + '/contacts').json['placeholders']
    assert sorted(v['name'] for v in lista) == list(VARIAVEIS)
    assert len({v['category'] for v in lista}) == 3
    assert all(v['example'] and v['restriction'] and v['description'] for v in lista)
