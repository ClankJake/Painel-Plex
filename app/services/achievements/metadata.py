"""Índice incremental por servidor. Nenhum dado de conta, caminho ou reprodução."""
from datetime import datetime, timedelta
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.sqlite import insert

from ...extensions import db
from ...models import AchievementMetadata as Metadata
from .definitions import server_key


GRACE = timedelta(days=7)


def projection(item):
    """Aceita apenas campos de catálogo. Zero de duração é desconhecido."""
    data = {key: item[key] for key in ('extra', 'Type', 'ExtraType')
            if item.get(key) is not None}
    for key, limit in (('ano', 9999), ('ProductionYear', 9999), ('duracao', 86400),
                       ('RunTimeTicks', 86400 * 10_000_000), ('adicionado', 253402300799)):
        value = str(item.get(key))
        if value.isascii() and value.isdigit() and len(value) <= 12 and 0 < int(value) <= limit:
            data[key] = int(value)
    date = item.get('DateCreated')
    if isinstance(date, str):
        try:
            datetime.fromisoformat(date)
            data['DateCreated'] = date
        except ValueError:
            pass
    people = item.get('People')
    if isinstance(people, list) and all(isinstance(p, dict) for p in people):
        data['People'] = [dict(Type='Director', Name=p['Name']) for p in people
                          if p.get('Type') == 'Director' and isinstance(p.get('Name'), str)]
    directors = item.get('realizadores')
    if isinstance(directors, list) and all(isinstance(d, str) and d.strip() for d in directors):
        data['realizadores'] = directors
    return data


def refresh(previous, item, now, retry):
    data = projection(item)
    runtime = data.get('duracao') or data.get('RunTimeTicks')
    complete = runtime and (data.get('adicionado') or data.get('DateCreated'))
    # O limite de cada campo começa na primeira omissão e não é renovado
    # por novas respostas parciais. Uma lista vazia recebida é uma correção.
    stale = {}
    if previous and not (data.get('extra') or data.get('ExtraType') or
                         data.get('Type') in ('Trailer', 'Clip')):
        old, expiry = previous
        compatible = not (data.get('Type') and old.get('Type') and data['Type'] != old['Type'])
        if compatible and expiry + GRACE > now:
            for key in ('duracao', 'ano', 'realizadores', 'adicionado', 'RunTimeTicks',
                        'ProductionYear', 'DateCreated', 'People', 'Type', 'extra', 'ExtraType'):
                if key not in old or key in data:
                    continue
                until = old.get('_until', {}).get(key, (expiry + GRACE).isoformat())
                if until > now.isoformat():
                    stale[key] = until
                    data[key] = old[key]
    ttl = timedelta(days=1) if complete and not stale else timedelta(minutes=15)
    if retry and not runtime:
        ttl = timedelta(hours=6)
    expires = now + ttl
    if data:
        data['_at'] = now.isoformat()
    if stale:
        data['_until'] = stale
        expires = min(expires, datetime.fromisoformat(min(stale.values())))
    return data, expires


def lookup(config, now, keys, load, *, retry=False):
    keys = list(dict.fromkeys(str(k) for k in keys if k and len(str(k)) <= 128))
    if not keys:
        return {}
    server = server_key(config)
    with db.engine.connect() as conn:
        cached = {key: (data, expiry) for key, data, expiry in conn.execute(
            select(Metadata.media_key, Metadata.data, Metadata.expires_at).where(
                Metadata.server_key == server, Metadata.media_key.in_(keys)))}
    found = {key: data for key, (data, expiry) in cached.items() if expiry > now}
    missing = [key for key in keys if key not in found]
    if missing:
        items = load(missing, strict=True)
        if not isinstance(items, dict) or any(not isinstance(value, dict) for value in items.values()):
            raise ValueError('Metadados inválidos')
        rows = []
        for key in missing:
            data, expires = refresh(cached.get(key), items.get(key) or {}, now, retry)
            found[key] = data
            rows.append(dict(server_key=server, media_key=key, data=data, expires_at=expires))
        stmt = insert(Metadata.__table__)
        with db.engine.begin() as conn:
            conn.execute(stmt.on_conflict_do_update(index_elements=['server_key', 'media_key'],
                set_=dict(data=stmt.excluded.data, expires_at=stmt.excluded.expires_at),
                where=Metadata.expires_at <= now), rows)
    return found


def expire(now):
    with db.engine.begin() as conn:
        expired = select(Metadata.server_key, Metadata.media_key).where(
            Metadata.expires_at <= now - GRACE).limit(2000)
        conn.execute(Metadata.__table__.delete().where(
            tuple_(Metadata.server_key, Metadata.media_key).in_(expired)))
