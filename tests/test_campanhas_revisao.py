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
