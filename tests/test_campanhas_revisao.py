"""Regressões da segunda rodada, com perfis persistidos e rede simulada."""
from xml.etree import ElementTree
from html import escape
from unittest.mock import Mock

import pytest
import requests

from app.models import UserProfile
from app.services.campanhas.telegram import fragmentos, contato
from tests.test_campanhas import API, DADOS, GUID, lote, enviar, confirmar  # noqa: F401

pytestmark = pytest.mark.integration


def test_telegram_vinculo_real(lote):
    UserProfile.query.update(dict(telegram_user=' 98765 '))
    lote.db.commit()
    assert enviar(lote, dict(DADOS, message='{telegram_id} / {telegram_user}'))['status'] == 'completed'
    chamada = lote.bot.send_message.call_args.kwargs
    assert chamada['chat_id'] == '98765' and '98765 / 98765' in chamada['text']
    assert contato(dict(telegram_id='123', telegram_user='@perfil')) == ('123', '@perfil')


@pytest.mark.parametrize('chat', ['@perfil', '-100123456789', '0', '', '123.45', '1'*20])
def test_sem_conversa_privada(lote, chat):
    UserProfile.query.update(dict(telegram_user=chat))
    lote.db.commit()
    assert lote.client.get(API+'/contacts').json['users'] == []
    lote.bot.send_message.assert_not_called()


@pytest.mark.parametrize('tag', ['b', 'i', 'code', 'a href="https://example.org"'])
def test_fragmentos_telegram(tag):
    original = 'a'*4094 + '<&💡>' + ' ação ☀️ 👩‍💻\n\n' * 900
    partes = fragmentos('<' + tag + '>' + escape(original) + '</' + tag.split()[0] + '>')
    textos = []
    for parte in partes:
        raiz = ElementTree.fromstring('<r>' + parte + '</r>')
        assert raiz[0].tag == tag.split()[0]
        textos.append(''.join(raiz.itertext()))
        assert len(textos[-1].encode('utf-16-le')) <= 8192
    assert ''.join(textos) == original


@pytest.mark.parametrize('variavel', ['payment_link', 'email', 'phone_number', 'username', 'name', 'price',
                                     'telegram_user', 'media_user_id', 'date', 'days_left', 'discord_user_id'])
def test_discord_privado_bloqueia_inclusive_api_direta(lote, variavel):
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.invalid')
    UserProfile.query.update(dict(discord_user_id='123', payment_token='ficticio', email='ana@example.org'))
    lote.db.commit()
    dados = dict(DADOS, channels=['discord'], message='{'+variavel+'}')
    pedido = confirmar(lote, dados)
    assert lote.client.post(API, json=dict(pedido, acknowledge=True)).status_code == 400
    assert lote.client.post(API+'/preview', json=dados).json['privacy']['discord'] == [variavel]
    requests.Session.post.assert_not_called()


def test_modelo_privado_e_plano_reduzido(lote):
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.invalid',
                DISCORD_BULK_MESSAGE_TEMPLATE='{"content":"<@{discord_user_id}> {email} {message}"}')
    UserProfile.query.update(dict(discord_user_id='123', email='ana@example.org'))
    lote.db.commit()
    pedido = confirmar(lote, dict(DADOS, message='Manutenção', channels=['telegram', 'discord']))
    assert lote.client.post(API, json=pedido).status_code == 400
    assert lote.client.post(API, json=dict(pedido, acknowledge=True)).status_code == 202
    lote.bot.send_message.assert_called_once()
    requests.Session.post.assert_not_called()


def test_webhook_exige_finalidade_e_destino(lote, monkeypatch):
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://teste.invalid',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"to":"{phone_number}","body":"{message}"}')
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    dados = dict(DADOS, channels=['webhook'])
    assert lote.client.post(API, json=confirmar(lote, dados)).status_code == 400
    lote.config(BULK_WEBHOOK_INDIVIDUAL=True)
    post = Mock(return_value=Mock(status_code=204, json=lambda: {}))
    monkeypatch.setattr(requests.Session, 'post', post)
    assert enviar(lote, dados)['status'] == 'completed'
    assert post.call_args.kwargs['json']['body'] == 'Olá Ana'


def test_dados_obrigatorios_e_assinatura(lote):
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', telegram_user='234', email='bia@example.org'))
    lote.db.commit()
    dados = dict(DADOS, message='{email}')
    previa = lote.client.post(API+'/preview', json=dados).json
    assert previa['totals']['missing'] == 1 and previa['totals']['variables'] == {'email': 1}
    pedido = confirmar(lote, dados)
    assert lote.client.post(API, json=pedido).status_code == 400
    UserProfile.query.filter_by(username='Bia').update(dict(email='novo@example.org'))
    lote.db.commit()
    assert lote.client.post(API, json=dict(pedido, acknowledge=True)).status_code == 409
    for nome in ('payment_link', 'days_left', 'date'):
        assert lote.client.post(API, json=confirmar(lote, dict(DADOS, message='{'+nome+'}'))).status_code == 400
    erro = lote.client.post(API+'/preview', json=dict(DADOS, message='{paymen_link}'))
    assert erro.status_code == 400 and 'payment_link' in erro.json['message']
    lote.bot.send_message.assert_not_called()


def test_upgrade_downgrade_diario_original(tmp_path):
    import sqlite3
    from tests.test_arranque_migracoes import executar

    def migrar(*args):
        executar(tmp_path, '-m', 'flask', 'db', *args)
    migrar('upgrade', 'c731ba2de045')
    arquivo = tmp_path / 'app_data.db'
    with sqlite3.connect(arquivo) as conn:
        conn.execute("INSERT INTO tasks(id,name,status) VALUES('anterior','bulk_notification','failed')")
        conn.execute("INSERT INTO bulk_campaigns(task_id,status,cancel_requested,totals,retained) "
                     "VALUES('anterior','cancelled',0,'{}',1)")
        conn.execute("INSERT INTO bulk_deliveries(task_id,media_user_id,channel,status,planned) "
                     "VALUES('anterior','2','telegram','unknown',1)")
    for passo in [('upgrade',), ('downgrade', 'c731ba2de045'), ('upgrade',)]:
        migrar(*passo)
        with sqlite3.connect(arquivo) as conn:
            assert conn.execute('SELECT status FROM bulk_deliveries').fetchone() == ('unknown',)
            assert not conn.execute('PRAGMA foreign_key_check').fetchall()


def test_continuar_nao_amplia_e_nao_repete(lote, monkeypatch):
    from app.services.campanhas import execucao as fila
    from app.services.campanhas.entrega import Transporte, Incerta
    from app.models import BulkCampaign
    lote.db.add(UserProfile(media_user_id=GUID, username='Bia', telegram_user='234'))
    lote.db.commit()
    def queda(t, *args):
        fila.cancelar(t.tarefa)
        raise Incerta()
    with monkeypatch.context() as m:
        m.setattr(Transporte, 'enviar', queda)
        pai = enviar(lote)
    assert pai['status'] == 'cancelled' and pai['totals']['unknown'] == 1
    lote.usuarios.append(dict(id=99, username='Novo'))
    lote.db.add(UserProfile(media_user_id='99', username='Novo', telegram_user='343'))
    lote.db.commit()
    dados = dict(parent_id=pai['task_id'], resume=True)
    filha = enviar(lote, dados, 'continuar-01')
    assert filha['totals']['selected'] == 1 and filha['status'] == 'completed'
    assert lote.bot.send_message.call_args.kwargs['chat_id'] == '234'
    assert lote.client.post(API+'/preview', json=dados).status_code == 400
    assert BulkCampaign.query.count() == 2


def test_vaga_global_em_processos_distintos(app, lote, monkeypatch):
    import multiprocessing
    from app.services.campanhas import execucao as fila
    from app.models import BulkCampaign, agora_utc
    from datetime import timedelta
    monkeypatch.setattr(fila, 'disparar', Mock())
    lote.config(BULK_MAX_CAMPAIGNS=1)
    ids = [enviar(lote, chave=f'campanha-{i}')['task_id'] for i in range(2)]
    contexto = multiprocessing.get_context('fork')
    resultados = contexto.Queue()
    def competir(tid):
        with app.app_context():
            fila.db.engine.dispose(close=False)
            resultados.put((tid, bool(fila.adquirir(tid))))
    processos = [contexto.Process(target=competir, args=(tid,)) for tid in ids]
    for processo in processos:
        processo.start()
    for processo in processos:
        processo.join(10)
        assert processo.exitcode == 0
    assert dict(resultados.get(timeout=2) for p in processos) == {ids[0]: True, ids[1]: False}
    BulkCampaign.query.update(dict(heartbeat=agora_utc()-timedelta(minutes=8)))
    lote.db.commit()
    fila.processar_fila()
    assert fila.buscar(ids[0])[1].status == 'interrupted'
    assert fila.adquirir(ids[1])


@pytest.mark.parametrize('segundos', [3, 60, 120])
def test_espera_persistente_sem_recusar_pendentes(lote, monkeypatch, segundos):
    from app.services.campanhas import execucao as fila
    from app.models import BulkDelivery, agora_utc
    from datetime import timedelta
    agora = agora_utc()
    monkeypatch.setattr(fila, 'agora_utc', lambda: agora)
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://teste.invalid',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"body":"{message}"}')
    lote.usuarios.append(dict(id=4, username='Gui'))
    post = Mock(side_effect=[Mock(status_code=429, headers={'Retry-After': str(segundos)})] +
                           [Mock(status_code=204, json=lambda: {})]*6)
    monkeypatch.setattr(requests.Session, 'post', post)
    dados = dict(DADOS, channels=['webhook', 'telegram'], message='Manutenção')
    resumo = enviar(lote, dados)
    tid = resumo['task_id']
    assert resumo['status'] == 'pending' and resumo['totals']['failed'] == 0
    assert resumo['totals']['waiting']['webhook']['count'] == 3
    assert post.call_count == 1 and lote.bot.send_message.call_count == 1
    assert BulkDelivery.query.filter_by(channel='webhook').one().status == 'waiting'
    assert fila.buscar(tid)[1].slot is None
    outro = enviar(lote, dict(dados, channels=['webhook']), 'outra-429')
    assert outro['status'] == 'pending' and post.call_count == 1
    fila.cancelar(outro['task_id'])
    agora += timedelta(seconds=segundos-1)
    fila.processar_fila()
    assert post.call_count == 1 and fila.buscar(tid)[1].heartbeat == agora
    agora += timedelta(seconds=1)
    fila.processar_fila()
    assert fila.buscar(tid)[1].status == 'completed'
    assert post.call_count == 4 and lote.bot.send_message.call_count == 1
    assert sorted(d.attempts for d in BulkDelivery.query.filter_by(channel='webhook')) == [1, 1, 2]


def test_retry_after_http_date_e_jitter():
    from datetime import datetime, timezone
    from app.services.campanhas.entrega import espera
    assert espera('Sun, 01 Nov 2026 10:02:00 GMT', 0, datetime(2026,11,1,10,tzinfo=timezone.utc)) == 120
    for valor in (None, 'x', 'nan', '-1'):
        assert 2 <= espera(valor, 1) <= 2.5


def test_esgotamento_de_tentativas_e_reenvio_incompativel(lote, monkeypatch):
    from app.models import BulkDelivery
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://teste.invalid', BULK_WEBHOOK_INDIVIDUAL=True,
                BULK_MAX_ATTEMPTS=1, WEBHOOK_BULK_MESSAGE_TEMPLATE='{"to":"{phone_number}","body":"{message}"}')
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    post = Mock(return_value=Mock(status_code=429, headers={'Retry-After':'60'}))
    monkeypatch.setattr(requests.Session, 'post', post)
    pai = enviar(lote, dict(DADOS, channels=['webhook']))
    assert pai['status'] == 'failed' and BulkDelivery.query.one().reason == 'exhausted'
    lote.config(BULK_WEBHOOK_INDIVIDUAL=False)
    pedido = confirmar(lote, dict(parent_id=pai['task_id']), 'outra-chave')
    assert lote.client.post(API, json=dict(pedido, acknowledge=True)).status_code == 400
    assert post.call_count == 1


def test_teste_exclusivo_administrativo(lote):
    dados = dict(message='Olá {name} {payment_link}', test=True, channels=['telegram'])
    lote.config(TELEGRAM_CHAT_ID='-100123')
    assert lote.client.post(API+'/preview', json=dados).status_code == 400
    lote.config(TELEGRAM_CHAT_ID='8899')
    assert lote.client.post(API+'/preview', json=dict(dados, user_ids=['2'])).status_code == 400
    pedido = confirmar(lote, dados)
    assert lote.client.post(API+'/test', json=pedido).status_code == 400
    pedido.update(confirm=True)
    assert lote.client.post(API, json=pedido).status_code == 400
    for codigo in (202, 200):
        resposta = lote.client.post(API+'/test', json=pedido)
        assert resposta.status_code == codigo
    assert lote.client.post(API+'/test', json=pedido).status_code == 429
    lote.bot.send_message.assert_called_once()
    chamada = lote.bot.send_message.call_args.kwargs
    assert chamada['chat_id'] == '8899' and 'example.org/renovar' in chamada['text']


def test_historico_individual_filtros_e_expiracao(lote, monkeypatch):
    from app.services.campanhas import execucao as fila
    from app.models import Task, agora_utc, BulkTarget
    from datetime import timedelta
    lote.usuarios[:] = [dict(id=i, username='Pessoa'+str(i)) for i in range(20, 38)]
    lote.db.add_all([UserProfile(media_user_id=str(u['id']), username=u['username'], telegram_user=str(u['id']))
                     for u in lote.usuarios])
    lote.db.commit()
    lote.bot.send_message.side_effect = [True]*17 + [requests.ReadTimeout('credencial')]
    tid = enviar(lote)['task_id']
    url = API+'/'+tid+'/deliveries'
    resposta = lote.client.get(url).json
    assert resposta['counts'] == {'accepted':17, 'unknown':1}
    assert resposta['total'] == 18 and resposta['pages'] == 2
    assert resposta['more'] and len(resposta['items']) == 15
    assert len(lote.client.get(url+'?page=2').json['items']) == 3
    filtro = lote.client.get(url+'?channel=telegram&status=unknown&q=Pessoa37')
    assert filtro.json['total'] == filtro.json['pages'] == 1
    item, = filtro.json['items']
    assert item['attempts'] == 1 and item['attempted'] and item['reason'] == 'uncertain'
    assert b'credencial' not in filtro.data and b'telegram_user' not in filtro.data
    Task.query.update(dict(completed_at=agora_utc()-timedelta(days=91)))
    lote.db.commit()
    fila.limpar_historico()
    assert lote.client.get(url).json['expired'] and not BulkTarget.query.count()


def test_visitante_sem_acesso_ao_diario_ou_teste(lote):
    from tests.test_users_api_authorization import _autenticar
    url = API+'/campanha/deliveries'
    _autenticar(lote.client, 2, 'user')
    assert lote.client.get(API+'/test/channels').status_code == 403
    assert lote.client.get(url).status_code == lote.client.post(API+'/test', json={}).status_code == 403


def test_reservas_concorrentes_de_continuacao(app, lote, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services.campanhas import execucao as fila
    from app.services.campanhas.plano import Invalida
    monkeypatch.setattr(fila, 'disparar', Mock())
    pai = enviar(lote)
    fila.cancelar(pai['task_id'])
    pedido = confirmar(lote, dict(parent_id=pai['task_id'], resume=True))
    barreira = Barrier(2)
    def retomar(i):
        with app.test_request_context('/'):
            barreira.wait()
            try:
                return fila.criar(pedido, '1', 'continuacao-' + str(i))[1]
            except Invalida:
                return False
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(retomar, range(2))) == 1


def test_continuacao_cancelada_nao_duplica_reserva(lote, monkeypatch):
    from app.services.campanhas import execucao as fila
    with monkeypatch.context() as contexto:
        contexto.setattr(fila, 'disparar', Mock())
        origem = enviar(lote)
        fila.cancelar(origem['task_id'])
        dados = dict(parent_id=origem['task_id'], resume=True)
        filha = enviar(lote, dados, 'filha-001')
        fila.cancelar(filha['task_id'])
    assert lote.client.post(API+'/preview', json=dados).status_code == 400
    assert enviar(lote, dict(parent_id=filha['task_id'], resume=True), 'filha-002')['status'] == 'completed'
    lote.bot.send_message.assert_called_once()


def test_queda_entre_canais_continua_so_o_nao_iniciado(lote, monkeypatch):
    from datetime import timedelta
    from app.models import BulkCampaign, BulkDelivery, agora_utc
    from app.services.campanhas import execucao as fila
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.invalid',
                WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='waha')
    UserProfile.query.update(dict(discord_user_id='123', phone_number='5511999999999'))
    lote.db.commit()
    with monkeypatch.context() as contexto:
        contexto.setattr(fila, 'disparar', Mock())
        tid = enviar(lote, dict(DADOS, message='Aviso', channels=['telegram','discord','whatsapp']))['task_id']
        dono = fila.adquirir(tid)
        for canal, estado in [('telegram','accepted'), ('discord','processing')]:
            lote.db.add(BulkDelivery(task_id=tid, media_user_id='2', channel=canal, planned=3,
                                     attempts=1, attempted_at=agora_utc(), status=estado))
        BulkCampaign.query.update(dict(heartbeat=agora_utc()-timedelta(minutes=6)))
        lote.db.commit()
        fila.processar_fila()
        fila.finalizar(tid, dono, 'completed', {})
    status = lote.client.get(API+'/'+tid).json
    assert status['status'] == 'interrupted' and status['totals']['unknown'] == 1
    assert status['resume_count'] == 1 and status['retry_count'] == 0
    post = Mock(return_value=Mock(status_code=201, json=lambda: {'id':'id'}))
    monkeypatch.setattr(requests.Session, 'post', post)
    dados = dict(parent_id=tid, resume=True)
    UserProfile.query.update(dict(phone_number='5511988888888'))
    lote.db.commit()
    assert lote.client.post(API+'/preview', json=dados).status_code == 409
    UserProfile.query.update(dict(phone_number='5511999999999'))
    lote.db.commit()
    resumo = enviar(lote, dados, 'retomar-queda')
    assert resumo['channels'] == ['whatsapp'] and resumo['status'] == 'completed'
    post.assert_called_once()
    lote.bot.send_message.assert_not_called()


def test_privacidade_ao_executar_tarefa_persistida(lote, monkeypatch):
    from app.services.campanhas import execucao as fila
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.invalid')
    UserProfile.query.update(dict(discord_user_id='123'))
    lote.db.commit()
    with monkeypatch.context() as contexto:
        contexto.setattr(fila, 'disparar', Mock())
        tid = enviar(lote, dict(DADOS, channels=['discord'], message='Aviso'))['task_id']
    lote.config(DISCORD_BULK_MESSAGE_TEMPLATE='{"content":"<@{discord_user_id}> {payment_link} {message}"}')
    fila.processar_fila()
    assert fila.buscar(tid)[1].status == 'failed'
    requests.Session.post.assert_not_called()


def test_push_resumo_financeiro_protege_titulo_e_corpo(lote, monkeypatch):
    from app import extensions as ext
    from app.models import PushSubscription
    from app.services import web_push
    lote.config(PUSH_ENABLED=True, PUSH_BULK_TITLE_TEMPLATE='Vence em {date}', APP_BASE_URL='https://site.invalid')
    UserProfile.query.update(dict(payment_token='privado'))
    lote.db.add(PushSubscription(media_user_id='2', endpoint='https://fcm.googleapis.com/wp/teste',
                auth=web_push.b64url(b'a'*16), p256dh=web_push.gerar_par_de_chaves()['publica']))
    lote.db.commit()
    push = Mock(disponivel=True)
    monkeypatch.setattr(ext, 'push_manager', push)
    monkeypatch.setattr(ext.data_manager, 'tokens_para_campanha', Mock(side_effect=AssertionError()))
    dados = dict(DADOS, message='{price} {payment_link}', channels=['push'])
    previa = lote.client.post(API+'/preview', json=dados).json
    assert previa['push_summary'] and previa['review'] and 'conta' in previa['samples']['push']['body']
    pedido = confirmar(lote, dados)
    assert lote.client.post(API, json=pedido).status_code == 400
    assert lote.client.post(API, json=dict(pedido, acknowledge=True)).status_code == 202
    conteudo = push.entregar_campanha.call_args.args[1]
    assert conteudo['url'] == '/account' and conteudo['body'] == previa['samples']['push']['body']
    assert not any(trecho in str(conteudo) for trecho in ['privado', '{price}', '{date}', 'http'])
    ext.data_manager.tokens_para_campanha.assert_not_called()


def test_link_preco_e_variavel_opcional(lote):
    lote.config(APP_BASE_URL='https://site.invalid?chave=1', RENEWAL_PRICE='40.00', SCREEN_PRICES={'2':''})
    UserProfile.query.update(dict(payment_token='teste', name='   '))
    lote.db.commit()
    previa = lote.client.post(API+'/preview', json=dict(DADOS, message='{price} {paymentlink}')).json
    assert previa['totals']['variables'] == {'price':1, 'paymentlink':1}
    assert previa['totals']['eligible'] == 0
    enviar(lote)
    assert 'Olá Ana' in lote.bot.send_message.call_args.kwargs['text']


def test_mencao_tecnica_so_no_conteudo(lote):
    lote.config(DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.invalid',
                DISCORD_BULK_MESSAGE_TEMPLATE='{"content":"{message}", "url":"<@{discord_user_id}>"}')
    UserProfile.query.update(dict(discord_user_id='123'))
    lote.db.commit()
    pedido = confirmar(lote, dict(DADOS, message='Aviso', channels=['discord']))
    assert lote.client.post(API, json=pedido).status_code == 400
    requests.Session.post.assert_not_called()


def test_webhook_conhecido_compartilhado_nao_aceita_excecao(lote):
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://hooks.slack.com/services/exemplo',
                BULK_WEBHOOK_INDIVIDUAL=True, WEBHOOK_BULK_MESSAGE_TEMPLATE='{"id":"{media_user_id}","body":"{message}"}')
    pedido = confirmar(lote, dict(DADOS, channels=['webhook']))
    assert lote.client.post(API, json=pedido).status_code == 400
    requests.Session.post.assert_not_called()


@pytest.mark.parametrize('texto', ['/pay/privado', 'https://teste.invalid/s/codigo',
    'https://hooks.slack.com/services/exemplo', 'https://exemplo.org/?access_token=privado'])
def test_links_sensiveis_nao_entram_no_historico(lote, texto):
    from app.models import Task
    resposta = lote.client.post(API+'/preview', json=dict(DADOS, message=texto))
    assert resposta.status_code == 400 and texto not in resposta.json['message']
    assert not Task.query.count()


def test_cancelamento_em_espera_conserva_aceites(lote, monkeypatch):
    lote.config(WEBHOOK_ENABLED=True, WEBHOOK_URL='https://exemplo.invalid',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"text":"{message}"}')
    post = Mock(return_value=Mock(status_code=429, headers={'Retry-After':'120'}))
    monkeypatch.setattr(requests.Session, 'post', post)
    status = enviar(lote, dict(DADOS, message='Aviso', channels=['telegram','webhook']))
    url = API+'/'+status['task_id']
    assert lote.client.post(url+'/cancel', json=dict(confirm=True)).status_code == 200
    status = lote.client.get(url).json
    assert status['totals']['partial'] == 1 and status['resume_count'] == 1
    assert status['totals']['failed'] == 0 and not status['totals'].get('waiting')
    assert lote.client.get(url+'/deliveries').json['counts'] == {'accepted':1,'cancelled':2}


@pytest.mark.parametrize('canais', [['discord'], ['webhook'], ['whatsapp'], ['whatsapp', 'discord', 'webhook']])
def test_teste_sem_telegram_ou_diretorio(lote, monkeypatch, canais):
    from app import extensions as ext
    from app.models import Task
    lote.config(TELEGRAM_ENABLED=False, TELEGRAM_CHAT_ID='', WHATSAPP_ENABLED=True,
                WHATSAPP_API_URL='https://wa.test', WHATSAPP_PROVIDER='waha',
                DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.test/secreto',
                WEBHOOK_ENABLED=True, WEBHOOK_URL='https://hook.test/secreto',
                WEBHOOK_BULK_MESSAGE_TEMPLATE='{"text":"{message}"}', BULK_WEBHOOK_INDIVIDUAL=False)
    monkeypatch.setattr(ext.media_server, 'get_all_users', Mock(side_effect=AssertionError()))
    monkeypatch.setattr(ext.data_manager, 'tokens_para_campanha', Mock(side_effect=AssertionError()))
    respostas = [Mock(status_code=400 if len(canais)>1 and c == 'discord' else 200,
                       json=lambda: {'id':'123'}) for c in canais]
    post = Mock(side_effect=respostas)
    monkeypatch.setattr(requests.Session, 'post', post)
    dados = dict(message='Aviso @everyone @here <@123>', test=True, channels=canais)
    if 'whatsapp' in canais:
        dados['phone'] = '+55 (11) 99999-9999'
    if canais == ['whatsapp']:
        dados['message'] += ' {payment_link}'
    previa = lote.client.post(API+'/preview', json=dados).json
    assert 'secreto' not in str(previa) and '5511999999999' not in str(previa)
    pedido = dict(confirmar(lote, dados), confirm=True)
    if 'discord' in canais or 'webhook' in canais:
        assert lote.client.post(API+'/test', json=pedido).status_code == 400
        pedido['confirm_shared'] = True
    resposta = lote.client.post(API+'/test', json=pedido)
    assert resposta.status_code == 202, resposta.json
    assert lote.client.post(API+'/test', json=pedido).status_code == 200
    campanha = lote.client.get(API+'/'+resposta.json['task_id']).json
    assert campanha['status'] == ('partial' if len(canais)>1 else 'completed')
    assert campanha['audience'] == 'test' and campanha['totals']['selected'] == 1
    assert post.call_count == len(canais)
    for c, chamada in zip(canais, post.call_args_list):
        corpo = chamada.kwargs['json']
        assert '[TESTE]' in str(corpo)
        if c == 'whatsapp':
            assert '5511999999999' in str(corpo) and '9999' not in Task.query.one().payload
        if c == 'discord':
            assert corpo['allowed_mentions'] == {'parse': [], 'users': []}
            assert all(v not in str(corpo) for v in ('@everyone','@here','<@'))
    ext.media_server.get_all_users.assert_not_called()
    ext.data_manager.tokens_para_campanha.assert_not_called()
    lote.bot.send_message.assert_not_called()


def test_teste_recusa_canais_e_destinos_nao_autorizados(lote):
    lote.config(TELEGRAM_CHAT_ID='')
    assert all(lote.client.get(API+'/test/channels').json['channels'].values())
    dados = dict(test=True, message='Olá')
    for campos in [{}, dict(channels=[]), dict(channels=['telegram'])]:
        assert lote.client.post(API+'/preview', json=dict(dados, **campos)).status_code == 400
    lote.config(TELEGRAM_CHAT_ID='23456')
    dados['channels'] = ['telegram']
    for extras in [dict(user_ids=['2']), dict(target_audience='all'), dict(device_id=1), dict(phone='11999999999'),
                   dict(url='https://teste.invalid'), dict(parent_id='outra'), dict(sealed_phone='abc')]:
        assert lote.client.post(API+'/preview', json=dict(dados, **extras)).status_code == 400
    pedido = confirmar(lote, dados)
    del pedido['test']
    assert lote.client.post(API, json=dict(pedido, target_audience='all')).status_code == 409
    lote.bot.send_message.assert_not_called()
