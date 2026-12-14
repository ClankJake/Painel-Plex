"""Boletim semanal com serviços de mídia e entregas simulados."""
import base64
import json
from datetime import datetime, timezone
from io import BytesIO
from unittest.mock import MagicMock, Mock

import pytest
from PIL import Image

from app import extensions, scheduler
from app.models import UserProfile, BlockedUser
from app.services import boletim, boletim_envio
from app.services.notifier_manager import NotifierManager
from tests.test_jellyfin_estatisticas import _fonte as jellyfin, _item
from tests.test_plex_estatisticas import _fonte as plex
from tests.test_users_api_authorization import _autenticar, _criar_perfil

AGORA = datetime(2026, 9, 4, 18, tzinfo=timezone.utc)
FIM = int(AGORA.timestamp())
INICIO = FIM - 7 * 86400
API = '/api/system/settings'
TOKEN = 'a' * 64
SELECAO = dict(WEEKLY_LIBRARIES=TOKEN, WEEKLY_MIN_VIEWERS=2)


@pytest.fixture()
def biblioteca(monkeypatch):
    monkeypatch.setattr(boletim, 'bibliotecas_disponiveis', lambda config: {TOKEN: ('9', 'Filmes')})


def aceite(provedor='evolution'):
    resultado = Mock(status_code=200)
    resultado.json.return_value = {
        'evolution': {'key': {'id': 'abc'}, 'status': 'PENDING'},
        'waha': {'id': 'true_abc', 'ack': 1},
        'gowa': {'code': 'SUCCESS', 'results': {'message_id': 'abc'}},
    }[provedor]
    return resultado


def test_janela_ordenacao_e_agrupamento():
    episodio = dict(media_type='episode', grandparent_title='Série', grandparent_rating_key='20')
    filme = dict(media_type='movie', title='Filme', rating_key='10')
    recentes = [
        dict(filme, added_at=INICIO),
        dict(episodio, added_at=INICIO+2),
        dict(episodio, added_at=FIM-1),
        dict(filme, rating_key='80', title='Antigo', added_at=INICIO-1),
        dict(filme, rating_key='90', title='Futuro', added_at=FIM),
        dict(filme, added_at='inválido'),
        dict(media_type='track', title='Música', added_at=FIM-1),
    ]
    assert [o.titulo for o in boletim._selecionar(recentes, INICIO, FIM)] == ['Série', 'Filme']
    historico = [
        dict(filme, date=FIM-1, user_id=1),
        dict(filme, date=FIM-2, user_id=2),
        dict(filme, date=INICIO-1, user_id=1),
        dict(episodio, date=INICIO, user_id='1', rating_key='21'),
        dict(episodio, date=INICIO+1, user_id=1, rating_key='22'),
    ]
    ranking = boletim._selecionar(historico, INICIO, FIM, {'1', '2'}, minimo=2)
    assert [(o.titulo, o.reproducoes) for o in ranking] == [('Filme', 2)]


def test_privacidade_e_assinantes(data_manager, db_session):
    for i, campos in enumerate([{}, dict(status='inactive'), dict(hide_from_leaderboard=True),
                                dict(media_server_type='jellyfin'), dict(trial_end_date='2026-09-05'),
                                dict(trial_end_date='2026-01-01', expiration_date='2027-01-01'), {}], 1):
        db_session.add(UserProfile(media_user_id=str(i), username=f'conta{i}', **campos))
    db_session.flush()
    db_session.add(BlockedUser(media_user_id='7', username='conta7'))
    db_session.commit()
    assert data_manager.assinantes_do_boletim('plex', config={}, agora=AGORA) == {'1', '6'}


@pytest.mark.parametrize('servidor', ['plex', 'jellyfin'])
def test_fontes_e_mosaico(servidor, app_context, monkeypatch, biblioteca):
    if servidor == 'plex':
        fonte, _ = plex(recentes=[dict(type='episode', librarySectionID='9', grandparentTitle='Marés', ratingKey='11',
                                       grandparentRatingKey='10', addedAt=INICIO+5)],
                        itens={'10': dict(summary='O oceano.', thumb='/library/metadata/10/thumb/1')})
    else:
        fonte, _ = jellyfin(itens=[_item('11', Type='Episode', SeriesName='Marés', SeriesId='10'),
                                   _item('10', Name='Marés', Overview='O oceano.', DateCreated='2020-01-01T00:00:00Z')])
    estatisticas = Mock(api_client=fonte)
    estatisticas.data_manager.assinantes_do_boletim.return_value = set()
    item = boletim._obra(fonte.get_recently_added()['recently_added'][0])
    assert item.chave == '10' and fonte.get_metadata(item.chave)['summary'] == 'O oceano.'
    original = BytesIO()
    Image.new('RGB', (40, 80), 'red').save(original, 'PNG')
    resposta = MagicMock(status_code=200)
    resposta.iter_content.return_value = [original.getvalue()]
    obter = MagicMock()
    obter.return_value.__enter__.return_value = resposta
    monkeypatch.setattr('app.blueprints.image.build_final_url', lambda *args: ('https://midia.test', {}))
    monkeypatch.setattr(boletim.requests, 'get', obter)
    jpg, legenda = boletim.gerar_boletim(estatisticas, dict(SELECAO, MEDIA_SERVER_TYPE=servidor), AGORA)
    assert 'Marés' in legenda and 'assinantes' not in legenda
    with Image.open(BytesIO(jpg)) as card:
        assert card.format == 'JPEG' and card.width == 1080
        assert card.getpixel((540, 300))[0] > 230
    assert obter.call_args.kwargs['allow_redirects'] is False


def test_falha_parcial_sem_capa_e_sem_identificar_assinante(biblioteca):
    stats = Mock()
    stats.api_client.get_recently_added.side_effect = TimeoutError
    stats.data_manager.assinantes_do_boletim.return_value = {'AB-CD', 'efgh'}
    stats.api_client.filtro_bibliotecas_boletim.return_value = lambda item: True
    stats.api_client.get_history.return_value = dict(data=[
        dict(user_id=uid, user='Nome privado', title='Coração', media_type='movie',
             date=INICIO, thumb='https://externo.test/capa') for uid in ('abcd', 'EF-GH')
    ])
    jpg, legenda = boletim.gerar_boletim(stats, dict(SELECAO, MEDIA_SERVER_TYPE='jellyfin'), AGORA)
    assert jpg.startswith(b'\xff\xd8') and 'Coração' in legenda and 'Nome privado' not in legenda
    stats.api_client.get_history.return_value = {'data': []}
    assert boletim.gerar_boletim(stats, SELECAO, AGORA) is None


@pytest.mark.parametrize('provedor', ['waha', 'gowa', 'evolution'])
def test_entregas_independentes_e_jid_preservado(monkeypatch, provedor, caplog, db_session):
    config = dict(TELEGRAM_ENABLED=True, TELEGRAM_BOT_TOKEN='segredo', WEEKLY_TELEGRAM_CHATS='-100, @canal, -100',
                  WEEKLY_DISCORD=True, DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.test',
                  WEEKLY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://webhook.test',
                  WEBHOOK_AUTHORIZATION_HEADER='X-Token: segredo',
                  WHATSAPP_ENABLED=True, WHATSAPP_PROVIDER=provedor, WHATSAPP_INSTANCE='conta',
                  WHATSAPP_API_URL='https://api.test', WEEKLY_WHATSAPP_GROUPS='12-34@g.us')
    notificador = NotifierManager()
    bot = Mock()
    bot.send_photo.side_effect = [TimeoutError('segredo'), True]
    monkeypatch.setattr(notificador, '_get_bot', lambda config: bot)
    post = Mock(side_effect=[aceite(provedor), Mock(status_code=204), Mock(status_code=204)])
    monkeypatch.setattr(boletim_envio.requests, 'post', post)
    assert boletim_envio.enviar_boletim(notificador, config, b'jpeg', 'Legenda') == 4
    assert bot.send_photo.call_count == 2 and bot.send_photo.call_args.kwargs['photo'].read() == b'jpeg'
    assert 'Telegram, destino 1 de 2 sem confirmação (tempo de resposta esgotado)' in caplog.text
    assert 'segredo' not in caplog.text and '@canal' not in caplog.text
    whats, discord, webhook = [chamada.kwargs for chamada in post.call_args_list]
    assert all(not chamada.kwargs['allow_redirects'] for chamada in post.call_args_list)
    if provedor == 'gowa':
        assert whats['data']['phone'] == '12-34@g.us' and whats['files']['image'][1] == b'jpeg'
        assert whats['headers']['X-Device-Id'] == 'conta' and 'Content-Type' not in whats['headers']
    elif provedor == 'waha':
        assert whats['json']['chatId'] == '12-34@g.us'
        assert base64.b64decode(whats['json']['file']['data']) == b'jpeg'
    else:
        assert whats['json']['number'] == '12-34@g.us'
        assert base64.b64decode(whats['json']['media']) == b'jpeg'
    assert discord['files']['files[0]'][1] == b'jpeg'
    assert json.loads(discord['data']['payload_json'])['allowed_mentions'] == {'parse': []}
    assert webhook['headers']['X-Token'] == 'segredo'
    assert base64.b64decode(webhook['json']['image_base64']) == b'jpeg'


def test_configuracao_reagenda_previa_e_desligamento(client, config_file, db_session, monkeypatch, biblioteca):
    from app.blueprints.api import system
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', WEBHOOK_ENABLED=True, WEBHOOK_URL='https://webhook.test')
    agenda = Mock()
    monkeypatch.setattr(system, 'scheduler', agenda)
    gerar = Mock(return_value=(b'jpeg', 'Legenda'))
    enviar = Mock()
    monkeypatch.setattr(boletim, 'gerar_boletim', gerar)
    monkeypatch.setattr(boletim_envio, 'enviar_boletim', enviar)
    monkeypatch.setattr(scheduler, '_app', client.application)
    _autenticar(client, 1, 'admin')
    scheduler.weekly_digest_job()
    gerar.assert_not_called()
    for invalido in [dict(WEEKLY_TIME='24:00'), dict(WEEKLY_ENABLED='false'), dict(WEEKLY_ENABLED=True),
                     dict(WEEKLY_WHATSAPP_GROUPS='123'), dict(WEEKLY_TELEGRAM_CHATS='123')]:
        assert client.post(API, json=invalido).status_code == 400
    dados = dict(SELECAO, WEEKLY_ENABLED=True, WEEKLY_WEBHOOK=True, WEEKLY_TIME='19:20')
    assert client.post(API, json=dados).status_code == 200
    job = agenda.add_job.call_args.kwargs
    assert job['id'] == 'weekly_digest_job'
    proxima = job['trigger'].get_next_fire_time(None, AGORA)
    assert proxima.weekday() == 4 and (proxima.hour, proxima.minute) == (19, 20)
    previa = client.get(API + '/boletim.jpg')
    assert previa.mimetype == 'image/jpeg' and previa.data == b'jpeg' and previa.cache_control.no_store
    enviar.assert_not_called()
    job['func']()
    enviar.assert_called_once_with(extensions.notifier_manager, gerar.call_args.args[1], b'jpeg', 'Legenda',
                                   log=gerar.call_args.kwargs['log'], agora=gerar.call_args.args[2])
    assert client.post(API, json={'WEEKLY_ENABLED': False}).status_code == 200
    agenda.remove_job.assert_called_once_with('weekly_digest_job')


def test_previa_restrita_ao_admin(client, config_file, db_session):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1')
    _criar_perfil(2)
    _autenticar(client, 2, 'user')
    assert client.get(API + '/boletim.jpg').status_code == 403


def test_sexta_a_noite_no_fuso_do_painel():
    agenda = Mock()
    scheduler.agendar_boletim(agenda, {'WEEKLY_ENABLED': True}, 'America/Sao_Paulo')
    job = agenda.add_job.call_args.kwargs
    assert job['max_instances'] == 1 and job['coalesce']
    assert job['trigger'].get_next_fire_time(None, AGORA) == AGORA.replace(hour=21)


def test_destinos_desligados_nao_usam_contatos_administrativos():
    config = dict(TELEGRAM_ENABLED=True, TELEGRAM_BOT_TOKEN='token', TELEGRAM_CHAT_ID='-100',
                  WEEKLY_DISCORD=True, DISCORD_ENABLED=False, DISCORD_WEBHOOK_URL='https://discord.test',
                  WHATSAPP_ENABLED=False, WEEKLY_WHATSAPP_GROUPS='123@newsletter',
                  WEBHOOK_ENABLED=True, WEBHOOK_URL='https://webhook.test')
    assert not list(boletim_envio.destinos(config))


def test_textos_longos_cabem_no_mosaico():
    from app.services.boletim_card import _fonte, _linhas
    fonte = _fonte(26, True)
    for titulo in ('Uma história muito longa ' * 5, 'A' * 120):
        texto = _linhas(titulo, fonte, 324, 2)
        assert texto.endswith('…') and len(texto.splitlines()) == 2
        assert all(fonte.getlength(linha) <= 324 for linha in texto.splitlines())


@pytest.fixture()
def whatsapp_admin(client, config_file, db_session):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', WHATSAPP_ENABLED=True,
                WHATSAPP_API_URL='https://whatsapp.test', WHATSAPP_INSTANCE='sessao',
                WHATSAPP_API_KEY='segredo', WHATSAPP_PROVIDER='evolution',
                WEEKLY_LIBRARIES=TOKEN, WEEKLY_WHATSAPP_GROUPS='123@g.us', WEEKLY_WHATSAPP_PRIVATE=True)
    _autenticar(client, 1, 'admin')
    return client


@pytest.mark.parametrize('provedor,corpo,caminho,chave', [
    ('evolution', [{'id': '123@g.us', 'subject': 'Time', 'participants': ['oculto']},
                   {'id': '456@s.whatsapp.net', 'subject': 'Contato'}],
     '/group/fetchAllGroups/sessao', 'apikey'),
    ('gowa', {'results': {'data': [{'jid': '123@g.us', 'name': 'Time'}, {'JID': '123@g.us', 'Name': 'Time'}]}},
     '/user/my/groups', 'Authorization'),
    ('waha', [{'id': {'_serialized': '123@g.us'}, 'name': 'Time'}], '/api/sessao/groups', 'X-Api-Key'),
    ('waha', {'123@g.us': {'subject': 'Time'}}, '/api/sessao/groups', 'X-Api-Key'),
])
def test_listar_grupos_sem_expor_membros(whatsapp_admin, config_file, monkeypatch, provedor, corpo, caminho, chave):
    config_file(WHATSAPP_PROVIDER=provedor)
    resposta = Mock(status_code=200)
    resposta.json.return_value = corpo
    consulta = Mock(return_value=resposta)
    monkeypatch.setattr('requests.get', consulta)
    retorno = whatsapp_admin.get(API + '/boletim/grupos')
    assert retorno.get_json() == dict(success=True, grupos=[dict(id='123@g.us', nome='Time')])
    assert retorno.cache_control.no_store
    assert consulta.call_args.args == ('https://whatsapp.test' + caminho,)
    opcoes = consulta.call_args.kwargs
    assert not opcoes['allow_redirects'] and opcoes['headers'][chave].endswith('segredo')
    if provedor == 'gowa':
        assert opcoes['headers']['X-Device-Id'] == 'sessao'


def test_canal_inativo_ou_api_indisponivel(whatsapp_admin, config_file, monkeypatch, caplog):
    consulta = Mock(side_effect=TimeoutError('segredo'))
    monkeypatch.setattr('requests.get', consulta)
    retorno = whatsapp_admin.get(API + '/boletim/grupos')
    assert retorno.status_code == 502 and b'segredo' not in retorno.data
    assert 'Falha ao listar grupos do WhatsApp' in caplog.text and 'segredo' not in caplog.text
    config_file(WHATSAPP_ENABLED=False)
    assert whatsapp_admin.get(API + '/boletim/grupos').status_code == 400
    assert whatsapp_admin.post(API + '/boletim/teste', json={'telefone': '11999999999'}).status_code == 400
    consulta.assert_called_once()


def test_envio_teste_so_para_numero_informado(whatsapp_admin, monkeypatch, caplog):
    caplog.set_level('INFO')
    gerar = Mock(return_value=(b'jpeg', 'Resumo'))
    monkeypatch.setattr(boletim, 'gerar_boletim', gerar)
    post = Mock(return_value=aceite())
    monkeypatch.setattr('requests.post', post)
    rota = API + '/boletim/teste'
    assert whatsapp_admin.post(rota, json={'telefone': '1234567890@g.us'}).status_code == 400
    gerar.assert_not_called()
    assert whatsapp_admin.post(rota, json={'telefone': '(11) 99999-9999'}).status_code == 200
    post.assert_called_once()
    assert post.call_args.kwargs['json']['number'] == '5511999999999'
    assert post.call_args.kwargs['json']['caption'] == '[TESTE] Resumo'
    assert 'Teste aceito pelo provedor de WhatsApp' in caplog.text and '11999999999' not in caplog.text


def test_grupos_e_teste_restritos_ao_admin(client, config_file, db_session):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1')
    _criar_perfil(2)
    _autenticar(client, 2, 'user')
    assert client.get(API + '/boletim/grupos').status_code == 403
    assert client.post(API + '/boletim/teste', json={'telefone': '11999999999'}).status_code == 403


@pytest.mark.parametrize('provedor,sufixo', [('evolution', ''), ('gowa', '@s.whatsapp.net'), ('waha', '@c.us')])
def test_privado_opcional_sem_duplicar_telefones(db_session, monkeypatch, provedor, sufixo):
    for i, campos in enumerate([{}, dict(status='inactive'), dict(trial_end_date='2026-01-01'),
                                dict(media_server_type='jellyfin'), {}, {}, {}], 1):
        db_session.add(UserProfile(media_user_id=str(i), username=f'conta{i}', phone_number=f'1199999999{i}', **campos))
    db_session.add(UserProfile(media_user_id='8', username='outra', phone_number='+55 (11) 99999-9996'))
    db_session.flush()
    db_session.add(BlockedUser(media_user_id='5', username='conta5'))
    db_session.commit()
    config = dict(ADMIN_USER_ID='1', WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://whatsapp.test',
                  WHATSAPP_PROVIDER=provedor, WHATSAPP_INSTANCE='conta', WEEKLY_ENABLED=True, WEEKLY_LIBRARIES=TOKEN,
                  WEEKLY_WHATSAPP_GROUPS='123@g.us', BULK_SEND_INTERVAL_SECONDS=0.4)
    notificador = NotifierManager()
    pausa = Mock()
    monkeypatch.setattr(notificador, '_sleep', pausa)
    post = Mock(return_value=aceite(provedor))
    monkeypatch.setattr('requests.post', post)
    assert boletim_envio.enviar_boletim(notificador, config, b'jpeg', 'Resumo') == 1
    post.reset_mock()
    config.update(WEEKLY_WHATSAPP_PRIVATE=True, WEEKLY_WHATSAPP_GROUPS='')
    assert boletim_envio.validar(config) is None
    assert boletim_envio.enviar_boletim(notificador, config, b'jpeg', 'Resumo') == 2
    pausa.assert_called_once_with(0.4)
    chave = {'gowa': 'phone', 'waha': 'chatId', 'evolution': 'number'}[provedor]
    destinos = [c.kwargs['data' if provedor == 'gowa' else 'json'][chave] for c in post.call_args_list]
    assert destinos == ['5511999999996' + sufixo, '5511999999997' + sufixo]


def test_dez_titulos_por_secao_e_apenas_tres_posters(monkeypatch, biblioteca):
    stats = Mock()
    stats.data_manager.assinantes_do_boletim.return_value = {'1', '2'}
    stats.api_client.get_recently_added.return_value = {'recently_added': [
        dict(section_id=9, media_type='movie', title=f'Novo {i}', rating_key=str(i), added_at=FIM-i)
        for i in range(12, 0, -1)
    ]}
    stats.api_client.get_history.return_value = {'data': [
        dict(media_type='episode', grandparent_title=f'Série {i}', grandparent_rating_key=str(100+i),
             section_id=9, user_id=uid, date=FIM-i)
        for i in range(1, 13) for uid in (1, 2)
    ]}
    stats.api_client.get_metadata.return_value = dict(summary='Sinopse', thumb='/library/metadata/1/thumb')
    poster = Mock()
    renderizar = Mock(return_value=b'jpeg')
    monkeypatch.setattr(boletim, '_poster', poster)
    monkeypatch.setattr(boletim, 'renderizar', renderizar)
    _, legenda = boletim.gerar_boletim(stats, SELECAO, AGORA)
    _, novidades, populares = legenda.split('\n\n')
    assert novidades.splitlines() == ['Novidades da Semana'] + [f'• Novo {i}' for i in range(1, 11)]
    assert populares.splitlines() == ['Os mais assistidos pelos assinantes'] + [f'• Série {i}' for i in range(1, 11)]
    assert [[obra.titulo for obra in obras] for _, obras in renderizar.call_args.args[2]] == [
        ['Novo 1', 'Novo 2', 'Novo 3'], ['Série 1', 'Série 2', 'Série 3']]
    assert stats.api_client.get_metadata.call_count == poster.call_count == 6


def test_legendas_por_canal_preservam_as_duas_listas_e_o_teste(monkeypatch, db_session):
    config = dict(TELEGRAM_ENABLED=True, TELEGRAM_BOT_TOKEN='token', WEEKLY_TELEGRAM_CHATS='-100',
                  WEEKLY_DISCORD=True, DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL='https://discord.test',
                  WEEKLY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://webhook.test',
                  WHATSAPP_ENABLED=True, WHATSAPP_INSTANCE='conta', WHATSAPP_API_URL='https://api.test',
                  WEEKLY_WHATSAPP_GROUPS='123@g.us')
    titulos = ['• Curta'] + [f'• Obra {i:02} ' + '🎬 Ação ' * 30 for i in range(1, 20)]
    legenda = ('Painel • 04/09/2026\n\nNovidades da Semana\n' + '\n'.join(titulos[:10])
               + '\n\nOs mais assistidos pelos assinantes\n' + '\n'.join(titulos[10:]))
    notificador = NotifierManager()
    bot = Mock()
    monkeypatch.setattr(notificador, '_get_bot', lambda config: bot)
    post = Mock(return_value=aceite())
    monkeypatch.setattr('requests.post', post)
    assert boletim_envio.enviar_boletim(notificador, config, b'jpeg', legenda) == 4
    boletim_envio.enviar_teste(notificador, config, '5511999999999', b'jpeg', legenda)
    whats, discord, webhook, teste = [chamada.kwargs for chamada in post.call_args_list]
    curta = whats['json']['caption']
    longa = webhook['json']['content']
    assert bot.send_photo.call_args.kwargs['caption'] == curta
    assert json.loads(discord['data']['payload_json'])['content'] == longa
    assert len(longa) > len(curta)
    assert teste['json']['caption'].startswith('[TESTE] ')
    for texto, limite in [(curta, 1024), (longa, 2000), (teste['json']['caption'], 1024)]:
        assert len(texto.encode('utf-16-le')) // 2 <= limite
        _, novidades, populares = texto.split('\n\n')
        assert novidades.splitlines()[:2] == ['Novidades da Semana', '• Curta']
        assert populares.splitlines()[0] == 'Os mais assistidos pelos assinantes'
        assert len(novidades.splitlines()) == len(populares.splitlines()) == 11
        assert texto.endswith('…') and '�' not in texto
        linhas = [linha for linha in texto.splitlines() if linha.startswith('• Obra')]
        assert [linha[:9] for linha in linhas] == [linha[:9] for linha in titulos[1:]]


def test_legenda_exata_e_secao_unica():
    cabecalho = 'Painel • 04/09/2026\n\nNovidades da Semana\n• '
    texto = cabecalho + 'A' * (1024 - len(cabecalho))
    assert boletim_envio._ajustar_legenda(texto, 'Telegram') == texto
    assert boletim_envio._ajustar_legenda(texto + 'B', 'WhatsApp') == texto[:-1] + '…'
    assert boletim_envio._ajustar_legenda(texto + 'B', 'Discord') == texto + 'B'


def test_admin_ve_execucao_agendada_e_falha_parcial_no_log(whatsapp_admin, config_file, monkeypatch, biblioteca):
    import re
    from time import time

    config_file(WEEKLY_ENABLED=True, WEEKLY_WHATSAPP_GROUPS='123@g.us, 456@newsletter',
                WEEKLY_DISCORD=True, DISCORD_ENABLED=False, BULK_SEND_INTERVAL_SECONDS=0)
    monkeypatch.setattr(scheduler, '_app', whatsapp_admin.application)
    stats = Mock()
    stats.api_client.get_recently_added.return_value = {'recently_added': [
        dict(section_id='9', media_type='movie', title='Filme privado', added_at=int(time()) - 60)
    ]}
    stats.data_manager.assinantes_do_boletim.return_value = {'2'}
    stats.api_client.get_history.side_effect = TimeoutError('segredo')
    monkeypatch.setattr(extensions, 'stats_manager', stats)
    numeros = ['5511999999996', '5511999999997']
    monkeypatch.setattr(extensions.data_manager, 'telefones_do_boletim', lambda config: numeros)
    post = Mock(side_effect=[aceite(), Mock(status_code=403),
                             Mock(status_code=429), Mock(status_code=429)])
    monkeypatch.setattr('requests.post', post)
    scheduler.weekly_digest_job()
    assert post.call_count == 4

    linhas = whatsapp_admin.get('/api/system/logs').get_json()['logs'].splitlines()
    prefixo = re.findall(r'Boletim semanal \[agendamento [a-f0-9]{8}\]', '\n'.join(linhas))[-1]
    resumo = '\n'.join(linha for linha in linhas if prefixo in linha)
    assert 'Iniciando a tarefa agendada' in resumo
    assert 'histórico de reproduções (tempo de resposta esgotado)' in resumo
    assert 'Mosaico gerado' in resumo
    assert 'WhatsApp (grupos e canais), destino 2 de 2' in resumo and 'HTTP 403' in resumo
    assert 'Discord ignorado' in resumo
    assert 'WhatsApp (privado)' in resumo and '2 × HTTP 429' in resumo
    assert 'Aceitos pelos provedores (1)' in resumo
    assert 'Falhas ou envios sem confirmação (3)' in resumo and 'Lotes ignorados (1)' in resumo
    assert 'WARNING' in resumo and 'ERROR' in resumo
    for dado in [*numeros, 'segredo', '123@g.us', '456@newsletter', 'whatsapp.test', 'Filme privado']:
        assert dado not in resumo


def test_log_diferencia_ausencia_de_titulos_e_falha_de_consulta(caplog, biblioteca):
    caplog.set_level('INFO')
    stats = Mock()
    stats.data_manager.assinantes_do_boletim.return_value = set()
    stats.api_client.get_recently_added.return_value = {'recently_added': []}
    assert boletim.gerar_boletim(stats, SELECAO, AGORA) is None
    assert 'Nenhum título elegível' in caplog.text
    assert caplog.records[-1].levelname == 'INFO'

    caplog.clear()
    stats.api_client.get_recently_added.side_effect = TimeoutError('segredo')
    assert boletim.gerar_boletim(stats, SELECAO, AGORA) is None
    assert 'Sem títulos após falha de consulta' in caplog.text and 'segredo' not in caplog.text
    assert caplog.records[-1].levelname == 'ERROR'


def test_log_de_teste_nao_expoe_numero_ou_resposta(whatsapp_admin, monkeypatch, caplog):
    monkeypatch.setattr(boletim, 'gerar_boletim', Mock(return_value=(b'jpeg', 'Resumo')))
    monkeypatch.setattr('requests.post', Mock(return_value=Mock(status_code=401, text='segredo')))
    resposta = whatsapp_admin.post(API + '/boletim/teste', json={'telefone': '11999999999'},
                                   environ_overrides={'REMOTE_ADDR': '192.0.2.64'})
    assert resposta.status_code == 502
    assert 'Boletim semanal [teste ' in caplog.text
    assert 'HTTP 401' in caplog.text and 'credenciais' in caplog.text
    assert '11999999999' not in caplog.text and 'segredo' not in caplog.text


def test_log_de_geracao_nao_propaga_dados_ao_agendador(whatsapp_admin, config_file, monkeypatch, caplog):
    config_file(WEEKLY_ENABLED=True)
    monkeypatch.setattr(scheduler, '_app', whatsapp_admin.application)
    monkeypatch.setattr(boletim, 'gerar_boletim', Mock(side_effect=ValueError('token-secreto')))
    with pytest.raises(RuntimeError, match='Falha ao gerar o boletim'):
        scheduler.weekly_digest_job()
    assert whatsapp_admin.get(API + '/boletim.jpg').status_code == 500
    assert 'Boletim semanal [prévia ' in caplog.text and 'Falha ao gerar a prévia' in caplog.text
    assert 'token-secreto' not in caplog.text


@pytest.mark.parametrize('falha', [False, True])
def test_log_sem_envios_privados(whatsapp_admin, monkeypatch, caplog, falha):
    from app.config import load_or_create_config

    config = dict(load_or_create_config(), WEEKLY_WHATSAPP_GROUPS='')
    consulta = Mock(side_effect=RuntimeError('segredo')) if falha else Mock(return_value=[])
    monkeypatch.setattr(extensions.data_manager, 'telefones_do_boletim', consulta)
    post = Mock()
    monkeypatch.setattr('requests.post', post)
    assert boletim_envio.enviar_boletim(NotifierManager(), config, b'jpeg', 'Resumo') == 0
    post.assert_not_called()
    assert ('Falha ao consultar destinatários' if falha else 'Nenhum assinante elegível') in caplog.text
    assert 'segredo' not in caplog.text


def test_agendamento_sem_canal_ativo_indica_o_que_corrigir(whatsapp_admin, config_file, monkeypatch, caplog):
    config_file(WEEKLY_ENABLED=True, WHATSAPP_ENABLED=False)
    monkeypatch.setattr(scheduler, '_app', whatsapp_admin.application)
    gerar = Mock()
    monkeypatch.setattr(boletim, 'gerar_boletim', gerar)
    scheduler.weekly_digest_job()
    gerar.assert_not_called()
    assert 'Envio cancelado' in caplog.text and 'WhatsApp' in caplog.text
    assert '123@g.us' not in caplog.text
