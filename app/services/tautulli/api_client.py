import logging
from contextlib import contextmanager
from contextvars import ContextVar
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from typing import Dict, Any, Optional
from requests.exceptions import RequestException, ConnectionError, Timeout

from flask_babel import gettext as _
from app.config import load_or_create_config

logger = logging.getLogger(__name__)

# Apenas durante o lote. A política normal de retries das outras chamadas
# continua no adaptador compartilhado, inclusive em outras threads.
_batch_session = ContextVar('tautulli_batch_session', default=None)


@contextmanager
def batch_requests():
    with requests.Session() as session:
        session.headers.update({'User-Agent': 'PainelPlex/1.0'})
        token = _batch_session.set(session)
        try:
            yield
        finally:
            _batch_session.reset(token)


class ProviderError(RequestException):
    def __init__(self, reason, response):
        self.reason = reason
        message = _('chave inválida') if reason == 'authentication_error' else reason
        super().__init__(message, response=response)


def read_response(response):
    try:
        response.raise_for_status()
    except requests.HTTPError:
        raise ProviderError('provider_http_error', response) from None
    try:
        payload = response.json()
    except ValueError:
        raise ProviderError('invalid_json', response) from None
    envelope = payload.get('response') if isinstance(payload, dict) else None
    if not isinstance(envelope, dict) or envelope.get('result') not in ('success', 'error'):
        raise ProviderError('invalid_response', response)
    if envelope['result'] == 'error':
        message = str(envelope.get('message', '')).casefold()
        auth = any(word in message for word in ('api key', 'apikey', 'chave inválida', 'unauthorized', 'authentication'))
        raise ProviderError('authentication_error' if auth else 'provider_error', response)
    return envelope.get('data')


class TautulliApiClient:
    """Cliente robusto para realizar chamadas diretas e otimizadas à API do Tautulli."""

    def __init__(self):
        self.base_url: Optional[str] = None
        self.api_key: Optional[str] = None
        self.is_configured: bool = False

        # Inicia uma sessão HTTP partilhada para Connection Pooling
        self.session = self._create_resilient_session()
        self.reload_config()

    def _create_resilient_session(self) -> requests.Session:
        """Cria uma sessão HTTP com reaproveitamento de conexões (Pooling) e Retries."""
        session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"]
        )
        # Permite manter até 10 conexões abertas com o Tautulli para respostas instantâneas
        adapter = HTTPAdapter(max_retries=retry_strategy, pool_connections=10, pool_maxsize=10)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session.headers.update({'User-Agent': 'PainelPlex/1.0'})
        return session

    def reload_config(self) -> None:
        """Recarrega a configuração do Tautulli a partir da base de dados."""
        config = load_or_create_config()
        self.base_url = config.get("TAUTULLI_URL", "").rstrip('/')
        self.api_key = config.get("TAUTULLI_API_KEY")
        self.is_configured = bool(self.base_url and self.api_key)

        if self.is_configured:
            logger.info("Configuração do TautulliApiClient carregada com sucesso.")
        elif self.base_url or self.api_key:
            # Meio preenchido é um engano, e vale o aviso: falta-lhe uma metade.
            em_falta = "o URL" if not self.base_url else "a chave de API"
            logger.warning(f"Configuração do Tautulli incompleta: falta {em_falta}.")
        else:
            # 🔇 Em branco é uma escolha legítima — num painel Jellyfin o
            # Tautulli nem sequer se aplica, e num painel Plex o histórico e os
            # aparelhos passam a ser lidos do próprio servidor. Isto era um
            # WARNING em cada arranque a dizer que estava tudo bem.
            logger.debug("Tautulli não configurado: o painel lê o histórico do próprio servidor de média.")

    def _make_request(self, params: Dict[str, Any], method: str = 'GET', data: Optional[Any] = None, timeout: int = 10) -> Any:
        """
        Executa uma requisição resiliente para a API do Tautulli.
        """
        if not self.is_configured:
            raise ValueError(_("As configurações do Tautulli (URL, Chave de API) estão incompletas."))

        api_url = f"{self.base_url}/api/v2"
        params['apikey'] = self.api_key

        session = _batch_session.get() or self.session
        try:
            if method.upper() == 'GET':
                response = session.get(api_url, params=params, timeout=timeout)
            elif method.upper() == 'POST':
                response = session.post(api_url, params=params, data=data, timeout=timeout)
            else:
                raise ValueError('Método HTTP não suportado')
        except RequestException as exc:
            # Os consumidores legados podem mostrar a mensagem. Preservar
            # o tipo e o HTTP para o diagnóstico, nunca a URL com apikey.
            exc.args = (_("Falha de comunicação com o servidor Tautulli."),)
            raise exc from None
        return read_response(response)

    # --- MÉTODOS DA API PÚBLICA ---

    def get_notifier_config(self, notifier_id: int) -> Any:
        return self._make_request({"cmd": "get_notifier_config", "notifier_id": notifier_id})

    def set_notifier_config(self, notifier_id: int, config_data: Any) -> Any:
        return self._make_request(params={"cmd": "set_notifier_config", "notifier_id": notifier_id}, method='POST', data=config_data)

    def xp_libraries(self):
        return self._make_request({"cmd": "get_libraries"}, timeout=20)

    def xp_activity(self):
        return self._make_request({"cmd": "get_activity"}, timeout=20)

    def get_history(self, **kwargs) -> Any:
        params = {"cmd": "get_history", "length": 10000}
        params.update(kwargs)
        # Um timeout maior (20s) é necessário aqui porque histórico extenso pode demorar a gerar no Tautulli
        return self._make_request(params, timeout=20)

    def get_recently_added(self, **kwargs) -> Any:
        params = {"cmd": "get_recently_added"}
        params.update(kwargs)
        return self._make_request(params)

    def get_metadata(self, rating_key: str) -> Any:
        return self._make_request({"cmd": "get_metadata", "rating_key": rating_key})

    def image_payload(self, thumb: Optional[str], width: int = 300, height: int = 450) -> Optional[str]:
        """O `<prefixo>:<caminho>` que o proxy de imagens do painel entende.

        Vive aqui porque o prefixo é conhecimento da FONTE: quem agrega as
        estatísticas não tem de saber que estas capas se vão buscar ao Tautulli.
        Era o que faltava para a mesma agregação servir outro servidor — a
        alternativa seria um `if` por marca em cada sítio que mostra uma capa.
        """
        if not thumb:
            return None
        return f"tautulli:/pms_image_proxy?img={thumb}&width={width}&height={height}"

    # --- TESTE E VALIDAÇÃO ---

    @staticmethod
    def test_connection(url: str, api_key: str) -> Dict[str, Any]:
        """Testa uma ligação com credenciais temporárias do ecrã de configurações."""
        if not url or not api_key:
            return {'success': False, 'message': _('A URL e a Chave da API são obrigatórias.')}

        try:
            api_url = f"{url.rstrip('/')}/api/v2"

            # Como é um teste isolado e único, usa requests base sem polling para testar a rota "crua"
            response = requests.get(
                api_url,
                params={"apikey": api_key, "cmd": "status"},
                headers={'User-Agent': 'PainelPlex/1.0'},
                timeout=10
            )
            read_response(response)
            return {'success': True, 'message': _('Conexão com Tautulli bem-sucedida!')}
        except ProviderError as exc:
            if exc.reason == 'authentication_error' or exc.response.status_code in (401, 403):
                return {'success': False, 'message': _('chave inválida')}
            return {'success': False, 'message': _('Não foi possível testar a conexão com o Tautulli.')}
        except ConnectionError:
            return {'success': False, 'message': _('Falha de conexão. Verifique a URL e se o servidor Tautulli está online e sem bloqueios de rede.')}
        except Timeout:
            return {'success': False, 'message': _('A conexão expirou. O servidor pode estar sobrecarregado ou offline.')}
        except Exception:
            return {'success': False, 'message': _('Não foi possível testar a conexão com o Tautulli.')}
