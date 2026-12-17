"""O histórico público acompanha a privacidade sem regravar o pódio."""
import json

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
