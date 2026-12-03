"""Credenciais de envio e configuração do webhook de um dispositivo GOWA."""
import base64
from urllib.parse import quote

import requests


def cabecalhos(credencial):
    headers = {"Content-Type": "application/json"}
    if credencial:
        if ':' in credencial:
            valor = base64.b64encode(credencial.encode()).decode('ascii')
            headers['Authorization'] = f'Basic {valor}'
        else:
            headers['Authorization'] = f'Bearer {credencial}'
    return headers


def aplicar_webhook(config, url):
    """Aplica o segredo salvo ao webhook do painel no dispositivo selecionado."""
    base = config['WHATSAPP_API_URL'].strip().rstrip('/')
    headers = cabecalhos((config.get('WHATSAPP_API_KEY') or '').strip())
    opcoes = dict(headers=headers, timeout=8, allow_redirects=False)
    dispositivo = (config.get('WHATSAPP_INSTANCE') or '').strip()
    try:
        if not dispositivo:
            lista = requests.get(f'{base}/devices', **opcoes)
            lista.raise_for_status()
            dispositivos = lista.json()['results']
            if not isinstance(dispositivos, list) or len(dispositivos) != 1:
                return 'Informe o ID do dispositivo GOWA em Instância / Sessão na subaba Assinatura.', 400
            dispositivo = dispositivos[0]['id']
        if not isinstance(dispositivo, str) or not dispositivo or dispositivo in ('.', '..'):
            return 'Confira o ID do dispositivo GOWA.', 400
        endpoint = f"{base}/devices/{quote(dispositivo, safe='')}/webhook"
        atual = requests.get(endpoint, **opcoes)
        atual.raise_for_status()
        dados = atual.json()['results']
        if not isinstance(dados, dict) or 'webhook_url' not in dados:
            raise ValueError('Formato inesperado do dispositivo')
        if dados['webhook_url'] and dados['webhook_url'] != url:
            return 'Este dispositivo já usa outro webhook. Confira o destino no GOWA antes de alterá-lo.', 409
        eventos = (dados.get('webhook_events') or '').strip()
        if eventos and 'message' not in (e.strip().lower() for e in eventos.split(',')):
            eventos += ',message'
        payload = dict(webhook_url=url, webhook_secret=config['WHATSAPP_WEBHOOK_SECRET'],
                       webhook_events=eventos if dados['webhook_url'] else 'message',
                       webhook_insecure_skip_verify=bool(dados.get('webhook_insecure_skip_verify')))
        resposta = requests.patch(endpoint, json=payload, **opcoes)
        resposta.raise_for_status()
        if resposta.status_code != 200 or resposta.json().get('code') != 'SUCCESS':
            raise ValueError('Resposta inesperada do GOWA')
    except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError):
        # O GOWA pode incluir o segredo no corpo da resposta.
        return ('Não foi possível aplicar o webhook. Confira a URL, as credenciais e se sua versão '
                'do GOWA aceita webhooks por dispositivo. Você também pode configurar o segredo manualmente.'), 502
    return 'Webhook e segredo aplicados ao dispositivo GOWA.', 200
