"""Sondas administrativas somente de leitura. Nenhum dado das contas na resposta."""
import requests
from flask_babel import gettext as _
from plexapi.exceptions import Unauthorized

from ..xp.history import page_count, session_owner, session_start, valid_snapshot
from .api_client import ProviderError, read_response


def diagnose(url, key, plex):
    results = []
    keys = []
    available = _('Disponível')
    incomplete = _('Disponível com dados incompletos')
    unexpected = _('Resposta inesperada')
    auth = _('Autenticação inválida')
    unavailable = _('Indisponível')
    timeout = _('Tempo limite excedido')

    def check(operation, probe):
        try:
            result = probe()
        except (requests.Timeout, TimeoutError):
            result = timeout
        except Unauthorized:
            result = auth
        except ProviderError as exc:
            if exc.reason == 'authentication_error' or exc.response.status_code in (401, 403):
                result = auth
            elif exc.reason in ('invalid_json', 'invalid_response'):
                result = unexpected
            else:
                result = unavailable
        except (ValueError, TypeError, KeyError):
            result = unexpected
        except Exception:
            result = unavailable
        results.append(dict(operation=operation, result=result))

    def query(command, **params):
        response = requests.get(url.rstrip('/') + '/api/v2', timeout=(3, 5), allow_redirects=False,
                                params=dict(params, cmd=command, apikey=key))
        return read_response(response)

    def activity():
        payload = query('get_activity')
        if not isinstance(payload, dict) or not isinstance(payload.get('sessions'), list):
            return unexpected
        if not valid_snapshot(payload):
            return incomplete
        for item in payload['sessions']:
            if not isinstance(item, dict) or not session_owner(item) or session_start(item) is None:
                return incomplete
        return available

    def history():
        data = query('get_history', start=0, length=1, grouping=0, include_activity=0,
                     order_column='date', order_dir='desc')
        if not isinstance(data, dict) or not isinstance(data.get('data'), list) or len(data['data']) > 1:
            return unexpected
        count = page_count(data, 'recordsFiltered')
        if not data['data']:
            return available if count == 0 else incomplete
        row = data['data'][0]
        if not isinstance(row, dict):
            return unexpected
        rating = str(row.get('rating_key'))
        if rating.isascii() and rating.isdigit() and 0 < len(rating) <= 18:
            keys.append(rating)
        if (not count or not keys or not session_owner(row) or not session_start(row)
                or not row.get('media_type') or not row.get('row_id') or not row.get('date')
                or not str(row.get('duration')).isdigit()):
            return incomplete
        return available

    def metadata():
        item = plex._detalhes(keys, strict=True).get(keys[0])
        return available if item and item.get('duracao') else incomplete

    def status():
        query('status')
        return available

    check('status', status)
    check('get_activity', activity)
    check('get_history', history)
    if keys and plex is not None:
        check('Plex · metadata', metadata)
    return results
