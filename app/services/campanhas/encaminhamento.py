"""Contrato de encaminhamento dos gateways JSON usados pelas campanhas."""
from dataclasses import dataclass
import json
import re
from urllib.parse import urlsplit

from ..notifier_manager import DEFAULT_TEMPLATES, WHATSAPP_CUSTOM_DEFAULT

# Somente campos conhecidos na raiz ou recipient.id são inferidos. Um gateway
# com outro contrato precisa declarar explicitamente o caminho, sem índices.
DIRETOS = {'phone', 'number', 'id', 'to', 'chatId', 'chat_id', 'recipient', 'jid', 'destination'}
METADADOS = {'metadata', 'meta', 'headers', 'context', 'attributes', 'message', 'body', 'text'}
COLETIVOS = {'recipients', 'phones', 'numbers', 'destinations', 'contacts', 'cc', 'bcc', 'group',
             'groupid', 'group_id', 'groups', 'channel', 'targets', 'chatids', 'chat_ids',
             'broadcast', 'receivers', 'users', 'addresses', 'mentions'}
ROTAS = {k.lower() for k in DIRETOS} | COLETIVOS | {
    'target', 'receiver', 'phone_number', 'phonenumber', 'recipient_id', 'recipientid', 'chat',
}


def _objeto(pares):
    dados = dict(pares)
    if len(dados) != len(pares) or any('{' in k or '}' in k for k in dados):
        raise ValueError
    return dados


def _valor(objeto, caminho):
    for chave in caminho:
        if not isinstance(objeto, dict):
            return None
        objeto = objeto.get(chave)
    return objeto


def _unico(objeto, caminho, nivel=0):
    if isinstance(objeto, list):
        return all(_unico(v, caminho, nivel+1) for v in objeto)
    if not isinstance(objeto, dict):
        return True
    for chave, valor in objeto.items():
        if caminho and chave == caminho[0]:
            if len(caminho) == 1:
                if not isinstance(valor, str):
                    return False
                continue
            if not _unico(valor, caminho[1:], nivel+1):
                return False
        elif chave.lower() in ROTAS and (caminho or not nivel or chave.lower() != 'id'):
            return False
        elif not _unico(valor, (), nivel+1):
            return False
    return True


@dataclass(frozen=True)
class Rota:
    caminho: tuple
    campo: str
    sufixo: str

    def resolver(self, contatos):
        valor = contatos.get(self.campo)
        return str(valor) + self.sufixo if valor else None

    def confere(self, payload, destino):
        return bool(destino and _valor(payload, self.caminho) == destino and _unico(payload, self.caminho))


def individual(config, canal):
    return (canal == 'webhook' and config.get('BULK_WEBHOOK_INDIVIDUAL') is True or
            canal == 'whatsapp' and str(config.get('WHATSAPP_PROVIDER')).strip().lower() == 'custom')


def rota(config, canal):
    """Falha fechada. A autorização explícita e o modelo devem concordar."""
    if not individual(config, canal):
        return None
    whatsapp = canal == 'whatsapp'
    url = config.get('WHATSAPP_API_URL' if whatsapp else 'WEBHOOK_URL')
    try:
        endereco = urlsplit((url or '').strip())
        host = (endereco.hostname or '').lower().rstrip('.')
        if (endereco.scheme not in ('https', 'http') or not host or endereco.username
                or any(host == h or host.endswith('.' + h) for h in
                       ('slack.com', 'slack-gov.com', 'discord.com', 'discordapp.com'))):
            return None
        modelo = ((config.get('WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE') or WHATSAPP_CUSTOM_DEFAULT) if whatsapp else
                  (config.get('WEBHOOK_BULK_MESSAGE_TEMPLATE') or DEFAULT_TEMPLATES['WEBHOOK_BULK_MESSAGE_TEMPLATE']))
        if not isinstance(modelo, str) or re.search(r'@(?:g\.us|newsletter)\b', modelo, re.I):
            return None
        obj = json.loads(modelo, object_pairs_hook=_objeto)
        if not isinstance(obj, dict) or '{message}' not in modelo:
            return None
        nome = config.get(f'BULK_{canal.upper()}_DESTINATION_PATH', '')
        if not isinstance(nome, str) or len(nome) > 128:
            return None
        if nome:
            if not re.fullmatch(r'[A-Za-z_][\w-]*(?:\.[A-Za-z_][\w-]*){0,7}', nome):
                return None
            caminho = tuple(nome.split('.'))
            if any(k.lower() in METADADOS | COLETIVOS for k in caminho):
                return None
        else:
            candidatos = DIRETOS.intersection(obj)
            if len(candidatos) != 1:
                return None
            chave = candidatos.pop()
            caminho = ('recipient', 'id') if isinstance(obj.get('recipient'), dict) else (chave,)
        valor = _valor(obj, caminho)
        if not isinstance(valor, str) or not _unico(obj, caminho):
            return None
        telefone = 'phone' if whatsapp else 'phone_number'
        formatos = {'{' + telefone + '}' + s: ('phone_number', s) for s in ('', '@s.whatsapp.net', '@c.us')}
        if not whatsapp and caminho[-1].lower() not in ('phone', 'number', 'phone_number', 'phonenumber', 'jid'):
            formatos.update({'{telegram_id}': ('telegram_id', ''), '{media_user_id}': ('media_user_id', '')})
        if valor in formatos and valor in modelo:
            return Rota(caminho, *formatos[valor])
    except (ValueError, TypeError, AttributeError, RecursionError):
        return None
