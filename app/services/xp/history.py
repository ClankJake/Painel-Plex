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
    if source == 'plex' and not native:
        # O nome do aparelho muda e /devices pode estar fora do ar.
        return 'plex-' + digest([item.get(k) for k in ('rating_key', 'media_type', 'date', 'device_id')])
    identity = native or [item.get(k) for k in (
        'rating_key', 'media_type', 'date', 'started', 'player', 'platform', 'session_key')]
    return digest([source, str(identity) if native else identity])


class Activity:
    """Limita o avanço da janela enquanto há uma sessão sem registro final."""
    earliest = None
    report = None

    def observe(self, item):
        start = float(item.get('started') or item.get('date') or 0)
        if not 0 < start < 253402300800:
            raise ValueError('Início de sessão inválido')
        if self.report:
            self.report.counts['pending'] += 1
        self.earliest = min(self.earliest or start, start)

    def completed(self, rows, uid):
        for item in rows:
            if item.get('user_id') is not None and str(item['user_id']) != str(uid):
                raise ValueError('Usuário incorreto')
            if str(item.get('state')).lower() in ('playing', 'paused', 'buffering'):
                self.observe(item)
                continue
            yield item


def pages(api, uid, after, source, activity=None, metadata=None):
    activity = activity or Activity()
    start = 0
    total = None
    previous = None
    for _ in range(100000):
        params = dict(user_id=uid, start=start, length=SIZE)
        if after:
            params['after'] = after
        if source == 'tautulli':
            data = api.get_history(**params, grouping=0, include_activity=0, order_column='date', order_dir='asc')
        else:
            if metadata is not None:
                params['metadata'] = metadata
            data = api.xp_page(source, **params)
        if not isinstance(data, dict) or data.get('unavailable') or not isinstance(data.get('data'), list):
            raise ValueError('Histórico inválido')
        rows = data['data']
        count = data.get('recordsFiltered')
        if count is not None:
            if not str(count).isdigit() or total not in (None, int(count)):
                raise ValueError('O histórico mudou durante a consulta')
            total = int(count)
        elif total is not None:
            raise ValueError('Total ausente')
        scanned = data.get('scanned', len(rows)) if source in ('plex', 'jellyfin') else len(rows)
        if activity.report:
            activity.report.counts['scanned'] += scanned
        start += scanned
        if not len(rows) <= scanned <= SIZE or (total is not None and (
                start > total or (start < total and scanned < SIZE))):
            raise ValueError('Página incompleta')
        # O deslocamento e recordsFiltered incluem as linhas ativas que uma
        # versão antiga do servidor pode devolver mesmo com include_activity=0.
        if source == 'tautulli':
            fingerprint = digest(rows)
            if fingerprint == previous:
                raise ValueError('Página repetida')
            previous = fingerprint
            yield list(activity.completed(rows, uid))
        else:
            yield rows
        if source in ('plex', 'jellyfin') and data.get('past_window'):
            return
        if start == total or (total is None and scanned < SIZE):
            return
    raise ValueError('Excesso de páginas')


def select_source(api, config, report=None):
    # Congela a escolha durante a paginação, inclusive se o administrador
    # trocar a fonte no meio da leitura.
    plex = native = None
    if hasattr(type(api), 'externa_ativa'):
        native = api.servidor
        plex = getattr(native, '_plex', None)
        choice = config.get('XP_SOURCE', 'auto')
        api = {'plex': api.servidor, 'tautulli': api.externa}.get(choice, api._fonte)
    if report and native is not None:
        report.source = 'plex' if api is native else 'tautulli'
    if api is None or getattr(api, 'is_configured', None) is False:
        raise ValueError('API não configurada')
    source = api.xp_source() if hasattr(type(api), 'xp_source') else 'tautulli'
    if report:
        report.source = source
    return api, source, native, plex


def prepare_pages(api, uid, source, since, report=None, *, snapshot=None):
    activity = Activity()
    activity.report = report
    if source == 'tautulli' and hasattr(type(api), 'xp_activity'):
        # Consultar antes do histórico evita perder uma sessão que termine
        # entre os dois pedidos. O histórico normal exclui sessões ativas.
        if snapshot is None:
            snapshot = api.xp_activity()
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get('sessions'), list):
            raise ValueError('Atividade do Tautulli inválida')
        for item in snapshot['sessions']:
            if str(item['user_id']) == uid:
                activity.observe(item)
    after = None
    if since:
        # "after" pode ser exclusivo e usar o fuso da máquina remota.
        after = (datetime.fromtimestamp(since, timezone.utc) - timedelta(days=1)).date().isoformat()
    return after, activity


@contextmanager
def history(api, uid, since, config, report=None):
    api, source, native, plex = select_source(api, config, report)
    from .collections import catalog, Manifests
    from .libraries import Libraries
    from .mission_rules import Policies
    policies = Policies(config)
    libraries = Libraries(api, native, source, config)
    fetch = catalog(plex, api._conn.api if source == 'reporting' else None)
    after, activity = prepare_pages(api, uid, source, since, report)
    # Arquivo temporário privado, removido ao fechar. A ordenação e a chave
    # única não precisam manter o histórico inteiro na memória do worker.
    with closing(sqlite3.connect('')) as stage:
        manifests = Manifests(stage)
        stage.execute('CREATE TABLE plays (ts REAL, key TEXT PRIMARY KEY, payload TEXT)')
        stage.execute('CREATE INDEX chronology ON plays(ts,key)')
        for rows in pages(api, uid, after, source, activity):
            libraries.resolve(rows)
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
                key = event_key(source, item)
                if ((config.get('XP_BALANCED') or policies.at(ts)) and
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
        yield source, cursor, manifests, activity.earliest
