"""O histórico público acompanha a privacidade sem regravar o pódio."""
import json
from unittest.mock import Mock

import pytest
from app.extensions import db
from app.models import XPResult, XPSeason, Task, UserProfile, Notification
from app.services.xp import seasons, closing, notices
from tests.test_users_api_authorization import _autenticar
from tests.test_xp_ledger import setup, sync, play
from tests.test_xp_closing import MANUAL

pytestmark = pytest.mark.integration
CONFIG = dict(MANUAL, XP_NOTIFY_RANK_INTERNAL=True, XP_TEMPLATE_RANK='{ranking_position}')


def hide(ids):
    for uid in ids:
        db.session.get(UserProfile, uid).hide_from_leaderboard = True
    db.session.commit()


@pytest.mark.parametrize('hidden', [('2',), ('3',), ('2','3','4'), ()])
def test_podio_avisos_e_privacidade(setup, client, hidden, monkeypatch):
    monkeypatch.setattr('app.blueprints.api.xp.load_or_create_config', lambda:CONFIG)
    for uid in ('2','3','4'):
        sync(setup, [play(duration=120 if uid=='2' else 60)], CONFIG, uid)
    sid = seasons.current().id
    hide(hidden)
    _autenticar(client,2,'user')
    visible = [uid for uid in ('2','3','4') if uid not in hidden]
    active = client.get('/api/xp/ranking?period=season').json['rows']
    assert [r['name'] for r in active] == ['ana'+uid for uid in visible]
    seasons.reset(CONFIG,True,sid)
    closing.process(CONFIG, lambda uid, name: sync(setup, [], CONFIG, uid))
    historic = client.get(f'/api/xp/ranking?season={sid}').json['rows']
    assert historic == active
    assert client.get('/api/xp/seasons').json['rows'][0]['participants'] == len(visible)
    assert client.get('/api/xp/events').json['rows'][0]['total'] == 2
    assert client.get('/api/xp/events?user=3').status_code == 403
    assert db.session.get(UserProfile,'2').lifetime_xp == 2
    assert db.session.get(XPSeason,sid).participants == len(visible)
    messages = [json.loads(t.payload) for t in Task.query.filter_by(name='xp_notice')]
    assert sorted((m['uid'],m['text']) for m in messages) == [(uid,str(i)) for i,uid in enumerate(visible,1)]


def test_privacidade_posterior_preserva_auditoria(setup,client,monkeypatch):
    for uid in ('2','3','4'):
        sync(setup,[play()],CONFIG,uid)
    sid = seasons.current().id
    seasons.reset(CONFIG,True,sid)
    hide(['4'])
    closing.process(CONFIG,lambda uid, name: sync(setup,[],CONFIG,uid))
    hide(['2'])
    _autenticar(client,3,'user')
    assert [(r['name'],r['position']) for r in client.get(f'/api/xp/ranking?season={sid}').json['rows']] == [('ana3',1)]
    assert client.get('/api/xp/seasons').json['rows'][0]['participants'] == 1
    assert db.session.get(XPSeason,sid).participants == 2
    assert db.session.get(XPResult,(sid,'3')).position == 2
    assert not db.session.get(XPResult,(sid,'4'))
    monkeypatch.setattr(notices,'load_or_create_config',lambda:CONFIG)
    notices.deliver()
    assert Notification.query.one().media_user_id == '3'


@pytest.mark.parametrize('source', ['plex_account:https://plex.tv/users/12345678/avatar',
                                    'jellyfin:/Users/12345678/Images/Primary?tag=privado'])
def test_foto_ranking_via_proxy_e_privacidade(setup, client, monkeypatch, tmp_path, source):
    from app import extensions
    from app.blueprints import image
    from app.utils.image_proxy import proxied_image_url

    for uid, nome in [('12345678','Ana'), ('3','Bia'), ('4','Clara'), ('5','email@exemplo.test')]:
        setup.set_user_profile(uid, dict(username=nome, lifetime_xp=123))
    hide(['4'])
    _autenticar(client, 3, 'user')
    server = Mock()
    server.get_all_users.return_value = [
        dict(id=12345678, thumb=proxied_image_url(source)),
        dict(id=3, thumb=None), dict(id=4, thumb=proxied_image_url(source)),
        dict(id=5, thumb=proxied_image_url(source))]
    server.thumb_para_interface.side_effect = lambda thumb: thumb
    monkeypatch.setattr(extensions, 'media_server', server)
    monkeypatch.setattr(image, 'IMAGE_CACHE_DIR', tmp_path)
    build = Mock(return_value=('https://exemplo.test/foto', {}))
    monkeypatch.setattr(image, 'build_final_url', build)
    photo = Mock(headers={'Content-Type':'image/png'})
    photo.iter_content.return_value = [b'foto']
    monkeypatch.setattr(image, '_fetch_url_safely', Mock(return_value=photo))
    rows = client.get('/api/xp/ranking').json['rows']
    server.get_all_users.assert_called_once_with()
    assert [r['name'] for r in rows] == ['Ana','Bia','Participante']
    assert all(r['thumb'] is None for r in rows[1:])
    url = rows[0]['thumb']
    assert url.startswith('/api/xp/avatar/') and '/12345678' not in url and 'source=' not in url
    assert rows[0]['avatar'] == 'A'
    response = client.get(url)
    assert response.data == b'foto' and 'no-store' in response.headers['Cache-Control']
    build.assert_called_once_with(*source.split(':',1))
    assert client.get(url[:-1]+'9').status_code == 404
    hide(['12345678'])
    assert client.get(url).status_code == 404
    build.assert_called_once()


def test_ranking_sem_catalogo_de_fotos(setup, client, monkeypatch):
    from app import extensions
    setup.set_user_profile('2', dict(username='Ana', lifetime_xp=32))
    _autenticar(client, 2, 'user')
    server = Mock()
    server.get_all_users.side_effect = TimeoutError()
    monkeypatch.setattr(extensions, 'media_server', server)
    row = client.get('/api/xp/ranking').json['rows'][0]
    assert row['thumb'] is None and row['avatar'] == 'A' and row['xp'] == 32


def test_avatar_dono_exige_login_e_recusa_redirecionamento(setup, client, monkeypatch):
    from flask import g, redirect
    from app import extensions
    from app.blueprints import image
    from app.utils.image_proxy import proxied_image_url

    setup.set_user_profile('1', dict(username='Dono', lifetime_xp=40))
    setup.set_user_profile('2', dict(username='Visitante'))
    _autenticar(client, 2, 'user')
    server = Mock()
    server.get_all_users.return_value = []
    server.get_owner_account.return_value.thumb = 'https://plex.tv/users/exemplo/avatar'
    server.thumb_para_interface.side_effect = lambda raw: proxied_image_url('plex_account:' + raw)
    monkeypatch.setattr(extensions, 'media_server', server)
    monkeypatch.setattr(image, 'serve_image', Mock(return_value=redirect('https://exemplo.test/erro')))
    url = client.get('/api/xp/ranking').json['rows'][0]['thumb']
    assert url and 'plex.tv' not in url
    assert client.get(url).status_code == 404
    assert image.serve_image.call_count == 1
    with client.session_transaction() as sess:
        sess.clear()
    g.pop('_login_user', None)
    assert client.get(url).status_code in (302, 401, 403)
    assert image.serve_image.call_count == 1
