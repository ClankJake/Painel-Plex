"""Diagnóstico do boletim sem dados de assinantes ou respostas dos provedores."""
import logging
from time import monotonic
from uuid import uuid4

import requests


class LogBoletim(logging.LoggerAdapter):
    """A mesma identificação acompanha a geração e todos os canais da edição."""

    def __init__(self, origem):
        super().__init__(logging.getLogger(__name__), {})
        self.prefixo = f"Boletim semanal [{origem} {uuid4().hex[:8]}]"
        self.inicio = monotonic()

    def process(self, msg, kwargs):
        return f"{self.prefixo} {msg}", kwargs

    def duracao(self):
        return monotonic() - self.inicio


def motivo(erro):
    # Nunca interpolar a mensagem da exceção. Até o caminho da URL pode conter um token.
    codigo = getattr(erro, 'error_code', None)  # Telegram
    if codigo is None:
        codigo = getattr(getattr(erro, 'response', None), 'status_code', None)
    if type(codigo) is int and 300 <= codigo <= 599:
        dica = {
            400: 'confira os dados da solicitação',
            401: 'confira as credenciais',
            403: 'confira as permissões',
            404: 'confira o endereço ou destino',
            413: 'arquivo muito grande',
            429: 'limite de requisições atingido',
        }.get(codigo)
        return f'HTTP {codigo} ({dica})' if dica else f'HTTP {codigo}'
    if isinstance(erro, (requests.Timeout, TimeoutError)):
        return 'tempo de resposta esgotado'
    if isinstance(erro, requests.exceptions.SSLError):
        return 'falha na conexão TLS'
    if isinstance(erro, (requests.ConnectionError, ConnectionError)):
        return 'falha de conexão'
    return type(erro).__name__
