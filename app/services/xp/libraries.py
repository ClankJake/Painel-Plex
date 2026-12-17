"""Identificação de bibliotecas para XP. Nunca expõe caminhos locais no extrato."""
from unicodedata import normalize


def fold(value):
    return normalize('NFC', str(value or '').strip()).casefold()


def tokens(c, key):
    return {fold(v) for v in c.get(key, '').split(',') if fold(v)}


def filters(c):
    return tokens(c, 'XP_LIBRARIES'), tokens(c, 'XP_SKIP_LIBRARIES') if c.get('XP_PROTECT') else set()


def permitted(info, c):
    included, excluded = filters(c)
    if not (included or excluded):
        return None
    if not info['resolved']:
        return 'library_unknown'
    values = {fold(info['id']), fold(info['name'])} - {''}
    if values & excluded or (included and not values & included):
        return 'library'


def available():
    from ... import extensions
    return [dict(id=str(row['key']), name=row['title'], resolved=True)
            for row in extensions.media_server.get_libraries() or [] if row.get('key') and row.get('title')]


class Libraries:
    def __init__(self, api, native, source, config):
        self.source, self.api = source, api
        self.native = native or (api if source == 'plex' else None)
        self.required = any(filters(config))
        self.catalog = {}
        self.folders = []
        if not self.required:
            return
        if source in ('jellyfin', 'reporting'):
            self.folders = api._conn.api.get('/Library/VirtualFolders')
            if not isinstance(self.folders, list) or not self.folders:
                raise ValueError('Catálogo de bibliotecas indisponível')
            self.catalog = {str(x['ItemId']): x['Name'] for x in self.folders if x.get('ItemId') and x.get('Name')}
            if not self.catalog:
                raise ValueError('Bibliotecas sem identificação')
        elif self.native and hasattr(self.native._plex, 'library'):
            self.catalog = {str(x.key): x.title for x in self.native._plex.library.sections()}
            if not self.catalog:
                raise ValueError('Catálogo do Plex indisponível')

        elif source == 'tautulli' and hasattr(type(api), 'xp_libraries'):
            rows = api.xp_libraries()
            if not isinstance(rows, list) or not rows:
                raise ValueError('Catálogo do Tautulli indisponível')
            self.catalog = {str(x['section_id']): x['section_name'] for x in rows}

    def resolve(self, rows):
        if self.required and rows:
            if self.folders:
                self.api.xp_libraries(rows, self.folders)
            elif self.source == 'tautulli' and self.native and self.native._plex:
                # Campos ausentes em versões antigas do Tautulli.
                missing = [r for r in rows if not self.section(r) and str(r.get('rating_key')).isdigit()]
                if missing:
                    data = self.native._detalhes([r['rating_key'] for r in missing], strict=True)
                    for row in missing:
                        row['section_id'] = data.get(str(row['rating_key']), {}).get('section_id')
        for row in rows:
            row.pop('xp_path', None)
            row.pop('xp_parent', None)
            key = self.section(row)
            name = self.catalog.get(key) or row.get('library_name') or row.get('library_section_title') or row.get('section_name') or ''
            if key and self.catalog and key not in self.catalog and row.get('library') == key:
                name, key = key, ''
            if not key and name:
                matches = [k for k, v in self.catalog.items() if fold(v) == fold(name)]
                if len(matches) == 1:
                    key = matches[0]
            if not name and key and not self.catalog:
                name = str(row.get('library') or '')
            resolved = bool(key or name)
            if self.required and self.catalog and key not in self.catalog:
                resolved = False
            row['xp_library'] = dict(id=key, name=name, source=self.source, resolved=resolved)

    @staticmethod
    def section(row):
        return str(row.get('section_id') or row.get('library_section_id') or
                   row.get('library_id') or row.get('library') or '').strip()
