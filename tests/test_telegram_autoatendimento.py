from datetime import timedelta

import pytest
from flask import g

from app.models import Invitation, TelegramVinculo, UserProfile, agora_utc
from app.services.telegram_autoatendimento import segredo


@pytest.fixture()
def config_bot(config_file, db_session):
    return config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', ADMIN_USER='dono',
                       APP_BASE_URL='https://painel.example', TELEGRAM_ENABLED=True, AUTO_BOT_ENABLED=True,
                       TELEGRAM_BOT_TOKEN='123:' + 'x' * 32, AUTO_BOT_SUPPORT='@suporte',
                       AUTO_BOT_TRIAL=True, AUTO_BOT_LIBRARIES='Filmes', AUTO_BOT_VALIDITY=30,
                       AUTO_BOT_DURATION=120, AUTO_BOT_SCREENS=1)


@pytest.fixture()
def enviar(client, config_bot):
    def post(texto, chat=44, tipo='private'):
        return client.post('/api/telegram/webhook', json={
            'message': {'from': {'id': chat}, 'chat': {'id': chat, 'type': tipo}, 'text': texto}},
            headers={'X-Telegram-Bot-Api-Secret-Token': segredo(config_bot)})
    return post


def callback(client, config, dados, chat=44, autor=None):
    return client.post('/api/telegram/webhook', json={'callback_query': {
        'id': '1234', 'from': {'id': autor or chat}, 'data': dados,
        'message': {'chat': {'id': chat, 'type': 'private'}, 'message_id': 17}}},
        headers={'X-Telegram-Bot-Api-Secret-Token': segredo(config)})


def formulario(client):
    dados = client.post('/api/telegram/status', json={'acao': 'retomar'}).json
    return dict(telegram_revisao=dados['telegram_revisao'], telegram_versao=dados.get('versao'))


def entrar(client, uid, role='user'):
    g.pop('_login_user', None)
    with client.session_transaction() as session:
        session['user_details'] = dict(id=uid, username='dono' if role == 'admin' else 'assinante',
                                       role=role, email='user@example.test')
        session['_user_id'] = uid
        session['_fresh'] = True


def url(resposta):
    return resposta.json['reply_markup']['inline_keyboard'][0][0]['url']


def test_menu_privado(client, enviar):
    assert client.post('/api/telegram/webhook', json={}).status_code == 403
    assert enviar('/conta', tipo='group').status_code == 204
    botoes = enviar('/start').json['reply_markup']['keyboard']
    assert {b for row in botoes for b in row} == {'Minha conta', 'Renovar acesso', 'Solicitar teste', 'Falar com suporte'}
    assert url(enviar('Falar com suporte')) == 'https://t.me/suporte'
    assert url(enviar('Renovar acesso')).endswith('/account')


@pytest.mark.parametrize('agente,atendimento,outro', [
    ('TELEGRAM_ENABLED', 'AUTO_BOT_ENABLED', 'WHATSAPP_AUTO_ENABLED'),
    ('WHATSAPP_ENABLED', 'WHATSAPP_AUTO_ENABLED', 'AUTO_BOT_ENABLED'),
])
def test_desligar_agente_exige_reativar_seu_autoatendimento(client, config_file, enviar, agente, atendimento, outro):
    config_file(WHATSAPP_ENABLED=True, WHATSAPP_AUTO_ENABLED=True, WHATSAPP_PROVIDER='gowa',
                WHATSAPP_API_URL='https://gowa.example', WHATSAPP_WEBHOOK_SECRET='segredo-de-teste')
    entrar(client, '1', 'admin')
    settings = '/api/system/settings'
    # Um formulário antigo pode enviar a chave do atendimento ainda marcada.
    assert client.post(settings, json={agente: False, atendimento: True}).json['success']
    salvo = config_file()
    assert salvo[atendimento] is False and salvo[outro] is True
    assert client.get(settings).json[atendimento] is False

    if agente == 'TELEGRAM_ENABLED':
        assert enviar('Confirmar teste').status_code == 204
        assert Invitation.query.count() == 0
        assert client.post('/api/telegram/conectar').status_code == 400
    else:
        assert client.post('/api/whatsapp/webhook', json={}).status_code == 204
        assert client.post('/api/whatsapp/gowa/aplicar', json={}).status_code == 400
        assert enviar('/start').json['method'] == 'sendMessage'

    assert client.post(settings, json={agente: True}).json['success']
    assert client.get(settings).json[atendimento] is False
    assert client.post(settings, json={atendimento: True}).json['success']
    assert client.get(settings).json[atendimento] is True


def test_corrige_configuracao_antiga_sem_reativar_atendimento(config_file):
    from app.config import load_or_create_config

    config_file(TELEGRAM_ENABLED=False, AUTO_BOT_ENABLED=True, WHATSAPP_ENABLED=False, WHATSAPP_AUTO_ENABLED=True)
    load_or_create_config()
    salvo = config_file()
    assert salvo['AUTO_BOT_ENABLED'] is False and salvo['WHATSAPP_AUTO_ENABLED'] is False


def test_teste_repetido_expirado_e_resgatado(enviar, db_session, monkeypatch):
    monkeypatch.setattr('app.extensions.media_server.get_libraries', lambda: [{'title': 'Filmes'}])
    assert '120 min' in enviar('Solicitar teste').json['text']
    primeiro = url(enviar('Confirmar teste'))
    assert primeiro == url(enviar('Confirmar teste'))
    convite = Invitation.query.one()
    assert convite.telegram_id == '44' and convite.max_uses == 1 and convite.screen_limit == 1
    convite.expires_at = '2000-01-01T00:00:00+00:00'
    db_session.commit()
    segundo = url(enviar('Confirmar teste'))
    assert segundo != primeiro
    novo = db_session.get(Invitation, segundo.split('/')[-1])
    novo.use_count = 1
    db_session.commit()
    assert 'já utilizou' in enviar('Confirmar teste').json['text']


def test_vinculo_exige_prova_e_renovacao_usa_o_perfil(enviar, client, db_session, monkeypatch):
    perfil = UserProfile(media_user_id='22', username='assinante', telegram_user='44', screen_limit=2,
                         expiration_date='2026-12-15')
    db_session.add(perfil)
    db_session.commit()
    assert 'assinante' not in enviar('/conta').json['text']
    entrar(client, '22')
    monkeypatch.setattr('app.blueprints.telegram._api', lambda *args, **kw: {'username': 'TesteBot', 'url': ''})
    def novo_desafio():
        resposta = client.post('/api/telegram/vincular')
        assert resposta.status_code == 303
        return '/start ' + resposta.location.split('?start=')[1]
    pagina = client.get('/account')
    assert pagina.status_code == 200 and b'Vincular Telegram' in pagina.data
    expirado = novo_desafio()
    TelegramVinculo.query.one().validade = agora_utc() - timedelta(seconds=1)
    db_session.commit()
    assert 'expirado' in enviar(expirado).json['text']
    perfil.telegram_user = None
    db_session.commit()
    desafio = novo_desafio()
    assert 'Conta vinculada' in enviar(desafio).json['text']
    assert perfil.telegram_user == '44'
    pagina = client.get('/account').data
    assert b'Desvincular Telegram' in pagina and b'>Vincular Telegram<' not in pagina
    assert 'expirado' in enviar(desafio, chat=45).json['text']
    assert '15/12/2026' in enviar('Minha conta').json['text']
    assert url(enviar('/renovar')) == 'https://painel.example/pay/' + perfil.payment_token
    assert url(enviar('/renovar', chat=45)).endswith('/account')
    client.post('/api/telegram/desvincular', json=formulario(client))
    assert perfil.telegram_user is None
    assert b'>Vincular Telegram<' in client.get('/account').data
    assert url(enviar('/conta')).endswith('/account')


def test_registro_do_webhook_e_token_mascarado(config_bot, client, monkeypatch):
    assert client.post('/api/telegram/conectar').status_code != 200
    entrar(client, '1', 'admin')
    chamadas = {}
    def api(config, metodo, **dados):
        chamadas[metodo] = dados
        return {'username': 'TesteBot'} if metodo == 'getMe' else {'url': ''} if metodo == 'getWebhookInfo' else True
    monkeypatch.setattr('app.blueprints.telegram._api', api)
    assert client.post('/api/telegram/conectar').json['success']
    pagina = client.get('/settings')
    assert pagina.status_code == 200 and b'Salvar altera' in pagina.data
    assert chamadas['setWebhook']['allowed_updates'] == ['message', 'callback_query']
    assert chamadas['setWebhook']['secret_token'] == segredo(config_bot)
    assert chamadas['setWebhook']['url'] == 'https://painel.example/api/telegram/webhook'
    assert client.get('/api/system/settings').json['TELEGRAM_BOT_TOKEN']['is_set']
    assert client.post('/api/system/settings', json={'TELEGRAM_BOT_TOKEN': '  ' + config_bot['TELEGRAM_BOT_TOKEN'] + '  '}).status_code == 200


CLAIM = '/api/invites/claim/telegram'


@pytest.fixture()
def resgate(client, config_bot, db_session, monkeypatch):
    from app.extensions import limiter
    limiter.reset()  # Cada caso representa um novo cliente.
    from datetime import datetime, timezone
    from app.services import telegram_vinculo as tv

    monkeypatch.setattr('app.blueprints.telegram._api', lambda *args, **kw: {'username': 'TesteBot', 'url': ''})

    def preparar(**convite):
        db_session.add(UserProfile(media_user_id='22', username='assinante'))
        db_session.commit()
        tv.autorizar_resgate('22', 'autorizacao', convite)
        with client.session_transaction() as sessao:
            sessao['resgate_recente'] = {
                'media_user_id': '22', 'autorizacao_telegram': 'autorizacao',
                'em': datetime.now(timezone.utc).isoformat(),
            }
        return gerar(client)
    return preparar


def gerar(client):
    resposta = client.post(CLAIM, json={'acao': 'gerar'})
    assert resposta.json['segundos'] == 900
    return '/start ' + resposta.json['link'].split('?start=')[1]


@pytest.mark.parametrize('auto_ativo', [True, False])
def test_resgate_recebe_start_pelo_webhook(config_bot, config_file, enviar, client, resgate, auto_ativo):
    config_file(TELEGRAM_ENABLED=True, AUTO_BOT_ENABLED=auto_ativo)
    inicio = resgate()
    assert 'Conta vinculada' in enviar(inicio).json['text']
    assert client.post(CLAIM).json['vinculado']
    assert enviar(inicio).status_code == 204
    if not auto_ativo:
        assert enviar('/conta').status_code == 204
        config_file(AUTO_BOT_ENABLED=True)
    assert 'assinante' in enviar('/conta').json['text']


@pytest.mark.parametrize('principal,esperado', [('principal', 'principal'), ('', 'anterior')])
def test_migracao_do_token_antigo(config_file, principal, esperado):
    from app.config import load_or_create_config
    config_file(TELEGRAM_BOT_TOKEN=principal, AUTO_BOT_TOKEN='anterior')
    atualizado = load_or_create_config()
    assert atualizado['TELEGRAM_BOT_TOKEN'] == esperado
    assert 'AUTO_BOT_TOKEN' not in atualizado


@pytest.mark.parametrize('origem', ['autoatendimento', 'api', 'admin'])
def test_convite_confirmado_atualiza_o_perfil_e_o_autoatendimento(client, enviar, resgate, origem, config_bot, monkeypatch):
    inicio = resgate(origem_convite=origem, telegram_id='44',
                     origem_autoatendimento='telegram:44' if origem == 'autoatendimento' else None)
    assert 'outra conta' in enviar(inicio, chat=45).json['text']
    resposta = enviar(inicio).json
    assert 'assinante' not in resposta['text']
    assert not client.post(CLAIM).json['vinculado']
    confirmar = resposta['reply_markup']['inline_keyboard'][0][0]['callback_data']
    chamadas = []
    monkeypatch.setattr('app.blueprints.telegram._api', lambda cfg, metodo, **kw: chamadas.append((metodo, kw)))
    callback(client, config_bot, confirmar, chat=45)
    callback(client, config_bot, confirmar, autor=45)
    assert not UserProfile.query.one().telegram_user
    callback(client, config_bot, confirmar)
    callback(client, config_bot, confirmar)
    assert [m for m, _ in chamadas] == ['answerCallbackQuery'] * 3 + [
        'editMessageText', 'sendMessage', 'answerCallbackQuery']
    assert 'já foi confirmado' in chamadas[-1][1]['text']
    assert chamadas[0][1]['text'] == chamadas[1][1]['text'] == 'Solicitação inválida, encerrada ou expirada.'
    assert 'Conta vinculada' in chamadas[-2][1]['text']
    assert chamadas[-3][1]['reply_markup'] == {'inline_keyboard': []}
    assert client.post(CLAIM).json['vinculado']
    assert UserProfile.query.one().telegram_user == TelegramVinculo.query.one().chat_id == '44'
    assert url(enviar('/renovar')).startswith('https://painel.example/pay/')


def test_revogacao_e_reciclagem(client, enviar, resgate, data_manager):
    antigo = resgate()
    novo = gerar(client)
    assert 'expirado' in enviar(antigo).json['text']
    assert 'Conta vinculada' in enviar(novo).json['text']
    data_manager.set_user_profile('22', {'telegram_user': '45'})
    assert url(enviar('/conta')).endswith('/account')
    assert url(enviar('/conta', chat=45)).endswith('/account')
    assert client.post(CLAIM, json={'acao': 'gerar'}).status_code == 403
    data_manager.delete_user_profile('22')
    assert client.post(CLAIM).status_code == 403
    data_manager.set_user_profile('22', {'username': 'nova'})
    assert client.post(CLAIM).status_code == 403


def test_duas_confirmacoes(app, config_bot, resgate):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services import telegram_vinculo as tv
    codigo = resgate().split('vincular_')[1]
    barreira = Barrier(2)

    def executar(chat):
        with app.app_context():
            barreira.wait(timeout=5)
            return tv.confirmar(config_bot, codigo, chat)[0]

    with ThreadPoolExecutor(max_workers=2) as executor:
        resultados = list(executor.map(executar, ['44', '45']))
    assert resultados.count('vinculado') == 1
    assert UserProfile.query.one().telegram_user == TelegramVinculo.query.one().chat_id


def test_rollback_e_conflito(db_session, resgate, enviar, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    inicio = resgate()
    with monkeypatch.context() as m:
        def falhar():
            raise SQLAlchemyError('segredo')
        m.setattr(db_session, 'commit', falhar)
        assert 'Não foi possível' in enviar(inicio).json['text']
    assert not UserProfile.query.one().telegram_user
    assert not TelegramVinculo.query.one().chat_id
    db_session.add(UserProfile(media_user_id='33', username='outra', telegram_user='44'))
    db_session.commit()
    assert 'outra conta' in enviar(inicio).json['text']
    assert not TelegramVinculo.query.one().chat_id


def test_bibliotecas_para_o_teste(client, config_bot, monkeypatch):
    assert client.get('/api/invites/libraries').status_code != 200
    entrar(client, '1', 'admin')
    monkeypatch.setattr('app.blueprints.api.invites.media_server.get_libraries',
                        lambda: [{'title': 'Filmes'}, {'title': 'Séries'}])
    assert client.get('/api/invites/libraries').json['libraries'] == ['Filmes', 'Séries']


def test_exclusao_permanente_libera_um_novo_convite(enviar, client, db_session, monkeypatch):
    from app.extensions import data_manager

    monkeypatch.setattr('app.extensions.media_server.get_libraries', lambda: [{'title': 'Filmes'}])
    primeiro = url(enviar('Confirmar teste')).rsplit('/', 1)[-1]
    data_manager.reserve_invitation_use(primeiro, 'assinante', '22')
    perfil = UserProfile(media_user_id='22', username='assinante', telegram_user='44', status='inactive')
    db_session.add(perfil)
    db_session.commit()
    assert 'já utilizou' in enviar('Confirmar teste').json['text']

    entrar(client, '1', 'admin')
    assert client.post('/api/users/delete-permanently', json={'media_user_id': '22'}).json['success']
    segundo = url(enviar('Confirmar teste')).rsplit('/', 1)[-1]
    assert segundo != primeiro
    assert url(enviar('Confirmar teste')).endswith('/' + segundo)
    assert data_manager.get_invitation(primeiro)['use_count'] == 1
    data_manager.reserve_invitation_use(segundo, 'assinante', '22')
    assert 'já utilizou' in enviar('Confirmar teste').json['text']


def test_log_do_bot_distingue_emissao_e_reuso_sem_expor_o_convite(enviar, monkeypatch, caplog):
    monkeypatch.setattr('app.extensions.media_server.get_libraries', lambda: [{'title': 'Filmes'}])
    with caplog.at_level('INFO', logger='app.services.telegram_autoatendimento'):
        convite = url(enviar('Confirmar teste'))
        assert url(enviar('Confirmar teste')) == convite
    assert 'novo convite de teste emitido' in caplog.text
    assert 'convite de teste válido reutilizado' in caplog.text
    assert convite.rsplit('/', 1)[-1] not in caplog.text


def test_log_de_falha_de_conexao_omite_token(config_bot, monkeypatch, caplog):
    import requests
    from app.blueprints.telegram import _api

    def falhar(*args, **kwargs):
        raise requests.Timeout(config_bot['TELEGRAM_BOT_TOKEN'])

    monkeypatch.setattr('app.blueprints.telegram.requests.post', falhar)
    assert _api(config_bot, 'getMe') is None
    assert 'getMe' in caplog.text and 'Timeout' in caplog.text
    assert config_bot['TELEGRAM_BOT_TOKEN'] not in caplog.text


def test_textos_personalizados_salvos_e_aplicados(client, enviar, config_bot):
    entrar(client, '1', 'admin')
    textos = {'menu': 'Bem-vindo!', 'condicoes': 'Teste de {duracao} minutos para {bibliotecas}.'}
    endpoint = '/api/system/settings'
    assert client.post(endpoint, json={'AUTO_BOT_MESSAGES': textos}).json['success']
    assert client.get(endpoint).json['AUTO_BOT_MESSAGES'] == textos
    assert enviar('/start').json['text'] == 'Bem-vindo!'
    assert enviar('/teste').json['text'] == 'Teste de 120 minutos para Filmes.'
    assert client.post(endpoint, json={'AUTO_BOT_MESSAGES': {'menu': '{senha}'}}).status_code == 400
    assert client.post(endpoint, json={'AUTO_BOT_MESSAGES': {}}).json['success']
    assert enviar('/start').json['text'] == 'Olá! Como podemos ajudar?'


def test_teste_com_telas_ilimitadas_e_convite_sem_expiracao(client, enviar, monkeypatch):
    entrar(client, '1', 'admin')
    endpoint = '/api/system/settings'
    assert client.post(endpoint, json={'AUTO_BOT_SCREENS': 0, 'AUTO_BOT_VALIDITY': 0}).json['success']
    assert client.get(endpoint).json['AUTO_BOT_SCREENS'] == 0
    assert client.get(endpoint).json['AUTO_BOT_VALIDITY'] == 0
    condicoes = enviar('Solicitar teste').json['text']
    assert 'Telas simultâneas: ilimitadas' in condicoes
    assert 'sem expiração' in condicoes
    monkeypatch.setattr('app.extensions.media_server.get_libraries', lambda: [{'title': 'Filmes'}])
    convite = url(enviar('Confirmar teste'))
    assert url(enviar('Confirmar teste')) == convite
    registro = Invitation.query.one()
    assert registro.screen_limit == 0 and registro.expires_at is None
    assert registro.trial_duration_minutes == 120
    for campo, valor in [('AUTO_BOT_SCREENS', -1), ('AUTO_BOT_SCREENS', 7), ('AUTO_BOT_SCREENS', 0.5),
                         ('AUTO_BOT_DURATION', 0), ('AUTO_BOT_VALIDITY', -1), ('AUTO_BOT_VALIDITY', 0.5)]:
        assert client.post(endpoint, json={campo: valor}).status_code == 400


def test_status_local_cancelamento_e_sessao(resgate, client, enviar, monkeypatch):
    from datetime import datetime, timezone
    chamadas = []

    def api(config, metodo, **kw):
        chamadas.append(metodo)
        return {'username': 'Bot', 'url': 'https://painel.example/api/telegram/webhook'}

    monkeypatch.setattr('app.blueprints.telegram._api', api)
    inicio = resgate()
    codigo = inicio.split('vincular_')[1]
    for _ in range(3):
        resposta = client.post(CLAIM + '/status', json={'acao': 'verificar', 'codigo': codigo})
        assert resposta.json['estado'] == 'pendente' and not resposta.json['link']
    assert chamadas.count('getWebhookInfo') == 1
    assert client.post(CLAIM, json={'acao': 'cancelar', 'versao': resposta.json['versao']}).json['estado'] == 'cancelado'
    assert 'expirado' in enviar(inicio).json['text']
    with client.session_transaction() as sessao:
        sessao['resgate_recente'] = dict(sessao['resgate_recente'],
                                         em=(datetime.now(timezone.utc) - timedelta(hours=3)).isoformat())
    assert client.post(CLAIM + '/status').status_code == 403


def test_webhook_externo_nao_e_alterado(client, resgate, monkeypatch):
    resgate()
    chamadas = []

    def api(config, metodo, **kw):
        chamadas.append(metodo)
        return {'url': 'https://externo.example/'}

    monkeypatch.setattr('app.blueprints.telegram._api', api)
    assert client.post(CLAIM, json={'acao': 'gerar'}).json['estado'] == 'ocupado'
    assert chamadas == ['getWebhookInfo']


def test_fila_envio_falha_depois_do_commit(client, resgate, monkeypatch):
    from app.services import telegram_vinculo as tv
    inicio = resgate()
    chamadas = []
    monkeypatch.setattr(tv, 'procurar_chat', lambda *args: tv.Resultado(chat_id='44'))
    monkeypatch.setattr('app.blueprints.telegram._api', lambda cfg, metodo, **kw: chamadas.append(metodo))
    dados = {'acao': 'verificar', 'codigo': inicio.split('vincular_')[1]}
    for _ in range(2):
        assert client.post(CLAIM + '/status', json=dados).json['vinculado']
    assert chamadas == ['sendMessage']
    assert UserProfile.query.one().telegram_user == '44'


def test_desvincular_invalida_autorizacao(client, resgate, enviar):
    inicio = resgate()
    entrar(client, '22')
    assert client.post('/api/telegram/desvincular', json={}, headers={'Origin': 'https://externo.test'}).status_code == 403
    assert client.post('/api/telegram/desvincular', json=formulario(client)).json['success']
    assert 'expirado' in enviar(inicio).json['text']
    assert client.post(CLAIM, json={'acao': 'gerar'}).status_code == 403


@pytest.mark.parametrize('servidor', ['plex', 'jellyfin'])
def test_teste_interno_do_pedido_ate_a_renovacao(servidor, client, enviar, db_session, monkeypatch, config_bot):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from app import extensions
    from app.blueprints.api import invites
    from app.services.media_server.plex.invite_manager import PlexInviteManager
    from app.services.media_server.jellyfin.account_manager import JellyfinAccountManager

    extensions.limiter.reset()
    monkeypatch.setattr('app.extensions.media_server.get_libraries', lambda: [{'title': 'Filmes'}])
    convite = url(enviar('Confirmar teste')).split('/')[-1]
    assert Invitation.query.one().origem_convite == 'autoatendimento'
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
    monkeypatch.setattr(invites, 'notifier_manager', Mock())
    monkeypatch.setattr(gestor, 'conta_a_partir_de_credenciais', lambda dados: (conta, None))
    monkeypatch.setattr('app.blueprints.telegram._api', lambda *a, **kw: {'username': 'TesteBot', 'url': ''})
    resposta = client.post('/api/invites/claim', json={'code': convite})
    assert resposta.json['success']
    assert 'telegram_user' not in resposta.json['user_data']
    client.post('/api/invites/claim/contacts', json={'telegram': '45'})
    assert not db_session.get(UserProfile, uid).telegram_user
    comando = gerar(client)
    assert 'outra conta' in enviar(comando, chat=45).json['text']
    confirmar = enviar(comando).json['reply_markup']['inline_keyboard'][0][0]['callback_data']
    chamadas = []
    monkeypatch.setattr('app.blueprints.telegram._api', lambda cfg, metodo, **kw: chamadas.append(kw))
    callback(client, config_bot, confirmar)
    assert 'Em teste' in chamadas[-1]['text']
    assert callback(client, config_bot, confirmar).status_code == 204
    assert len(chamadas) == 4
    assert db_session.get(UserProfile, uid).telegram_user == '44'
    assert 'ana' in enviar('/conta').json['text']
    assert url(enviar('/renovar')).startswith('https://painel.example/pay/')


def test_administrador_nao_recebe_o_desafio(client, config_bot, data_manager, monkeypatch):
    from unittest.mock import Mock
    api = Mock(return_value=True)
    monkeypatch.setattr('app.blueprints.telegram._api', api)
    data_manager.set_user_profile('22', {'username': 'Ana', 'telegram_user': '44'})
    caminho = '/api/telegram/admin/22'
    entrar(client, '22')
    assert client.post(caminho, json={'acao': 'remover'}).status_code != 200
    entrar(client, '1', 'admin')
    assert client.post(caminho, json={'acao': 'solicitar'}).json == {'success': True}
    assert api.call_args.kwargs['reply_markup']['inline_keyboard'][0][0]['url'].endswith('/account')
    assert not TelegramVinculo.query.first()
    from app.services import telegram_vinculo as tv
    assert client.post(caminho, json={'acao': 'remover', 'telegram_revisao': tv.revisao('22', '44', None)}).json['success']
    assert UserProfile.query.one().telegram_user is None


def test_qr_nao_e_republicado(client, resgate, monkeypatch):
    from app.extensions import cache
    from unittest.mock import Mock
    monkeypatch.setattr(cache, 'get', Mock(side_effect=TimeoutError()))
    resgate()
    primeiro, segundo = [client.post(CLAIM, json={'acao': 'gerar'}).json for _ in range(2)]
    assert primeiro['qr'].startswith('data:image/png;base64,')
    assert primeiro['qr'] != segundo['qr']
    assert client.post(CLAIM + '/status').json['qr'] is None


def test_aba_anterior_nao_cancela_novo_codigo(resgate, client, enviar):
    anterior = resgate().split('vincular_')[1]
    novo = gerar(client)
    resposta = client.post(CLAIM, json={'acao': 'cancelar', 'codigo': anterior})
    assert resposta.status_code == 409 and resposta.json['estado'] == 'substituido'
    assert 'Conta vinculada' in enviar(novo).json['text']


def test_copia_antiga_do_perfil_nao_desfaz_vinculo(resgate, enviar, data_manager):
    inicio = resgate()
    copia = data_manager.get_user_profile('22')
    enviar(inicio)
    data_manager.set_user_profile('22', copia)
    assert 'assinante' in enviar('/conta').json['text']
    assert UserProfile.query.one().telegram_user == '44'


def test_canal_desligado_nao_confirma(client, resgate, enviar, config_file):
    inicio = resgate()
    config_file(TELEGRAM_ENABLED=False)
    assert enviar(inicio).status_code == 204
    assert client.post(CLAIM).status_code == 503
    assert not UserProfile.query.one().telegram_user


@pytest.mark.parametrize('canal', [True, False])
@pytest.mark.parametrize('auto', [True, False])
def test_perfil_pessoal_nao_escreve_telegram(client, config_bot, config_file, data_manager, canal, auto):
    config_file(TELEGRAM_ENABLED=canal, AUTO_BOT_ENABLED=auto)
    entrar(client, '22')
    data_manager.set_user_profile('22', dict(username='ana', telegram_user='44'))
    for valor in ['55', None, '']:
        resposta = client.post('/api/users/account/profile', json=dict(
            name='Ana', phone_number='5511999999999', discord_user_id='123', telegram_user=valor))
        assert resposta.status_code == 200
        p = UserProfile.query.one()
        assert (p.name, p.phone_number, p.discord_user_id, p.telegram_user) == ('Ana', '5511999999999', '123', '44')


def test_administrar_contato_sem_conceder_identidade(client, config_bot, data_manager, db_session, monkeypatch):
    from app.services import telegram_vinculo as tv
    entrar(client, '1', 'admin')
    monkeypatch.setattr('app.extensions.media_server.get_user_by_id', lambda uid: {'username': 'ana'})
    for uid, chat in [('22', '44'), ('23', ' 0055 '), ('24', '55')]:
        db_session.add(UserProfile(media_user_id=uid, username=uid, telegram_user=chat))
    db_session.flush()
    db_session.add_all([TelegramVinculo(media_user_id='22', chat_id='44'),
                        TelegramVinculo(media_user_id='23', chat_id='66')])
    db_session.commit()
    assert tv.inconsistencias() == dict(aprovacoes=0, duplicados=1, divergentes=1, invalidos=0)
    url = '/api/users/profile/22'
    revisao = client.get(url).json['telegram_revisao']
    for chat, status in [('055', 409), ('66', 409), ('-1', 400), ('@nome', 400), ('0', 400), ('9'*17, 400)]:
        assert client.post(url, json=dict(telegram_user=chat, name='outro', telegram_revisao=revisao)).status_code == status
        p = db_session.get(UserProfile, '22')
        assert not p.name and tv.confirmado(p, db_session.get(TelegramVinculo, '22'))
    assert client.post(url, json=dict(telegram_user=' 0077 ', telegram_revisao=revisao)).status_code == 200
    assert client.post(url, json=dict(telegram_user='88', telegram_revisao=revisao)).status_code == 409
    assert client.post('/api/telegram/admin/22', json=dict(acao='remover', telegram_revisao=revisao)).status_code == 409
    assert db_session.get(UserProfile, '22').telegram_user == '77'
    assert not db_session.get(TelegramVinculo, '22')
    assert db_session.get(UserProfile, '23').telegram_user == ' 0055 '
    with pytest.raises(tv.ConflitoTelegram):
        data_manager.set_user_profile('25', dict(username='nova', telegram_user='77'))
    assert not db_session.get(UserProfile, '25')


@pytest.mark.parametrize('operacao', ['editar', 'confirmar', 'revogar'])
def test_disputa_entre_workers(operacao, app, data_manager, config_bot, db_session):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.services import telegram_vinculo as tv
    codigos = {}
    for uid in ['22', '23']:
        data_manager.set_user_profile(uid, dict(username=uid))
        codigos[uid] = tv.solicitar(config_bot, uid)[1]
    barreira = Barrier(2)

    def executar(uid):
        with app.app_context():
            barreira.wait(timeout=5)
            if operacao == 'editar':
                try:
                    data_manager.set_user_profile(uid, dict(telegram_user='77'))
                    return 'ok'
                except tv.ConflitoTelegram:
                    return 'conflito'
            if operacao == 'revogar' and uid == '23':
                v = db_session.get(TelegramVinculo, '22')
                try:
                    return tv.desvincular('22', dict(telegram_revisao=tv.revisao('22', None, v),
                                                     telegram_versao=tv.referencia(v)))
                except tv.ConflitoTelegram:
                    return 'desatualizado'
            return tv.confirmar(config_bot, codigos[uid], '77')[0]

    with ThreadPoolExecutor(max_workers=2) as executor:
        resultados = list(executor.map(executar, codigos))
    db_session.expire_all()
    if operacao == 'revogar':
        atual = db_session.get(TelegramVinculo, '22')
        if 'desatualizado' in resultados:
            assert atual.chat_id == db_session.get(UserProfile, '22').telegram_user == '77'
        else:
            assert not atual and not UserProfile.query.filter_by(telegram_user='77').count()
    else:
        assert UserProfile.query.filter_by(telegram_user='77').count() == 1
        assert resultados.count('conflito') == 1


def test_falha_de_persistencia_nao_confirma(config_bot, resgate, monkeypatch):
    from app.extensions import db
    from app.services import telegram_vinculo as tv
    from sqlalchemy.exc import SQLAlchemyError
    from unittest.mock import Mock
    codigo = resgate().split('vincular_')[1]
    with monkeypatch.context() as m:
        m.setattr(db.session, 'commit', Mock(side_effect=SQLAlchemyError()))
        m.setattr(tv.audit, 'registar', Mock())
        assert tv.confirmar(config_bot, codigo, '44') == ('falha', None)
    assert not UserProfile.query.one().telegram_user
    assert TelegramVinculo.query.one().desafio


def test_aprovacao_sem_entrega_e_reenvio(client, resgate, monkeypatch, db_session):
    from app.services import telegram_vinculo as tv
    inicio = resgate(telegram_id='44')
    codigo = inicio.split('vincular_')[1]
    chamadas = []
    monkeypatch.setattr(tv, 'procurar_chat', lambda *args: tv.Resultado(chat_id='44'))
    monkeypatch.setattr('app.blueprints.telegram._api', lambda *a, **kw: chamadas.append(kw))
    status = client.post(CLAIM + '/status', json={'acao': 'verificar', 'codigo': codigo}).json
    assert status['estado'] == 'aprovar' and status['falha_envio']
    assert status['verificar_fila'] and not status['link'] and codigo not in str(status)
    v = TelegramVinculo.query.one()
    validade, anterior = v.validade, v.aprovacao
    pedido = dict(acao='reenviar', versao=status['versao'])
    client.post(CLAIM, json=pedido)
    assert len(chamadas) == 1
    v.enviada_em -= timedelta(seconds=61)
    db_session.commit()
    for _ in range(2):
        assert client.post(CLAIM, json=pedido).json['estado'] == 'aprovar'
    assert len(chamadas) == 2 and v.aprovacao != anterior and v.validade == validade


@pytest.mark.parametrize('url,estado', [('https://externo.example/privado', 'Webhook externo'),
                                         ('', 'Fila congestionada'),
                                         ('https://painel.example/api/telegram/webhook', 'Conectado')])
def test_diagnostico_administrativo(client, config_bot, monkeypatch, url, estado):
    from app.extensions import limiter
    limiter.reset()
    chamadas = []

    def api(cfg, metodo, **dados):
        chamadas.append(metodo)
        return dict(username='TesteBot', url=url, pending_update_count=100, allowed_updates=['message'],
                    last_error_message='segredo: ' + cfg['TELEGRAM_BOT_TOKEN'])

    monkeypatch.setattr('app.blueprints.telegram._api', api)
    caminho = '/api/telegram/diagnostico'
    entrar(client, '22')
    assert client.post(caminho).status_code != 200 and not chamadas
    entrar(client, '1', 'admin')
    client.get('/settings')
    assert not chamadas
    resultado = client.post(caminho)
    assert chamadas == ['getMe', 'getWebhookInfo'] and resultado.json['bot'] == estado
    assert resultado.json['reconectar'] == (estado == 'Conectado')
    assert resultado.json['api'] == 'Operacional' and resultado.json['aprovacoes'] == 0
    if estado == 'Conectado':
        assert resultado.json['webhook'] == 'Requer reconexão'
        assert resultado.json['callbacks'] == 'Desabilitado'
        assert resultado.json['vinculo'] == 'Somente sem aprovação'
    else:
        assert resultado.json['vinculo'] == 'Indisponível'
    assert 'https://' not in resultado.text and config_bot['TELEGRAM_BOT_TOKEN'] not in resultado.text


@pytest.mark.parametrize('caso', ['recusado', 'expirado', 'substituido', 'fila', 'fila_aceita', 'antigo'])
def test_decisao_do_chat_original(client, config_bot, resgate, enviar, db_session, monkeypatch, caso):
    from app.services import telegram_vinculo as tv
    from telebot.types import Update
    inicio = resgate(telegram_id='44')
    codigo = inicio.split('vincular_')[1]
    botoes = enviar(inicio).json['reply_markup']['inline_keyboard']
    decisao = botoes[1][0]['callback_data']
    assert len(decisao.encode()) <= 64 and codigo not in decisao
    assert '/confirmar_' not in str(botoes)
    v = TelegramVinculo.query.one()
    if caso == 'antigo':
        v.aprovacao = v.enviada_em = None
        db_session.commit()
        assert 'Conta vinculada' in enviar('/confirmar_' + codigo).json['text']
        return
    if caso == 'expirado':
        v.validade = agora_utc() - timedelta(seconds=1)
        db_session.commit()
    if caso == 'substituido':
        gerar(client)
    chamadas = []

    def api(cfg, metodo, **kwargs):
        chamadas.append((metodo, kwargs))
        return {'username': 'Bot', 'url': ''}

    monkeypatch.setattr('app.blueprints.telegram._api', api)
    if caso in ('fila', 'fila_aceita'):
        if caso == 'fila_aceita':
            decisao = botoes[0][0]['callback_data']
        update = Update.de_json(dict(update_id=2, callback_query={
            'id': '543', 'chat_instance': 'foo', 'from': {'id': 44, 'first_name': 'A', 'is_bot': False},
            'message': {'chat': {'id': 44, 'type': 'private'}, 'message_id': 12, 'date': 123},
            'data': decisao}))
        monkeypatch.setattr(tv._Leitor, 'get_updates', lambda *args, **kw: [update])
        client.post(CLAIM + '/status', json=dict(acao='verificar', codigo=codigo))
    else:
        callback(client, config_bot, decisao)
    callback(client, config_bot, botoes[0][0]['callback_data'])
    assert [m for m, _ in chamadas].count('answerCallbackQuery') == 2
    if caso == 'fila_aceita':
        assert UserProfile.query.one().telegram_user == '44'
        assert 'já foi confirmado' in chamadas[-1][1]['text']
        assert [m for m, _ in chamadas].count('sendMessage') == 1
        return
    assert not UserProfile.query.one().telegram_user
    estado = client.post(CLAIM + '/status').json['estado']
    if caso in ('recusado', 'fila'):
        assert estado == 'recusado' and not v.desafio
        assert chamadas[1][0] == 'editMessageText' and 'recusada' in chamadas[1][1]['text']
        assert 'já foi recusada' in chamadas[-1][1]['text']
        callback(client, config_bot, decisao)
        assert chamadas[-1][0] == 'answerCallbackQuery' and 'já foi recusada' in chamadas[-1][1]['text']
        assert [m for m, _ in chamadas].count('editMessageText') == 1
        assert gerar(client) != inicio
    else:
        assert estado == ('pendente' if caso == 'substituido' else 'expirado')
        aviso = 'mais recente' if caso == 'substituido' else 'expirou'
        assert all(aviso in kw['text'] for m, kw in chamadas if m == 'answerCallbackQuery')
        assert all(m in ('answerCallbackQuery', 'editMessageReplyMarkup') for m, _ in chamadas)


@pytest.mark.parametrize('minutos,teste,status', [
    (None, False, '🟢 Status: Permanente'), (14400, False, '🟢 Status: Ativa'),
    (600, False, '🟡 Status: Próxima do vencimento'), (-1, False, '🔴 Status: Expirada'),
    (61, True, '🔵 Status: Em teste'), (1, True, '🔵 Status: Em teste'), (None, True, '⛔ Status: Suspensa')])
def test_mensagem_da_assinatura(config_bot, resgate, db_session, minutos, teste, status, monkeypatch):
    from app.services.telegram_autoatendimento import resposta_do_vinculo
    resgate()
    perfil = UserProfile.query.one()
    if minutos is not None:
        setattr(perfil, 'trial_end_date' if teste else 'expiration_date',
                (agora_utc() + timedelta(minutes=minutos)).isoformat())
    elif teste:
        monkeypatch.setattr('app.extensions.data_manager.get_blocked_user', lambda uid: True)
    db_session.commit()
    texto, _ = resposta_do_vinculo(config_bot, 'vinculado', perfil)
    assert status in texto and 'Sem limite' in texto
    if minutos is None:
        assert 'Vencimento:' not in texto and 'Tempo restante:' not in texto
    elif minutos <= 0:
        assert '0 minutos' in texto
    elif teste:
        assert ('1 hora e 1 minuto' if minutos == 61 else '1 minuto') in texto
    config_bot.update(AUTO_BOT_MESSAGES={'vinculado': 'Olá, {usuario} · {telas}'}, AUTO_BOT_ENABLED=False)
    assert resposta_do_vinculo(config_bot, 'vinculado', perfil) == ('Olá, assinante · Sem limite', {'remove_keyboard': True})


@pytest.mark.parametrize('webhook', [True, False])
@pytest.mark.parametrize('filtro,aceita', [
    (['message'], False), (['callback_query'], False),
    ([], True), (None, True), (['message', 'callback_query'], True)])
def test_transporte_do_convite(resgate, client, monkeypatch, webhook, filtro, aceita):
    inicio = resgate(telegram_id='44')
    original = TelegramVinculo.query.one().desafio
    chamadas = []

    def api(config, metodo, **kwargs):
        chamadas.append(metodo)
        info = dict(username='Bot', url='https://painel.example/api/telegram/webhook' if webhook else '')
        if filtro is not None:
            info['allowed_updates'] = filtro
        return info

    monkeypatch.setattr('app.blueprints.telegram._api', api)
    resposta = client.post(CLAIM, json=dict(acao='gerar'))
    assert resposta.status_code == (200 if aceita else 409)
    assert resposta.json['estado'] == ('pendente' if aceita else 'incompativel')
    assert bool(resposta.json['link']) == aceita
    assert (TelegramVinculo.query.one().desafio != original) == aceita
    assert inicio not in resposta.text
    assert chamadas == ['getWebhookInfo']


def test_webhook_sem_url_nao_comprova_fila(client, resgate, monkeypatch):
    resgate()
    monkeypatch.setattr('app.blueprints.telegram._api', lambda *a, **kw: {})
    assert client.post(CLAIM, json=dict(acao='gerar')).status_code == 503


def test_fila_cheia_preserva_desafio(client, resgate, monkeypatch):
    resgate()
    anterior = TelegramVinculo.query.one().desafio
    monkeypatch.setattr('app.blueprints.telegram._api', lambda *a, **kw: dict(url='', pending_update_count=100))
    resposta = client.post(CLAIM, json=dict(acao='gerar'))
    assert resposta.status_code == 503 and resposta.json['estado'] == 'fila'
    assert TelegramVinculo.query.one().desafio == anterior


def test_webhook_antigo_permite_vinculo_simples(client, resgate, monkeypatch):
    resgate()
    monkeypatch.setattr('app.blueprints.telegram._api', lambda *a, **kw: dict(
        url='https://painel.example/api/telegram/webhook', allowed_updates=['message']))
    assert gerar(client).startswith('/start vincular_')


def test_conectar_sem_menu(client, config_bot, config_file, monkeypatch, enviar):
    from unittest.mock import Mock
    from app.extensions import limiter
    limiter.reset()
    entrar(client, '1', 'admin')
    config_file(AUTO_BOT_ENABLED=False, AUTO_BOT_SUPPORT='', AUTO_BOT_LIBRARIES='')
    api = Mock(side_effect=[dict(username='TesteBot'), dict(url=''), True])
    monkeypatch.setattr('app.blueprints.telegram._api', api)
    assert client.post('/api/telegram/conectar').json['success']
    assert api.call_args.kwargs['allowed_updates'] == ['message', 'callback_query']
    assert api.call_args.kwargs['secret_token'] == segredo(config_bot)
    assert enviar('/conta').status_code == enviar('/renovar').status_code == 204
    for url in ('http://teste.example', 'https://localhost', 'https://127.0.0.1', 'https://teste.example:4430'):
        config_file(APP_BASE_URL=url)
        assert client.post('/api/telegram/conectar').status_code == 400
    config_file(APP_BASE_URL='https://painel.example', TELEGRAM_BOT_TOKEN='invalido')
    assert client.post('/api/telegram/conectar').status_code == 400
    assert api.call_count == 3


def test_retomada_explicita_e_operacoes_condicionais(client, resgate, enviar):
    resgate(telegram_id='44')
    status = CLAIM + '/status'
    a = client.post(status, json=dict(acao='retomar')).json['versao']
    comando = gerar(client)
    enviar(comando)
    b = client.post(status, json=dict(acao='retomar')).json
    assert b['estado'] == 'aprovar' and b['versao'] != a
    assert 'versao' not in client.post(status).json
    for acao in ('status', 'verificar'):
        legado = client.post(status, json=dict(acao=acao))
        assert legado.status_code == 409 and 'versao' not in legado.json
    for acao in ('acompanhar', 'cancelar', 'reenviar'):
        for versao in (None, a, ''):
            r = client.post(status if acao == 'acompanhar' else CLAIM, json=dict(acao=acao, versao=versao))
            assert r.status_code == 409 and r.json['estado'] == 'substituido'
            assert 'versao' not in r.json
    atual = client.post(status, json=dict(acao='acompanhar', versao=b['versao'])).json
    assert atual['estado'] == 'aprovar' and atual['versao'] == b['versao']


def test_remocao_pessoal_nao_alcanca_novo_chat(client, resgate, enviar):
    enviar(resgate())
    entrar(client, '22')
    url = '/api/telegram/desvincular'
    antigo = formulario(client)
    assert client.post(url, json=antigo).json['success']
    r = client.post('/api/telegram/vincular', json=dict(acao='gerar'))
    enviar('/start ' + r.json['link'].split('?start=')[1], chat=55)
    for dados in ({}, antigo, {'telegram_revisao': None}):
        r = client.post(url, json=dados)
        assert r.status_code == 409 and r.json['estado'] == 'vinculado'
        assert r.json['telegram_revisao'] != antigo['telegram_revisao']
        assert UserProfile.query.one().telegram_user == TelegramVinculo.query.one().chat_id == '55'


def test_admin_nao_assume_revisao(client, config_bot, data_manager, monkeypatch):
    entrar(client, '1', 'admin')
    monkeypatch.setattr('app.extensions.media_server.get_user_by_id', lambda uid: {'username': 'ana'})
    data_manager.set_user_profile('22', dict(username='ana', telegram_user='44'))
    for url,dados in [('/api/users/profile/22', dict(telegram_user='77')),
                      ('/api/telegram/admin/22', dict(acao='remover'))]:
        assert client.post(url, json=dados).status_code == 409
        assert UserProfile.query.one().telegram_user == '44'
