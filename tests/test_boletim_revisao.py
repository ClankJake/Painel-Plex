"""Regressões de autorização, vigência e envio do boletim semanal."""
from datetime import timedelta
from unittest.mock import Mock

import pytest
import requests

from app import extensions
from app.models import BlockedUser, EntregaBoletim, UserProfile
from app.services import boletim, boletim_envio as envio, boletim_whatsapp as wa
from app.services.notifier_manager import NotifierManager
from tests.test_boletim import AGORA, API, FIM, INICIO, SELECAO, TOKEN, aceite
from tests.test_jellyfin_estatisticas import _fonte as jellyfin
from tests.test_plex_estatisticas import _fonte as plex
from tests.test_users_api_authorization import _autenticar, _criar_perfil


@pytest.fixture()
def catalogo(app_context, monkeypatch):
    pastas = [dict(key='9', title='Cinema'), dict(key='10', title='Reservada')]
    monkeypatch.setattr(extensions.media_server, 'get_libraries', lambda: pastas)
    return pastas


def test_bibliotecas_exclusivas_do_admin(catalogo, client, config_file, db_session):
    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1')
    client.environ_base['REMOTE_ADDR'] = '192.0.2.102'
    _criar_perfil(2)
    _autenticar(client, '2', 'user')
    assert client.get(API + '/boletim/bibliotecas').status_code == 403
    assert client.post(API, json=SELECAO).status_code == 403


def test_selecao_obrigatoria(catalogo, client, config_file, db_session):
    from app.config import load_or_create_config

    config_file(IS_CONFIGURED=True, ADMIN_USER_ID='1', WEBHOOK_ENABLED=True, WEBHOOK_URL='https://webhook.test')
    client.environ_base['REMOTE_ADDR'] = '192.0.2.103'
    url = API + '/boletim/bibliotecas'
    _autenticar(client, '1', 'admin')
    opcoes = client.get(url).get_json()['bibliotecas']
    assert len(opcoes) == 2 and opcoes[0]['nome'] == 'Cinema (9)'
    ativar = dict(WEEKLY_ENABLED=True, WEEKLY_WEBHOOK=True)
    assert client.post(API, json=ativar).status_code == 400
    assert client.post(API, json=SELECAO).status_code == 400
    for valor in [1, 0, '5', 3.5, True, None]:
        assert client.post(API, json={'WEEKLY_MIN_VIEWERS': valor}).status_code == 400
    ativar.update(WEEKLY_MIN_VIEWERS=4, WEEKLY_LIBRARIES=opcoes[0]['id'])
    assert client.post(API, json=ativar).status_code == 200
    salvo = load_or_create_config()
    assert salvo['WEEKLY_LIBRARIES'] == opcoes[0]['id'] and salvo['WEEKLY_MIN_VIEWERS'] == 4
    catalogo[0]['title'] = 'Privada'
    stats = Mock()
    assert boletim.gerar_boletim(stats, salvo, AGORA) is None
    assert boletim.gerar_boletim(stats, {}, AGORA) is None
    stats.api_client.get_recently_added.assert_not_called()
    stats.api_client.get_history.assert_not_called()


def test_filtro_antes_de_contar_e_buscar_capas(catalogo, monkeypatch):
    stats = Mock()
    config = dict(WEEKLY_LIBRARIES=next(iter(boletim.bibliotecas_disponiveis({}))))
    stats.data_manager.assinantes_do_boletim.return_value = {'1', '2', '3', '4'}
    api = stats.api_client

    def filme(titulo, biblioteca):
        return dict(title=titulo, rating_key=titulo, media_type='movie', section_id=biblioteca,
                    added_at=FIM - 10, date=FIM - 100)

    api.get_recently_added.return_value = dict(recently_added=[
        filme('Novo', 9), filme('Restrito', 10), filme('Sem origem', None)])
    api.get_history.return_value = dict(data=[
        dict(filme(titulo, pasta), user_id=usuario)
        for titulo, pasta, usuarios in [
            ('Popular', 9, '123'), ('Mais visto', 9, '1234'), ('Restrito', 10, '1234'),
            ('Sem origem', None, '1234'), ('Individual', 9, '1111111111'),
            ('Poucos', 9, '12'), ('Poucos', 10, '34'), ('Oculto', 9, '125')]
        for usuario in usuarios])
    api.get_metadata.return_value = {}
    renderizar = Mock(return_value=b'jpeg')
    monkeypatch.setattr(boletim, 'renderizar', renderizar)
    _, legenda = boletim.gerar_boletim(stats, config, AGORA)
    assert [linha for linha in legenda.splitlines() if linha.startswith('•')] == [
        '• Novo', '• Mais visto', '• Popular']
    assert {c.args[0] for c in api.get_metadata.call_args_list} == {'Novo', 'Mais visto', 'Popular'}
    config.update(WEEKLY_MIN_VIEWERS=5)
    assert 'assinantes' not in boletim.gerar_boletim(stats, config, AGORA)[1]


def test_identidade_unica_jellyfin_e_pasta(monkeypatch):
    api, backend = jellyfin()
    obter = Mock(return_value={'Items': [{'Id': 'filme'}]})
    monkeypatch.setattr(backend.conn.api, 'get', obter)
    filtro = api.filtro_bibliotecas_boletim({'ABCD'}, {'filme', 'privado'})
    filme = dict(title='Casa', media_type='movie', date=INICIO, rating_key='filme')
    linhas = [dict(filme, user_id=uid) for uid in ['AB-12', 'ab12', 'AB12']]

    def ranking():
        return boletim._selecionar(linhas, INICIO, FIM, {'ab12', 'ef34'}, boletim.chave_de,
                                   minimo=2, autorizada=filtro)
    assert not ranking()
    linhas.append(dict(filme, user_id='EF34'))
    assert ranking()[0].titulo == 'Casa'
    obter.assert_called_once()
    assert obter.call_args.kwargs['params']['ParentId'] == 'ABCD'
    assert obter.call_args.kwargs['params']['Ids'] == 'filme,privado'
    assert not filtro(dict(filme, rating_key='privado'))
    assert not filtro(dict(filme, rating_key=''))


def test_paginacao_limitada_e_agrupamento():
    episodio = dict(media_type='episode', grandparent_title='Marés', grandparent_rating_key='10',
                    added_at=FIM-1, section_id='9')
    pagina = [dict(episodio, rating_key=str(n)) for n in range(250)]
    filme = dict(media_type='movie', title='Casa', section_id='9', added_at=FIM-2)
    api = Mock()
    api.get_recently_added.side_effect = [dict(recently_added=pagina), dict(recently_added=[filme])]
    obras = boletim._novidades(api, 'plex', {'9'}, (INICIO, FIM))
    assert [o.titulo for o in obras] == ['Marés', 'Casa']
    assert [c.kwargs['start'] for c in api.get_recently_added.call_args_list] == [0, 250]
    api = Mock()
    api.get_recently_added.return_value = dict(recently_added=pagina)
    assert len(boletim._novidades(api, 'plex', {'9'}, (INICIO, FIM))) == 1
    assert api.get_recently_added.call_count <= boletim.MAX_PAGINAS


def test_paginacao_dos_adaptadores(app_context, monkeypatch):
    fonte, servidor = plex(recentes=[dict(type='movie', librarySectionID='9', ratingKey='15')])
    consulta = Mock(wraps=servidor.query)
    monkeypatch.setattr(servidor, 'query', consulta)
    assert fonte.get_recently_added(start=250)['recently_added'][0]['section_id'] == '9'
    assert consulta.call_args.kwargs['headers']['X-Plex-Container-Start'] == '250'
    fonte, backend = jellyfin()
    fonte.get_recently_added(start=500, parent_id='abc')
    params = backend.conn.api.pedidos[-1][1]
    assert params['ParentId'] == 'abc' and params['StartIndex'] == 500


def test_assinaturas_vigentes_teste_convertido_e_vitalicios(db_session, data_manager, monkeypatch):
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    config = dict(ADMIN_USER_ID='AB-CD', ADMIN_USER='ADMIN', MEDIA_SERVER_TYPE='jellyfin')
    for i, dados in enumerate([
        {}, dict(expiration_date='2026-09-04T14:59:59-03:00'), dict(expiration_date='2026-09-04T18:00:00'),
        dict(expiration_date='2026-09-04T15:00:01-03:00'), dict(expiration_date='inválida'),
        dict(trial_end_date='2028-01-01'), dict(trial_end_date='2020-01-01', expiration_date='2027-01-01'),
        dict(status='inactive'), dict(hide_from_leaderboard=True), dict(trial_end_date='2023-01-01'),
    ]):
        db_session.add(UserProfile(media_user_id=str(i), username=f'p{i}', phone_number=f'1199999999{i}', **dados))
    for uid, nome in [('abcd', 'dono'), ('a1', 'admin'), ('b2', 'bloqueado')]:
        db_session.add(UserProfile(media_user_id=uid, username=nome, phone_number='11999998888'))
    db_session.flush()
    db_session.add(BlockedUser(media_user_id='b2', username='bloqueado'))
    db_session.commit()
    assert data_manager.assinantes_do_boletim('jellyfin', config=config, agora=AGORA) == {'0', '3', '6'}
    assert {p.media_user_id for p in data_manager._perfis_do_boletim(
        'jellyfin', config=config, agora=AGORA)} == {'0', '3', '6', '8'}


@pytest.mark.parametrize('provedor,dados,erro', [
    ('evolution', dict(key=dict(id='a'), status='ERROR'), wa.RecusaDoProvedor),
    ('evolution', dict(status=400, response={'message': 'segredo'}), wa.RecusaDoProvedor),
    ('evolution', dict(success=True), wa.RespostaInconclusiva),
    ('gowa', dict(code='ERROR', results=dict(message_id='a')), wa.RecusaDoProvedor),
    ('gowa', dict(code='SUCCESS', results={}), wa.RespostaInconclusiva),
    ('gowa', dict(code='SUCCESS', results=dict(status='failed', message_id='a')), wa.RecusaDoProvedor),
    ('waha', dict(id='a', ack=-1), wa.RecusaDoProvedor),
    ('waha', dict(id='a', error='segredo'), wa.RecusaDoProvedor),
    ('waha', dict(id='a', success=False), wa.RecusaDoProvedor),
    ('waha', dict(id={}), wa.RespostaInconclusiva),
])
def test_recusa_ou_resposta_incompleta_em_http_200(provedor, dados, erro):
    resposta = Mock(status_code=200)
    resposta.json.return_value = dados
    with pytest.raises(erro):
        wa.confirmar_envio(provedor, resposta)


def test_interrupcao_depois_do_post_retomada_e_proxima_semana(db_session, monkeypatch, caplog):
    config = dict(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_INSTANCE='conta',
                  WEEKLY_WHATSAPP_GROUPS='123@g.us, 456@g.us, 789@g.us')
    post = Mock(side_effect=[aceite(), SystemExit(), aceite(), aceite(), aceite(), aceite()])
    monkeypatch.setattr('requests.post', post)

    def enviar(agora):
        return envio.enviar_boletim(NotifierManager(), config, b'jpeg', 'Resumo', agora=agora)

    with pytest.raises(SystemExit):
        enviar(AGORA)
    db_session.remove()
    assert sorted(r.estado for r in EntregaBoletim.query.all()) == ['aceita', 'incerta']
    assert enviar(AGORA) == 1
    assert enviar(AGORA + timedelta(days=1)) == 0
    assert [c.kwargs['json']['number'] for c in post.call_args_list] == ['123@g.us', '456@g.us', '789@g.us']
    assert 'incertas (1)' in caplog.text and '@g.us' not in caplog.text
    assert enviar(AGORA + timedelta(days=7)) == 3
    assert EntregaBoletim.query.count() == 6


def test_erro_apos_aceite_nao_repete_e_teste_nao_reserva(db_session, monkeypatch):
    config = dict(WHATSAPP_ENABLED=True, WHATSAPP_API_URL='https://wa.test', WHATSAPP_INSTANCE='conta',
                  WEEKLY_WHATSAPP_GROUPS='123@g.us')
    post = Mock(return_value=aceite())
    monkeypatch.setattr('requests.post', post)
    with monkeypatch.context() as m:
        m.setattr(envio, '_registrar', Mock(side_effect=RuntimeError()))
        with pytest.raises(RuntimeError):
            envio.enviar_boletim(NotifierManager(), config, b'jpeg', 'Resumo')
    assert envio.enviar_boletim(NotifierManager(), config, b'jpeg', 'Resumo') == 0
    assert post.call_count == 1
    envio.enviar_teste(NotifierManager(), config, '5511999999999', b'jpeg', 'Resumo')
    assert post.call_count == 2 and EntregaBoletim.query.one().estado == 'incerta'


def test_resultado_por_canal_sem_expor_destino_ou_resposta(db_session, monkeypatch, caplog):
    url = 'https://exemplo.test/segredo'
    config = dict(WEEKLY_DISCORD=True, DISCORD_ENABLED=True, DISCORD_WEBHOOK_URL=url,
                  WEEKLY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL=url,
                  WHATSAPP_ENABLED=True, WHATSAPP_API_URL=url, WHATSAPP_INSTANCE='teste',
                  WEEKLY_WHATSAPP_GROUPS='123@g.us,456@g.us,789@g.us')
    recusa = Mock(status_code=200)
    recusa.json.return_value = dict(error='segredo')
    post = Mock(side_effect=[recusa, requests.Timeout('segredo'), Mock(status_code=403),
                             Mock(status_code=204), Mock(status_code=503)])
    monkeypatch.setattr('requests.post', post)
    for n in [1, 0]:
        assert envio.enviar_boletim(NotifierManager(), config, b'jpeg', 'Resumo') == n
    assert post.call_count == 5
    linhas = EntregaBoletim.query.all()
    assert sorted(r.estado for r in linhas) == ['aceita', 'falha', 'falha', 'incerta', 'incerta']
    assert all(len(r.destino) == 64 and 'segredo' not in r.destino for r in linhas)
    assert 'segredo' not in caplog.text and '@g.us' not in caplog.text


def test_privado_exclui_vencido_ainda_ativo_e_admin_por_email(db_session, data_manager):
    db_session.add_all([
        UserProfile(media_user_id='1', username='ana', email='admin@teste.br', phone_number='11999998888'),
        UserProfile(media_user_id='2', username='bia', expiration_date='2000-01-01', phone_number='11999997777'),
        UserProfile(media_user_id='3', username='leo', phone_number='11999996666'),
    ])
    db_session.commit()
    assert data_manager.telefones_do_boletim({'ADMIN_USER': 'ADMIN@teste.br'}) == ['5511999996666']


def test_reserva_visivel_durante_envio_e_semana_local(db_session, monkeypatch):
    monkeypatch.setenv('TZ', 'America/Sao_Paulo')
    config = dict(TELEGRAM_ENABLED=True, TELEGRAM_BOT_TOKEN='token', WEEKLY_TELEGRAM_CHATS='@Canal')
    # Segunda-feira à 01h UTC ainda é domingo no painel.
    agora = AGORA.replace(day=7, hour=1)
    notificador = Mock()

    def durante_envio(**kwargs):
        outro = dict(config, WEEKLY_TELEGRAM_CHATS='@canal')
        assert envio.enviar_boletim(notificador, outro, b'jpeg', 'Resumo', agora=agora) == 0
        return True

    bot = notificador._get_bot.return_value
    bot.send_photo.side_effect = durante_envio
    assert envio.enviar_boletim(notificador, config, b'jpeg', 'Resumo', agora=AGORA) == 1
    bot.send_photo.assert_called_once()
    bot.send_photo.side_effect = None
    assert envio.enviar_boletim(notificador, config, b'jpeg', 'Resumo', agora=agora + timedelta(hours=3)) == 1
    assert EntregaBoletim.query.count() == 2


def test_teste_individual_recusa_http_200_sem_reservar(db_session, monkeypatch):
    resposta = Mock(status_code=200)
    resposta.json.return_value = dict(status='ERROR', key=dict(id='a'))
    monkeypatch.setattr('requests.post', Mock(return_value=resposta))
    config = dict(WHATSAPP_API_URL='https://wa.test', WHATSAPP_INSTANCE='conta')
    with pytest.raises(wa.RecusaDoProvedor):
        envio.enviar_teste(NotifierManager(), config, '5511999999999', b'jpeg', 'Resumo')
    assert EntregaBoletim.query.count() == 0


def test_falha_de_reserva_nao_chama_provedor(monkeypatch, db_session):
    config = dict(WEEKLY_WEBHOOK=True, WEBHOOK_ENABLED=True, WEBHOOK_URL='https://webhook.test')
    monkeypatch.setattr(envio, '_reservar', Mock(side_effect=RuntimeError()))
    post = Mock()
    monkeypatch.setattr('requests.post', post)
    with pytest.raises(RuntimeError):
        envio.enviar_boletim(NotifierManager(), config, b'jpeg', 'Resumo')
    post.assert_not_called()
