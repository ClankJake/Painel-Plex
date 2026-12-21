"""Diagnóstico persistente por perfil. Nunca serializa exceções da integração."""
import logging
from time import monotonic
from uuid import uuid4

from flask_babel import gettext as _
from requests.exceptions import Timeout
from sqlalchemy.exc import SQLAlchemyError

from ...models import UserProfile, XPSyncStatus, XPAccount

LOG = logging.getLogger(__name__)
FAILURES = ('temporary', 'permanent', 'configuration', 'unavailable')
CACHE = 'xp:monitor:v3'


def messages():
    return dict(tautulli=_('Tautulli indisponível.'), plex=_('Plex indisponível.'),
                jellyfin=_('Jellyfin indisponível.'), timeout=_('Tempo de espera esgotado.'),
                incomplete=_('Histórico incompleto. O marcador foi preservado.'),
                repeated=_('Página repetida ou sobreposta.'), metadata=_('Metadados ausentes.'),
                user=_('Usuário não encontrado na fonte.'), library=_('Biblioteca desconhecida.'),
                config=_('Verifique a configuração da API.'), write=_('Falha ao gravar a sincronização.'),
                invalid=_('Evento com dados inválidos.'), interrupted=_('Sincronização interrompida.'),
                invalid_history_time=_('Horário inválido no histórico. O marcador foi preservado.'),
                active=_('Há sessões em andamento.'))


def classify(error, source):
    if isinstance(error, SQLAlchemyError):
        return 'temporary', 'write'
    if isinstance(error, (Timeout, TimeoutError)) or isinstance(error.__cause__, (Timeout, TimeoutError)):
        return 'temporary', 'timeout'
    from .history import HistoryError
    if isinstance(error, HistoryError):
        if error.reason == 'invalid_history_time':
            return 'permanent', error.reason
        return 'temporary', {
            'repeated_page': 'repeated', 'overlapping_pages': 'repeated',
            'incomplete_page': 'incomplete', 'history_changed': 'incomplete',
            'invalid_activity_payload': 'incomplete', 'invalid_history_payload': 'incomplete',
            'user_mismatch': 'user', 'configuration_error': 'config', 'metadata_unavailable': 'metadata',
        }.get(error.reason, 'invalid')
    text = str(error).lower()
    if 'repetida' in text:
        return 'temporary', 'repeated'
    if any(x in text for x in ('incomplet', 'total ausente', 'histórico mudou', 'excesso de páginas')):
        return 'temporary', 'incomplete'
    if 'biblioteca' in text:
        return 'configuration', 'library'
    if 'conta plex' in text or 'usuário' in text:
        return 'configuration', 'user'
    if 'configurad' in text:
        return 'configuration', 'config'
    if 'metadado' in text:
        return 'temporary', 'metadata'
    if isinstance(error, (KeyError, ArithmeticError, TypeError, ValueError)) and not any(
            x in text for x in ('indisponível', 'histórico inválido', 'atividade do tautulli', 'playback reporting')):
        return 'temporary', 'invalid'
    return 'unavailable', source if source in ('plex', 'tautulli') else 'jellyfin'


class Attempt:
    def __init__(self, uid, now, c):
        self.uid, self.now = uid, now
        self.token = uuid4().hex
        self.start = monotonic()
        self.source = 'jellyfin' if c.get('MEDIA_SERVER_TYPE') == 'jellyfin' else 'tautulli'
        if c.get('XP_SOURCE') == 'plex':
            self.source = 'plex'
        self.counts = dict(scanned=0, new=0, duplicates=0, ignored=0, pending=0, units=0, missing=0)
        self.warning = None

    def begin(self, s):
        if not s.get(UserProfile, self.uid):
            return
        row = s.get(XPSyncStatus, self.uid)
        if not row:
            row = XPSyncStatus(media_user_id=self.uid, failures=0)
            s.add(row)
        elif row.attempted_at > self.now:
            return
        row.token, row.attempted_at, row.source = self.token, self.now, self.source
        row.state, row.code, row.counters = 'running', None, {}

    def finish(self, s, error=None):
        row = s.get(XPSyncStatus, self.uid)
        if not row:
            self.begin(s)
            s.flush()
            row = s.get(XPSyncStatus, self.uid)
        if not row or self.token != row.token:
            return
        if error is not None:
            row.state, row.code = classify(error, self.source)
            row.failures += 1
            self.counts.update(new=0, ignored=0, units=0)
            LOG.warning('XP %s %s (%s)', self.source, row.code, type(error).__name__)
        else:
            row.code = self.warning or ('active' if self.counts['pending'] else None)
            row.state, row.failures = 'warnings' if row.code else 'synced', 0
        row.source = self.source
        row.counters = dict(self.counts, ms=int((monotonic()-self.start)*1000))
        account = s.get(XPAccount, self.uid)
        if account:
            account.failure = row.code if error else None
