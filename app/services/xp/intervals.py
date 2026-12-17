"""União de intervalos semiabertos de reprodução medida, em segundos UTC."""
from bisect import bisect_left
from datetime import datetime, timezone


def epoch(at):
    return int(at.replace(tzinfo=timezone.utc).timestamp())


def instant(value):
    if isinstance(value, str) and 'T' in value:
        at = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return int((at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp())
    return int(float(value))


def window(item, at, seconds):
    start = instant(item.get('started') or epoch(at))
    end = instant(item.get('stopped') or start + seconds)
    if not 0 < start <= end < 253402300800 or end - start > 31_536_000:
        raise ValueError('Intervalo de reprodução inválido')
    return start, end


class Timeline:
    def __init__(self):
        self.spans = []

    def add(self, start, end):
        spans = self.spans
        i = bisect_left(spans, (start,))
        if i and spans[i-1][1] >= start:
            i -= 1
        j = i
        while j < len(spans) and spans[j][0] <= end:
            start = min(start, spans[j][0])
            end = max(end, spans[j][1])
            j += 1
        spans[i:j] = [(start, end)]

    def free(self, start, end, seconds):
        i = max(0, bisect_left(self.spans, (start,)) - 1)
        while seconds and start < end:
            a, b = self.spans[i] if i < len(self.spans) else (end, end)
            if a > start:
                stop = min(a, end, start + seconds)
                yield start, stop
                seconds -= stop - start
            start = max(start, b)
            i += 1
