"""Uma coleção exige o catálogo completo e uma conclusão por episódio."""
from functools import lru_cache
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


class Collections:
    def __init__(self, s, uid, manifests):
        self.s, self.uid, self.manifests = s, uid, manifests
        self.pending = set()
        self.seen = set()

    def completed(self, item):
        key = str(item.get('rating_key') or '')
        series = str(item.get('grandparent_rating_key') or '')
        manifest = self.manifests.get(series)
        if not key or not manifest:
            return {}
        episodes = dict(manifest['episodes'])
        season = episodes.get(key)
        if not season:
            return {}
        self.pending.add(key)
        result = {}
        for kind, group, ids in [
                ('season', season, {k for k, v in episodes.items() if v == season}),
                ('series', series, set(episodes) if manifest.get('ended') else set())]:
            marker = digest([kind, group])
            if not ids or marker in self.seen:
                continue
            self.seen.add(marker)
            # Cache limitado ao bloco. Eventos anteriores vêm do índice por conteúdo.
            previous = set()
            keys = list(ids)
            for i in range(0, len(keys), 400):
                previous.update(self.s.scalars(select(E.rating_key).where(
                    E.media_user_id == self.uid, E.completed.is_(True), E.estimated.is_(False),
                    E.rating_key.in_(keys[i:i+400]))))
            if previous >= ids:
                continue
            if (previous | self.pending) >= ids:
                result[kind] = marker
            else:
                self.seen.discard(marker)
        return result
