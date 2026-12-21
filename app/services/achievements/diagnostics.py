"""Só códigos locais saem da integração. Nunca serializar mensagens de exceção."""
import hmac
import logging
import random
import sqlite3
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from email.utils import parsedate_to_datetime
from traceback import walk_tb

from filelock import Timeout
from flask import current_app
from plexapi.exceptions import Unauthorized
from requests import exceptions as http
from sqlalchemy.exc import OperationalError

from ..tautulli.api_client import ProviderError
from ..xp import UNIT
from ..xp.history import Activity, HistoryError, digest

log = logging.getLogger('achievements.sync')
TRANSIENT = {'provider_timeout', 'provider_connection_error', 'invalid_activity_payload',
             'invalid_history_payload', 'history_changed', 'incomplete_page', 'repeated_page',
             'overlapping_pages', 'conflicting_event', 'metadata_unavailable', 'invalid_json',
             'invalid_response', 'provider_error', 'temporary_error'}
OUTAGE = {'provider_timeout', 'provider_connection_error', 'provider_http_error',
          'invalid_json', 'invalid_response', 'provider_error'}


def retry_after(response):
    raw = getattr(response, 'headers', {}).get('Retry-After', '').strip()
    if not raw:
        return 0
    try:
        if raw.isascii() and raw.isdigit():
            return min(int(raw), 253402300799)
        return max(0, parsedate_to_datetime(raw).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def classify(exc, stage, status):
    if isinstance(exc, Timeout):
        return 'lock_timeout'
    if isinstance(exc, (sqlite3.OperationalError, OperationalError)):
        code = getattr(getattr(exc, 'orig', exc), 'sqlite_errorcode', 0)
        if (code & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            return 'database_busy'
        return 'database_error'
    if isinstance(exc, (TimeoutError, http.Timeout)):
        return 'provider_timeout'
    if isinstance(exc, (http.InvalidURL, http.InvalidSchema, http.MissingSchema)):
        return 'configuration_error'
    if isinstance(exc, (http.ConnectionError, ConnectionError)):
        return 'provider_connection_error'
    if status in (401, 403) or isinstance(exc, Unauthorized):
        return 'authentication_error'
    if status == 429:
        return 'rate_limited'
    if status and status >= 400:
        return 'provider_http_error'
    if isinstance(exc, (HistoryError, ProviderError)):
        return exc.reason
    if stage == 'metadata':
        return 'metadata_unavailable'
    if isinstance(exc, http.JSONDecodeError):
        return 'invalid_json'
    if isinstance(exc, http.RequestException):
        return 'provider_error'
    if isinstance(exc, ValueError) and stage in ('activity', 'history'):
        return 'invalid_' + stage + '_payload'
    if isinstance(exc, (OSError, RuntimeError)):
        return 'temporary_error'
    return 'unexpected_error'


@dataclass
class Attempt:
    job: str
    uid: str
    number: int = 1
    provider: str = 'local'
    stage: str = 'lock'
    page: int = 0
    started: float = field(default_factory=time.monotonic)
    activity: Activity | None = None

    def record(self, reason, exc=None, *, status=None, result='pending', retry=False):
        secret = current_app.secret_key
        key = secret.encode() if isinstance(secret, str) else secret
        ref = hmac.digest(key, ('achievements:' + self.uid).encode(), 'sha256').hex()[:16] if self.uid else '-'
        level = logging.INFO if result in ('recovered', 'deferred') else logging.WARNING
        log.log(level, 'job=%s user_ref=%s provider=%s stage=%s reason=%s exception=%s '
                'http=%s attempt=%d/2 page=%s elapsed_ms=%d retry=%s result=%s',
                self.job, ref, self.provider, self.stage, reason, type(exc).__name__ if exc else '-',
                status or '-', self.number, self.page or '-', (time.monotonic()-self.started)*1000,
                str(retry).lower(), result,
                extra={'repeat_group': (self.job, self.provider, self.stage, reason, type(exc).__name__, status, self.number, result)})
        if exc and log.isEnabledFor(logging.DEBUG):
            # Não incluir o código da linha, caminho, argumentos, locais nem a cadeia da exceção.
            frames = ['%s@%d' % (frame.f_code.co_name, line) for frame, line in walk_tb(exc.__traceback__)]
            log.debug('job=%s user_ref=%s reason=%s frames=%s', self.job, ref, reason, ' > '.join(frames))


class Recovery:
    """Uma repetição por conta e um orçamento de espera para o lote inteiro."""

    def __init__(self, previous):
        self.until = previous.get('retry_at', 0)
        self.blocked = self.until > time.time()
        self.streak = 0
        self.budget = 1.0

    def decide(self, exc, attempt, causes):
        response = getattr(exc, 'response', None)
        status = getattr(response, 'status_code', None)
        reason = classify(exc, attempt.stage, status)
        causes[reason] += 1
        transient = reason in TRANSIENT or reason == 'rate_limited' or (
            reason == 'provider_http_error' and (status == 408 or 500 <= status < 600))
        category = 'temporary' if transient else 'permanent'
        if reason in ('database_busy', 'lock_timeout', 'concurrent_update'):
            category = 'deferred'
        elif reason == 'provider_timeout':
            category = 'timeouts'
        self.streak = self.streak + 1 if transient and reason in OUTAGE else 0
        requested = delay = retry_after(response)
        if not delay and status == 429:
            delay = 30
        if not delay and transient and reason in OUTAGE:
            delay = min(0.5, 0.05 * 2**min(4, self.streak-1)) + random.uniform(0, 0.05)
        retry = transient and attempt.number == 1
        if reason in ('configuration_error', 'authentication_error') or self.streak >= 3:
            self.blocked = True
        if requested or status == 429:
            self.until = time.time() + delay
            if delay > self.budget or not retry:
                self.blocked = True
        if attempt.stage == 'activity' and not retry:
            self.blocked = True
        retry = retry and not self.blocked
        attempt.record(reason, exc, status=status, retry=retry,
                       result='retry' if retry else 'deferred' if category == 'deferred' else 'failed')
        if retry and delay and self.budget:
            wait = min(delay, self.budget)
            time.sleep(wait)
            self.budget -= wait
        return category, (reason, attempt.provider, attempt.stage, attempt.page) if retry else None


class Batch:
    """Só totais e referências internas persistem no registro da tarefa."""

    def __init__(self, job):
        self.job = job
        self.counts = Counter(dict.fromkeys((
            'found', 'changed', 'unchanged', 'inactive', 'excluded', 'deferred', 'timeouts',
            'temporary', 'permanent', 'retries', 'recovered', 'queries', 'received', 'new',
            'corrected', 'invalidated', 'medals', 'units', 'archived', 'events', 'pending_events',
            'incomplete_sessions', 'active_sessions', 'unidentified_sessions',
            'unknown_starts', 'recovery_events'), 0))
        self.causes = Counter()
        self.failures = []
        self.postponed = []
        self.observed = set()
        # A lista de contas só existe em memória durante este lote.
        self.retention_users = set()
        self.remote_success = False
        self.offline = self.fatal = False
        self.start = time.monotonic()

    @property
    def retention_blocked(self):
        return bool(self.counts['unidentified_sessions'] or self.causes['database_error']
                    or self.causes['database_busy'])

    def failure(self, uid, category):
        self.counts[category] += 1
        target = self.postponed if category == 'deferred' else self.failures
        target.append(digest(uid))

    def pending(self, attempt):
        activity = attempt.activity
        if not activity:
            return
        # As sessões sem conta aparecem em todos os perfis do snapshot.
        new = activity.pending - self.observed
        self.observed.update(new)
        self.counts['pending_events'] += len(new)
        # pending_events inclui as sessões em curso por compatibilidade.
        self.counts['incomplete_sessions'] += len(new & activity.incomplete)
        self.counts['active_sessions'] += len(new - activity.incomplete - activity.recovering)
        self.counts['unidentified_sessions'] += len(new & activity.unidentified)
        self.counts['unknown_starts'] += len(new & activity.unknown_start)
        self.counts['recovery_events'] += len(new & activity.recovering)
        for reason, keys in [('unidentified_session', activity.unidentified),
                             ('invalid_session_start', activity.unknown_start - activity.unidentified)]:
            if affected := len(new & keys):
                self.causes[reason] += affected
                ref = '' if reason == 'unidentified_session' else attempt.uid
                replace(attempt, uid=ref, provider='tautulli', stage='activity', page=0).record(
                    reason, result='deferred')

    def finish(self, retry_at):
        counts = self.counts
        counts['elapsed_ms'] = round((time.monotonic()-self.start)*1000)
        counts['failed'] = len(self.failures)
        counts['processed'] = counts['changed'] + counts['unchanged']
        pending = bool(self.failures or self.postponed or counts['incomplete_sessions'] or counts['recovery_events'])
        if self.fatal:
            outcome = 'partial' if counts['processed'] else 'failed'
        elif retry_at > time.time():
            outcome = 'waiting'
        elif self.offline:
            outcome = 'offline'
        elif self.failures:
            outcome = 'partial' if counts['processed'] else 'failed'
        else:
            outcome = 'pending' if pending else 'completed'
        log.info('Processamento de conquistas finalizado job=%s result=%s found=%d processed=%d '
                 'inactive=%d excluded=%d deferred=%d temporary=%d timeouts=%d permanent=%d '
                 'retries=%d recovered=%d pending_events=%d active_sessions=%d incomplete_sessions=%d '
                 'unidentified_sessions=%d unknown_starts=%d recovery_events=%d archived=%d '
                 'events=%d medals=%d xp=%s elapsed_ms=%d reasons=%s',
                 self.job, outcome, counts['found'], counts['processed'], counts['inactive'],
                 counts['excluded'], counts['deferred'], counts['temporary'], counts['timeouts'],
                 counts['permanent'], counts['retries'], counts['recovered'], counts['pending_events'],
                 counts['active_sessions'], counts['incomplete_sessions'], counts['unidentified_sessions'],
                 counts['unknown_starts'], counts['recovery_events'], counts['archived'], counts['events'],
                 counts['medals'], counts['units']/UNIT, counts['elapsed_ms'], dict(self.causes))
        return dict(counts, failures=self.failures, postponed=self.postponed, offline=self.offline,
                    pending=pending, reasons=self.causes, outcome=outcome, retry_at=retry_at)
