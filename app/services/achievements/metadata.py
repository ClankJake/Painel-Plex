"""Índice incremental por servidor. Nenhum dado de conta, caminho ou reprodução."""
from datetime import timedelta
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.sqlite import insert

from ...extensions import db
from ...models import AchievementMetadata as Metadata
from .definitions import server_key


def projection(item):
    data = {key: item[key] for key in (
        'ano', 'duracao', 'realizadores', 'adicionado', 'extra', 'Type', 'ExtraType',
        'ProductionYear', 'DateCreated', 'RunTimeTicks') if key in item}
    if 'People' in item:
        data['People'] = [dict(Type='Director', Name=p['Name']) for p in item['People'] or []
                          if isinstance(p, dict) and p.get('Type') == 'Director'
                          and isinstance(p.get('Name'), str)]
    return data


def lookup(config, now, keys, load, *, retry=False):
    keys = list(dict.fromkeys(str(k) for k in keys if k and len(str(k)) <= 128))
    if not keys:
        return {}
    server = server_key(config)
    with db.engine.connect() as conn:
        found = dict(conn.execute(select(Metadata.media_key, Metadata.data).where(
            Metadata.server_key == server, Metadata.media_key.in_(keys), Metadata.expires_at > now)).all())
    missing = [key for key in keys if key not in found]
    if missing:
        items = load(missing, strict=True)
        rows = []
        for key in missing:
            data = found[key] = projection(items.get(key, {}))
            ttl = timedelta(days=1) if (data.get('adicionado') or data.get('DateCreated')) and (data.get('duracao') or data.get('RunTimeTicks')) else timedelta(minutes=15)
            if retry and not (data.get('duracao') or data.get('RunTimeTicks')):
                ttl = timedelta(hours=6)
            rows.append(dict(server_key=server, media_key=key, data=data, expires_at=now+ttl))
        stmt = insert(Metadata.__table__)
        with db.engine.begin() as conn:
            conn.execute(stmt.on_conflict_do_update(index_elements=['server_key', 'media_key'],
                set_=dict(data=stmt.excluded.data, expires_at=stmt.excluded.expires_at)), rows)
    return found


def expire(now):
    with db.engine.begin() as conn:
        expired = select(Metadata.server_key, Metadata.media_key).where(
            Metadata.expires_at <= now).limit(2000)
        conn.execute(Metadata.__table__.delete().where(
            tuple_(Metadata.server_key, Metadata.media_key).in_(expired)))
