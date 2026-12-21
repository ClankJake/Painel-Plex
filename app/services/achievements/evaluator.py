"""Métricas exclusivas das conquistas. Nunca altera as linhas de estatísticas."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import isfinite
from unicodedata import normalize as unicode_normalize

from ..xp.history import event_key
from ..xp.intervals import Timeline, epoch, instant
from .definitions import number


def integer(value):
    if isinstance(value, bool) or not float(value).is_integer():
        raise ValueError
    return int(float(value))


def director_name(value):
    if not isinstance(value, str):
        return None
    name = ' '.join(unicode_normalize('NFKC', value).casefold().split())
    if name in ('unknown', 'n/a', 'n/d', 'null', 'none', 'desconhecido', 'sem diretor'):
        return None
    return name if any(ch.isalpha() for ch in name) else None


def duration_hint(item):
    """Zero é ausência. Uma duração malformada exige confirmação independente."""
    unreliable = False
    for key in ('runtime', 'media_duration'):
        value = item.get(key)
        if value is None:
            continue
        try:
            seconds = integer(value)
        except (ValueError, TypeError, OverflowError):
            unreliable = True
            continue
        if 0 < seconds <= 86400:
            return seconds, False
        if seconds:
            unreliable = True
    return 0, unreliable


def normalize(item, source):
    kind = item.get('media_type')
    key = item.get('rating_key')
    if (kind not in ('movie', 'episode') or not isinstance(key, (str, int)) or isinstance(key, bool)
            or str(key).strip().lower() in ('', '0', 'none', 'null', '-1')
            or len(str(key)) > 128
            or any(item.get(k) for k in ('removed', 'estimated', 'is_extra', 'extra_type',
                                         'is_trailer', 'extraType', 'trailer'))
            or item.get('state') in ('playing', 'paused', 'buffering')):
        return None
    try:
        raw_start = item.get('started')
        if not raw_start or (source == 'tautulli' and raw_start == '0'):
            raw_start = item['date']
        if isinstance(raw_start, bool):
            return None
        start = instant(raw_start)
        seconds = integer(item['duration'])
        stop = instant(item['stopped']) if item.get('stopped') is not None else start + seconds
        if not (0 < seconds <= 86400 and 0 < start < stop < 253402214400 and seconds <= stop - start):
            return None
        runtime, unreliable = duration_hint(item)
        percent = item.get('percent_complete')
        if isinstance(percent, bool):
            return None
        if percent is not None:
            percent = float(percent)
            if not isfinite(percent) or not 0 <= percent <= 100:
                return None
        offset = item.get('view_offset')
        milliseconds = integer(offset) if offset is not None else None
        position = milliseconds // 1000 if milliseconds is not None else None
        if position is not None and (position < 0 or runtime and position > runtime):
            return None
        # O histórico pode zerar o marcador de retomada ao concluir. Só
        # reconstruímos o extremo da mídia com confirmação e duração real.
        # O tempo líquido e a união de trechos continuam obrigatórios.
        reset = (source in ('tautulli', 'reporting') and position == 0
                 and milliseconds == 0 and percent == 100 and item.get('watched_status') in (1, '1'))
        if reset and runtime:
            position = runtime
        eid = event_key(source, item)
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    year = str(item.get('year'))
    directors = item.get('directors')
    added = str(item.get('added_at'))
    # A projeção usa [] e o próprio ID como padrões. Não os confundir com
    # uma lista vazia confirmada nem com uma referência enviada pela fonte.
    missing = []
    if not isinstance(directors, list) or (directors and not any(
            isinstance(d, str) and d.strip() for d in directors)):
        missing.append('directors')
    if not (item.get('reference_id') or item.get('session_key')):
        missing.append('reference')
    if item.get('watched_status') is None and milliseconds in (None, 0):
        missing.append('watched_status')
    flags = {}
    if reset:
        flags['position_reset' if runtime else 'reset_confirmed'] = True
    if unreliable:
        flags['requires_runtime'] = True
    return dict(_missing=missing, id=eid, media=str(key).strip(), kind=kind, start=start, seconds=seconds,
                runtime=runtime, **flags,
                percent=percent, position=position, stop=stop, source=source,
                reference=str(item.get('reference_id') or item.get('session_key') or eid),
                year=int(year) if year.isdecimal() and len(year) == 4 else None,
                directors=[d.strip() for d in directors if isinstance(d, str) and d.strip()]
                if isinstance(directors, list) else [],
                added=int(added) if added.isdecimal() and len(added) <= 12 else None)


def merge_evidence(previous, incoming):
    """Mescla uma linha já isolada por conta e servidor pela transação."""
    row = incoming.copy()
    missing = row.pop('_missing', ())
    fallback = row.pop('_fallback', ())
    if row.get('invalid'):
        return row
    if previous and not previous.get('invalid') and not previous.get('archived') and all(
            previous.get(k) == row[k] for k in ('id', 'source', 'kind', 'media', 'start')):
        for field in fallback:
            if previous[field] or field == 'directors' and previous.get('directors_confirmed'):
                row[field] = previous[field]
        if not row['runtime']:
            row['runtime'] = previous['runtime']
            if previous.get('requires_runtime'):
                row['requires_runtime'] = True
        for field in ('year', 'added'):
            if not row[field]:
                row[field] = previous[field]
        for field in ('directors', 'reference'):
            if field in missing:
                row[field] = previous[field]
        # O ponto final e a confirmação pertencem à sessão medida, não ao
        # título. Uma correção de tempo não herda a conclusão anterior.
        if (previous['seconds'] == row['seconds'] and previous['stop'] == row['stop']
                and previous['reference'] == row['reference']):
            if row['percent'] is None:
                row['percent'] = previous['percent']
            if row['position'] is None:
                row['position'] = previous['position']
            if ((previous.get('reset_confirmed') or previous.get('position_reset'))
                    and 'watched_status' in missing and row['percent'] == 100
                    and row['position'] in (0, previous['position'])):
                row['reset_confirmed'] = True
        if 'directors' in missing and previous.get('directors_confirmed'):
            row['directors_confirmed'] = True
    if 'directors' not in missing and not row['directors']:
        row['directors_confirmed'] = True
    if row['runtime']:
        row.pop('requires_runtime', None)
        if row.pop('reset_confirmed', False):
            row['position'] = row['runtime']
            row['position_reset'] = True
        # Playback Reporting calcula a porcentagem com a duração do catálogo.
        if row['source'] == 'reporting':
            row['percent'] = min(100, row['seconds'] * 100 // row['runtime'])
        if row['position'] is not None and row['position'] > row['runtime']:
            return dict(id=row['id'], source=row['source'], start=row['start'], invalid='invalid',
                        requires_runtime=True)
    return row


def split_days(start, end, zone):
    while start < end:
        local = datetime.fromtimestamp(start, zone)
        midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), zone)
        stop = min(end, int(midnight.timestamp()))
        yield local.date(), stop - start
        start = stop


def completion(row, spans, threshold, safety, positions, elapsed, upper, strict=False):
    """Segundo efetivamente assistido que completou a meta, ou o último confirmado."""
    ts, seconds, runtime = row['start'], row['seconds'], row['runtime']
    stop = row.get('stop', ts + seconds)
    media = row['kind'], row['media']
    percent = row['percent']
    net = sum(b-a for a, b in spans)
    position = row['position']
    if not runtime:
        # Relaxar a regra não transforma pendências antigas em novos créditos.
        if strict or row.get('requires_runtime'):
            return None
        # Percentual e posição são indícios, não tempo medido. Uma posição
        # incompatível com o tempo líquido exige recuperar a duração real.
        # No Playback Reporting a porcentagem depende do próprio runtime.
        # No Tautulli a posição pode estar ausente. Quando presente, rejeita
        # tanto um salto para a frente quanto um marcador muito recuado.
        if (row.get('source', 'tautulli') != 'tautulli' or stop > upper or net < safety
                or percent is None or percent * net < threshold * seconds
                or (position is not None and (position * threshold > net * 100
                                              or net * threshold > position * 100))):
            return None
        return stop - 1

    needed = (threshold * runtime + 99) // 100
    key = media, runtime
    reference = key, row['reference']
    reached = None
    if position is not None:
        offset = position - stop
        coverage = positions[key]
        watched = sum(b-a for a, b in coverage.spans)
        for a, b in spans:
            lo, hi = max(0, a+offset), min(runtime, b+offset)
            if hi <= lo:
                continue
            for first, last in coverage.free(lo, hi, hi-lo):
                if watched < needed <= watched + last-first:
                    reached = first - offset + needed-watched - 1
                watched += last-first
            coverage.add(lo, hi)
    else:
        watched = elapsed[reference]
        for a, b in spans:
            if watched < needed <= watched + b-a:
                reached = a + needed-watched - 1
            watched += b-a
        elapsed[reference] = watched
    if watched < needed or (percent is not None and percent < threshold):
        return None
    if reached is None or stop != ts + seconds:
        if stop > upper:
            return None
        reached = stop - 1
    # Uma nova reprodução integral pode concluir o mesmo título em outro ciclo.
    positions.pop(key, None)
    elapsed.pop(reference, None)
    return reached


def metrics(rows, start, end, config, zone):
    """A sessão pertence ao início local. A conclusão pertence ao instante da meta."""
    threshold = number(config, 'COMPLETION_PERCENT', 85, high=100)
    strict = config.get('ACHIEVEMENT_STRICT_COMPLETION') is True
    safety = number(config, 'UNKNOWN_SECONDS', 900, low=60, high=86400)
    minimum = number(config, 'SESSION_MINUTES', 15, high=1440) * 60
    opening = number(config, 'OWL_START', 2, low=0, high=23)
    closing = number(config, 'OWL_END', 5, low=0, high=24)
    hours = number(config, 'PIONEER_WINDOW_HOURS', 48)
    lower, upper = epoch(start), epoch(end) + bool(end.microsecond)
    timeline = Timeline()
    sessions = defaultdict(list)
    completed, decades, pioneers = set(), set(), set()
    daily, directors, elapsed = Counter(), Counter(), Counter()
    positions = defaultdict(Timeline)
    owls = 0
    for row in rows:
        if row.get('invalid'):
            continue
        ts, seconds = row['start'], row['seconds']
        stop = row.get('stop', ts + seconds)
        # Pausas sem posição temporal confiável ficam no início, nunca
        # antecipamos tempo assistido para uma janela encerrada.
        first, last = stop-seconds, min(stop, upper)
        if first >= last:
            continue
        spans = list(timeline.free(first, last, seconds))
        timeline.add(first, last)
        if not spans:
            continue
        media = row['kind'], row['media']
        session = media, row['reference']
        if last > lower:
            sessions[session].extend(spans)
        at = completion(row, spans, threshold, safety, positions, elapsed, upper, strict)
        if at is None or not lower <= at < upper:
            continue
        if row['added'] and 0 < row['added'] <= ts <= row['added'] + hours * 3600:
            pioneers.add(media)
        if media in completed:
            continue
        completed.add(media)
        if row['kind'] == 'movie':
            if row['year'] and 1888 <= row['year'] <= datetime.fromtimestamp(at, zone).year:
                decades.add(row['year'] // 10)
            directors.update({director_name(d) for d in row['directors']} - {None})
    for spans in sessions.values():
        if sum(b - a for a, b in spans) < minimum:
            continue
        for a, b in spans:
            for day, duration in split_days(max(a, lower), min(b, upper), zone):
                daily[day] += duration
        first = spans[0][0]
        hour = datetime.fromtimestamp(first, zone).hour
        inside = opening <= hour < closing if opening <= closing else hour >= opening or hour < closing
        if first >= lower and inside:
            owls += 1
    weekend = sum(seconds for day, seconds in daily.items() if day.weekday() >= 5)
    movies = sum(kind == 'movie' for kind, _ in completed)
    return dict(weekend_seconds=weekend, movie_marathon=movies, series_binger=len(completed) - movies,
                time_traveler=len(decades), director_fan=max(directors.values(), default=0),
                pioneer=len(pioneers), night_owl=owls, active_days=len(daily),
                weekend_warrior=weekend / sum(daily.values()) if daily else 0)
