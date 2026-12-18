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
        raw_start = item.get('started') or item['date']
        if isinstance(raw_start, bool):
            return None
        start = instant(raw_start)
        seconds = integer(item['duration'])
        stop = instant(item['stopped']) if item.get('stopped') is not None else start + seconds
        if not (0 < seconds <= 86400 and 0 < start < stop < 253402214400 and seconds <= stop - start):
            return None
        runtime = integer(item.get('runtime') or item.get('media_duration') or 0)
        percent = item.get('percent_complete')
        if isinstance(percent, bool):
            return None
        if percent is not None:
            percent = float(percent)
            if not isfinite(percent) or not 0 <= percent <= 100:
                return None
        if runtime < 0 or runtime > 86400:
            return None
        offset = item.get('view_offset')
        position = integer(offset) // 1000 if offset is not None else None
        if position is not None and (position < 0 or runtime and position > runtime):
            return None
        eid = event_key(source, item)
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    year = str(item.get('year'))
    directors = item.get('directors')
    added = str(item.get('added_at'))
    return dict(id=eid, media=str(key).strip(), kind=kind, start=start, seconds=seconds,
                runtime=runtime, percent=percent, position=position,
                reference=str(item.get('reference_id') or item.get('session_key') or eid),
                year=int(year) if year.isdecimal() and len(year) == 4 else None,
                directors=[d.strip() for d in directors if isinstance(d, str) and d.strip()]
                if isinstance(directors, list) else [],
                added=int(added) if added.isdecimal() and len(added) <= 12 else None)


def split_days(start, end, zone):
    while start < end:
        local = datetime.fromtimestamp(start, zone)
        midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), zone)
        stop = min(end, int(midnight.timestamp()))
        yield local.date(), stop - start
        start = stop


def metrics(rows, start, end, config, zone):
    """A sessão pertence ao início local. O tempo é dividido à meia-noite."""
    threshold = number(config, 'COMPLETION_PERCENT', 85, high=100)
    minimum = number(config, 'SESSION_MINUTES', 15, high=1440) * 60
    opening = number(config, 'OWL_START', 2, low=0, high=23)
    closing = number(config, 'OWL_END', 5, low=0, high=24)
    hours = number(config, 'PIONEER_WINDOW_HOURS', 48)
    # Evidências têm precisão de segundos. A avaliação no último instante
    # de um dia ainda inclui o segundo que começa às 23h59min59s.
    lower, upper = epoch(start), epoch(end) + bool(end.microsecond)
    timeline = Timeline()
    sessions = defaultdict(list)
    completed, decades, pioneers = set(), set(), set()
    daily, directors, elapsed = Counter(), Counter(), Counter()
    positions = defaultdict(Timeline)
    owls = 0
    for row in rows:
        ts, seconds = row['start'], row['seconds']
        if ts >= upper or ts + seconds <= lower:
            continue
        spans = list(timeline.free(ts, ts + seconds, seconds))
        timeline.add(ts, ts + seconds)
        net = sum(b - a for a, b in spans)
        if not net:
            continue
        media = row['kind'], row['media']
        session = media, row['reference']
        sessions[session].extend(spans)
        if ts < lower or (media in completed and media in pioneers):
            continue
        # Sem duração total confiável, percentuais de duas sessões não se somam.
        percent = row['percent']
        runtime = row['runtime']
        if runtime:
            if row['position'] is not None:
                # O Tautulli informa a posição final em milissegundos. Trechos
                # repetidos do mesmo conteúdo não comprovam uma retomada.
                coverage = positions[media, runtime]
                for a, b in spans:
                    offset = row['position'] - seconds - ts
                    if b + offset > 0:
                        coverage.add(max(0, a + offset), b + offset)
                watched = sum(b-a for a, b in coverage.spans)
            else:
                # Sem posição, só consolidamos trechos da mesma reprodução.
                elapsed[session, runtime] += net
                watched = elapsed[session, runtime]
            if watched * 100 < threshold * runtime or (percent is not None and percent < threshold):
                continue
        elif percent is None or percent * net < threshold * seconds:
            continue
        if row['added'] and 0 < row['added'] <= ts <= row['added'] + hours * 3600:
            pioneers.add(media)
        if media in completed:
            continue
        completed.add(media)
        if row['kind'] == 'movie':
            if row['year'] and 1888 <= row['year'] <= datetime.fromtimestamp(ts, zone).year:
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
