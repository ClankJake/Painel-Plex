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


class HistoryError(ValueError):
    """O código é interno e nunca contém a resposta da fonte."""

    def __init__(self, reason, message=None):
        self.reason = reason
        super().__init__(message or reason)


def timestamp(value):
    """Segundos Unix do Tautulli. Reserva o último dia para o fim e o fuso."""
    if isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return seconds if 1 <= seconds < 253402214400 else None


def session_start(item):
    return timestamp(item.get('started')) or timestamp(item.get('date'))


def history_start(item):
    start = session_start(item)
    if start is None:
        # Uma resposta truncada admite nova leitura. Valores explicitamente
        # inválidos aguardam correção na fonte, sem repetir a mesma página.
        if all(item.get(key) in (None, '') for key in ('started', 'date')):
            raise HistoryError('invalid_history_payload')
        raise HistoryError('invalid_history_time')
    if item.get('stopped') is not None:
        # Uma data de fim não pode servir como início da mesma reprodução.
        stop = timestamp(item['stopped'])
        if stop is None or stop <= start:
            raise HistoryError('invalid_history_time')
        try:
            duration = float(item['duration'])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise HistoryError('invalid_history_payload') from None
        if duration > stop - start:
            raise HistoryError('invalid_history_time')
    return start


def session_owner(item):
    # O Plex usa IDs numéricos. Um identificador provisório não permite
    # atribuir a sessão com segurança a nenhuma das contas do lote.
    uid = str(item.get('user_id', '')).strip()
    if uid.isascii() and uid.isdecimal() and uid.lstrip('0'):
        return uid.lstrip('0')


def is_active(item):
    state = str(item.get('state') or '').strip().lower()
    if state and state not in ('stopped', 'completed', 'ended'):
        return True
    if item.get('stopped') in (0, '0', ''):
        return True
    # Uma chave de sessão provisória não é um identificador do histórico.
    saved = item.get('row_id') or item.get('history_id')
    return bool(item.get('session_key') and not item.get('stopped') and not state and
                (not saved or str(saved) in ('0', '-1', 'temp', 'null')))


class Activity:
    """Se a origem não delimita a janela, mantenha o marcador anterior."""

    def __init__(self, report=None):
        self.report = report
        self.earliest = None
        self.pending = set()
        self.incomplete = set()
        self.unidentified = set()
        self.unknown_start = set()
        self.recovering = set()

    def observe(self, item, *, anonymous=False, recovering=False):
        key = digest(item)
        if key in self.pending:
            return
        self.pending.add(key)
        if self.report:
            self.report.counts['pending'] += 1
        start = session_start(item) if isinstance(item, dict) else None
        if recovering:
            self.recovering.add(key)
        if start is None:
            self.unknown_start.add(key)
        if anonymous:
            self.unidentified.add(key)
        if start is None or anonymous:
            self.incomplete.add(key)
        if start is not None:
            self.earliest = min(self.earliest or start, start)

    def completed(self, rows, uid):
        for item in rows:
            if not item:
                raise HistoryError('invalid_history_payload')
            if is_active(item):
                owner = session_owner(item)
                if owner and owner != str(uid):
                    raise HistoryError('user_mismatch')
                if self.report and not owner and not session_start(item):
                    # Linha sem conta nem data no histórico de XP. Não pode
                    # servir de evidência para o fechamento de uma temporada.
                    raise HistoryError('invalid_session_start')
                self.observe(item, anonymous=owner is None)
                continue
            if item.get('user_id') is not None and str(item['user_id']) != str(uid):
                raise HistoryError('user_mismatch')
            if item.get('media_type') in ('episode', 'movie') and not item.get('removed'):
                # Uma linha truncada não é uma correção da evidência local.
                history_start(item)
                if item.get('duration') is None:
                    raise HistoryError('invalid_history_payload')
            yield item


def page_count(data, key):
    value = data.get(key)
    if value is None:
        return None
    text = str(value)
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        raise HistoryError('invalid_history_payload')
    return int(text)


def pages(api, uid, after, source, activity=None, metadata=None):
    activity = activity or Activity()
    start = 0
    totals = None
    fingerprints = set()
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
            raise HistoryError('invalid_history_payload')
        rows = data['data']
        if any(not isinstance(row, dict) for row in rows):
            raise HistoryError('invalid_history_payload')
        filtered = page_count(data, 'recordsFiltered')
        overall = page_count(data, 'recordsTotal')
        if totals is not None and totals != (filtered, overall):
            raise HistoryError('history_changed')
        totals = filtered, overall
        total = filtered if filtered is not None else overall
        if overall is not None and total > overall:
            raise HistoryError('invalid_history_payload')
        scanned = data.get('scanned', len(rows)) if source in ('plex', 'jellyfin') else len(rows)
        if type(scanned) is not int:
            raise HistoryError('invalid_history_payload')
        if activity.report:
            activity.report.counts['scanned'] += scanned
        start += scanned
        if not len(rows) <= scanned <= SIZE or (total is not None and (
                start > total or (start < total and scanned < SIZE))):
            raise HistoryError('incomplete_page')
        # O deslocamento e recordsFiltered incluem as linhas ativas que uma
        # versão antiga do servidor pode devolver mesmo com include_activity=0.
        if source == 'tautulli':
            fingerprint = digest(rows)
            if fingerprint in fingerprints:
                raise HistoryError('repeated_page')
            fingerprints.add(fingerprint)
            yield list(activity.completed(rows, uid))
        else:
            yield rows
        if source in ('plex', 'jellyfin') and data.get('past_window'):
            return
        if start == total or (total is None and scanned < SIZE):
            return
    raise HistoryError('page_limit')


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
        raise HistoryError('configuration_error')
    source = api.xp_source() if hasattr(type(api), 'xp_source') else 'tautulli'
    if report:
        report.source = source
    return api, source, native, plex


def valid_snapshot(snapshot):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('sessions'), list):
        return False
    count = snapshot.get('stream_count')
    return count is None or str(count) == str(len(snapshot['sessions']))


def index_activity(snapshot):
    """Valida a resposta global uma vez. None identifica sessões sem conta."""
    if not valid_snapshot(snapshot):
        raise HistoryError('invalid_activity_payload')
    grouped = {}
    for item in snapshot['sessions']:
        owner = session_owner(item) if isinstance(item, dict) else None
        grouped.setdefault(owner, []).append(item)
    return grouped


def prepare_pages(api, uid, source, since, report=None, *, snapshot=None, by_owner=None):
    activity = Activity(report)
    if source == 'tautulli' and hasattr(type(api), 'xp_activity'):
        # Consultar antes do histórico evita perder uma sessão que termine
        # entre os dois pedidos. O histórico normal exclui sessões ativas.
        if by_owner is None:
            by_owner = index_activity(api.xp_activity() if snapshot is None else snapshot)
        for owner in (str(uid), None):
            for item in by_owner.get(owner, ()):
                activity.observe(item, anonymous=owner is None)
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
                # A identidade legada é calculada sobre os campos originais.
                # O extrato, as janelas e as missões usam o mesmo início UTC.
                key = event_key(source, item)
                if source == 'tautulli':
                    start = history_start(item)
                    item = dict(item, started=start, date=start)
                ts = Decimal(str(item['date']))
                seconds = Decimal(str(item['duration']))
                if seconds != int(seconds) or not (0 < ts < 253402300800 and 0 <= seconds <= 31_536_000):
                    raise ValueError('Reprodução inválida')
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
        yield source, cursor, manifests, activity
