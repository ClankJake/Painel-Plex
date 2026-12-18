"""Uma coleção exige o catálogo completo e uma conclusão por episódio."""
from functools import lru_cache
import json
from sqlalchemy import select

from ...models import XPEvent as E
from .history import digest


def catalog(plex, jellyfin):
    @lru_cache(maxsize=32)
    def fetch(series):
        try:
            if plex and series.isdigit():
                tree = plex.query('/library/metadata/' + series + '/allLeaves')
                rows = [(e.attrib['ratingKey'], e.attrib['parentRatingKey']) for e in tree]
                total = int(tree.attrib.get('totalSize', tree.attrib.get('size')))
                # O Plex não informa se a produção terminou neste endpoint.
                ended = False
            elif jellyfin and series.isalnum():
                response = jellyfin.get('/Shows/' + series + '/Episodes', params={'Limit': 5000})
                rows = [(e['Id'], e['SeasonId']) for e in response['Items']]
                total = int(response['TotalRecordCount'])
                meta = jellyfin.get('/Items', params={'Ids': series, 'Fields': 'Status'})
                ended = meta['Items'][0].get('Status') == 'Ended'
            else:
                return {}
            if not rows or len(rows) != total or len(dict(rows)) != total or total > 5000:
                return {}
            return dict(episodes=rows, ended=ended)
        except Exception:
            # Sem prova não se paga o adicional. A reprodução continua válida.
            return {}
    return fetch


class Manifests:
    """Catálogo temporário em disco, com cache limitado às últimas consultas."""
    def __init__(self, db):
        self.db = db
        self.db.execute('CREATE TABLE catalog (series TEXT PRIMARY KEY, data TEXT)')
        self.get = lru_cache(maxsize=16)(self._read)

    def load(self, series, fetch):
        if not self.db.execute('SELECT 1 FROM catalog WHERE series=?', (series,)).fetchone():
            self.db.execute('INSERT INTO catalog VALUES (?,?)', (series, json.dumps(fetch(series))))

    def _read(self, series):
        row = self.db.execute('SELECT data FROM catalog WHERE series=?', (series,)).fetchone()
        return json.loads(row[0]) if row else {}


class Collections:
    def __init__(self, s, uid, manifests):
        self.s, self.uid, self.manifests = s, uid, manifests
        self.pending = set()
        self.missing = lru_cache(maxsize=16)(self._missing)

    def _missing(self, series):
        manifest = self.manifests.get(series)
        if not manifest:
            return {}, {}
        episodes = dict(manifest['episodes'])
        previous = set()
        keys = list(episodes)
        for i in range(0, len(keys), 400):
            previous.update(self.s.scalars(select(E.rating_key).distinct().where(
                E.media_user_id == self.uid, E.completed.is_(True), E.estimated.is_(False),
                E.rating_key.in_(keys[i:i+400]))))
        groups = {}
        for k in set(episodes) - previous - self.pending:
            groups.setdefault(('season', episodes[k]), set()).add(k)
            if manifest.get('ended'):
                groups.setdefault(('series', series), set()).add(k)
        return episodes, groups

    def completed(self, item):
        key = str(item.get('rating_key') or '')
        series = str(item.get('grandparent_rating_key') or '')
        if not key or not series:
            return {}
        episodes, groups = self.missing(series)
        season = episodes.get(key)
        if not season:
            return {}
        self.pending.add(key)
        result = {}
        for kind, group in [('season', season), ('series', series)]:
            remaining = groups.get((kind, group))
            if remaining and key in remaining:
                remaining.remove(key)
                if not remaining:
                    result[kind] = digest([kind, group])
        return result
