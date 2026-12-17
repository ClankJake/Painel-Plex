"""Valida o lote inteiro antes de abrir a transação de escrita no painel."""
import hashlib
import json
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone, timedelta
from decimal import Decimal

SIZE = 500


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def event_key(source, item):
    native = item.get('row_id') or item.get('history_id') or item.get('id')
    identity = native or [item.get(k) for k in (
        'rating_key', 'media_type', 'date', 'started', 'player', 'platform', 'session_key')]
    return digest([source, str(identity) if native else identity])


def pages(api, uid, after, source):
    start = 0
    total = None
    for _ in range(100000):
        params = dict(user_id=uid, start=start, length=SIZE)
        if after:
            params['after'] = after
        if source == 'tautulli':
            data = api.get_history(**params, grouping=0, order_column='date', order_dir='asc')
        else:
            data = api.xp_page(source, **params)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ValueError('Histórico inválido')
        rows = data['data']
        count = data.get('recordsFiltered')
        if count is not None:
            if not str(count).isdigit() or total not in (None, int(count)):
                raise ValueError('O histórico mudou durante a consulta')
            total = int(count)
        elif total is not None:
            raise ValueError('Total ausente')
        start += len(rows)
        if len(rows) > SIZE or (total is not None and (
                start > total or (start < total and len(rows) < SIZE))):
            raise ValueError('Página incompleta')
        yield rows
        if start == total or (total is None and len(rows) < SIZE):
            return
    raise ValueError('Excesso de páginas')


@contextmanager
def history(api, uid, since, config):
    # Congela a escolha durante a paginação, inclusive se o administrador
    # trocar a fonte no meio da leitura.
    plex = native = None
    if hasattr(type(api), 'externa_ativa'):
        native = api.servidor
        plex = getattr(native, '_plex', None)
        choice = config.get('XP_SOURCE', 'auto')
        api = {'plex': api.servidor, 'tautulli': api.externa}.get(choice, api._fonte)
    source = api.xp_source() if hasattr(type(api), 'xp_source') else 'tautulli'
    from .collections import catalog, Manifests
    fetch = catalog(plex, api._conn.api if source == 'reporting' else None)
    after = None
    if since:
        # "after" pode ser exclusivo e usar o fuso da máquina remota.
        after = (datetime.fromtimestamp(since, timezone.utc) - timedelta(days=1)).date().isoformat()
    # Arquivo temporário privado, removido ao fechar. A ordenação e a chave
    # única não precisam manter o histórico inteiro na memória do worker.
    with closing(sqlite3.connect('')) as stage:
        manifests = Manifests(stage)
        stage.execute('CREATE TABLE plays (ts REAL, key TEXT PRIMARY KEY, payload TEXT)')
        stage.execute('CREATE INDEX chronology ON plays(ts,key)')
        for rows in pages(api, uid, after, source):
            if source == 'tautulli' and plex and (config.get('XP_BALANCED') or config.get('XP_PROTECT')):
                # O histórico informa os segundos vistos, não o tamanho do item.
                keys = [str(r.get('rating_key')) for r in rows if r.get('media_type') == 'episode'
                        and not r.get('runtime') and str(r.get('rating_key')).isdigit()]
                if keys:
                    # O cliente nativo já faz a busca de metadados em blocos.
                    info = native._detalhes(keys)
                    for item in rows:
                        length = info.get(str(item.get('rating_key')), {}).get('duracao')
                        if length:
                            item['runtime'] = length
            for item in rows:
                ts = Decimal(str(item['date']))
                seconds = Decimal(str(item['duration']))
                if seconds != int(seconds) or not (0 < ts < 253402300800 and 0 <= seconds <= 31_536_000):
                    raise ValueError('Reprodução inválida')
                if source == 'tautulli' and item.get('user_id') is not None and str(item['user_id']) != str(uid):
                    raise ValueError('Usuário incorreto')
                key = event_key(source, item)
                if ((config.get('XP_BALANCED') or config.get('XP_MISSIONS')) and
                        item.get('media_type') == 'episode' and not item.get('estimated')):
                    series = str(item.get('grandparent_rating_key') or '')
                    if series:
                        manifests.load(series, fetch)
                try:
                    stage.execute('INSERT INTO plays VALUES (?,?,?)', (float(ts), key, json.dumps(item, allow_nan=False)))
                except sqlite3.IntegrityError:
                    # Um deslocamento que repete uma linha pode ter pulado outra.
                    raise ValueError('Página repetida ou sobreposta') from None
        cursor = stage.execute('SELECT ts,key,payload FROM plays ORDER BY ts,key')
        yield source, cursor, manifests
