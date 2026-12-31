"""Transporte sequencial sem repetir POST de resultado incerto."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.cookiejar import DefaultCookiePolicy
import math
import random
from uuid import NAMESPACE_URL, uuid5

import requests
from telebot.apihelper import ApiTelegramException

from ... import extensions as ext
from .. import web_push, boletim_whatsapp
from ..notifier_manager import HTTP_TIMEOUT, TELEGRAM_MAX_MESSAGE_LEN, _xp_rejected
from .plano import LINKS, base_pagamento, Alterada
from .telegram import fragmentos


def espera(valor, tentativa, agora=None):
    try:
        segundos = float(valor)
        if not math.isfinite(segundos) or segundos < 0:
            raise ValueError
    except (ValueError, TypeError):
        try:
            segundos = (parsedate_to_datetime(valor) - (agora or datetime.now(timezone.utc))).total_seconds()
        except (TypeError, ValueError, AttributeError, OverflowError):
            segundos = 2 ** min(tentativa, 5) + random.uniform(0, .5)
    return max(.1, segundos)


class Adiar(Exception):
    """Somente uma recusa explícita ou falha anterior ao envio permite nova tentativa."""


class Incerta(Exception):
    pass


class Recusada(Exception):
    pass


class Transporte:
    def __init__(self, plano, tarefa, pausa, anteriores=None):
        self.plano = plano
        self.config = plano.config
        self.tarefa = tarefa
        self.pausa = pausa
        self.http = requests.Session()
        self.http.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        self.gestor = ext.notifier_manager
        self.links = {}
        self.atraso = None
        self.tentativa = 1
        self.maximo = min(5, max(1, int(self.config.get('BULK_MAX_ATTEMPTS', 3))))
        self.aparelhos_aceitos = []
        self.canal = None
        base = base_pagamento(self.config)
        if base and not plano.teste:
            anteriores = anteriores or {}
            ids = [uid for uid, canais in plano.destinos.items() if any(
                LINKS & plano.campos[c] and anteriores.get((uid, c), ('waiting',))[0] == 'waiting'
                for c in canais) and plano.perfis.get(uid, {}).get('tem_link')]
            if ids:
                tokens = ext.data_manager.tokens_para_campanha(ids, self.config)
                if set(tokens) != set(ids) or not all(str(v or '').strip() for v in tokens.values()):
                    self.http.close()
                    raise Alterada()
                self.links = {uid: f'{base}/pay/{token}' for uid, token in tokens.items()}

    def _limite(self, valor, tentativa):
        if self.canal:
            # Quem tem diário volta à fila sem repetir partes já aceitas.
            self.atraso = espera(valor, self.tentativa - 1)
            raise Adiar()
        if tentativa + 1 >= self.maximo:
            raise Recusada()
        self.pausa(espera(valor, tentativa))

    def post(self, url, **kwargs):
        """Também usado como sessão de web_push, sem os retries de leitura do urllib3."""
        kwargs['allow_redirects'] = False
        for i in range(self.maximo):
            try:
                resposta = self.http.post(url, **kwargs)
            except requests.ConnectTimeout:
                self._limite(None, i)
                continue
            except requests.RequestException:
                raise Incerta() from None
            codigo = resposta.status_code
            if 200 <= codigo < 300:
                return resposta
            if codigo == 429:
                self._limite(resposta.headers.get('Retry-After'), i)
                continue
            if codigo >= 500 or codigo == 408:
                raise Incerta()
            if codigo in (404, 410) and 'data' in kwargs:
                raise web_push.PushExpirado()
            raise Recusada()

    def _telegram(self, chat, texto):
        bot = self.gestor._get_bot(self.config)
        partes = fragmentos(texto, TELEGRAM_MAX_MESSAGE_LEN)
        if not partes:
            raise Recusada()
        for indice, parte in enumerate(partes):
            if indice:
                self.pausa(0)
            try:
                resultado = bot.send_message(chat_id=chat, text=parte, parse_mode='HTML',
                                             disable_web_page_preview=True, timeout=30)
                if _xp_rejected(resultado):
                    raise Incerta() if indice else Recusada()
            except ApiTelegramException as e:
                if e.error_code == 429:
                    valor = (e.result_json or {}).get('parameters', {}).get('retry_after')
                    self.atraso = espera(valor, self.tentativa-1)
                    if not indice:
                        raise Adiar() from None
                if indice or e.error_code >= 500 or e.error_code == 408:
                    raise Incerta() from None
                raise Recusada() from None

    def _push(self, uid, payload):
        dono = None if self.plano.teste else uid
        aceitos = 0
        incerta = False
        for indice, aparelho in enumerate(self.plano.aparelhos[uid]):
            if indice:
                self.pausa(0)
            try:
                ext.push_manager.entregar_campanha(aparelho, dict(payload, tag=self.tarefa, url='/account'),
                                                    self, self.config)
                aceitos += 1
                if aparelho.get('id') is not None:
                    self.aparelhos_aceitos.append((aparelho['id'], dono))
            except Adiar:
                if incerta or aceitos:
                    raise Incerta() from None
                raise
            except web_push.PushExpirado:
                ext.data_manager.remover_push_subscription(aparelho['endpoint'], dono, auth=aparelho['auth'])
            except (web_push.PushRecusado, Recusada):
                continue
            except Incerta:
                incerta = True
        if not aceitos:
            raise Incerta() if incerta else Recusada()

    def montar(self, uid, canal, valores):
        """Valide o corpo definitivo antes de registrar uma tentativa no diário."""
        corpo = self.plano.render(canal, valores)
        contato = self.plano.contatos(uid)[canal]
        if not corpo:
            raise Alterada()
        if canal in ('telegram', 'push'):
            return contato, corpo, None, None
        if canal == 'whatsapp':
            url, headers, corpo = self.gestor._build_whatsapp_request(self.config, contato, corpo)
            if self.config.get('WHATSAPP_PROVIDER') == 'gowa' and self.config.get('WHATSAPP_INSTANCE'):
                headers['X-Device-Id'] = self.config['WHATSAPP_INSTANCE']
        elif canal == 'discord':
            url, headers = self.config['DISCORD_WEBHOOK_URL'], {}
        else:
            url = self.config['WEBHOOK_URL']
            headers = self.gestor._webhook_headers(self.config)
            headers['Idempotency-Key'] = str(uuid5(NAMESPACE_URL, f'{self.tarefa}/{uid}'))
        rota = self.plano.rotas.get(canal)
        if rota:
            autorizado = rota.resolver({'phone_number': contato}) if canal == 'whatsapp' else contato
            if not rota.confere(corpo, autorizado):
                raise Alterada()
        return contato, corpo, url, headers

    def enviar(self, uid, canal, pedido):
        self.canal = canal
        contato, corpo, url, headers = pedido
        if canal == 'telegram':
            return self._telegram(contato, corpo)
        if canal == 'push':
            return self._push(uid, corpo)
        resposta = self.post(url, json=corpo, headers=headers, timeout=HTTP_TIMEOUT)
        if canal == 'whatsapp':
            provedor = (self.config.get('WHATSAPP_PROVIDER') or 'evolution').lower()
            if provedor != 'custom':
                try:
                    return boletim_whatsapp.confirmar_envio(provedor, resposta)
                except boletim_whatsapp.RecusaDoProvedor:
                    raise Recusada() from None
                except boletim_whatsapp.RespostaInconclusiva:
                    raise Incerta() from None
        try:
            resultado = resposta.json()
        except ValueError:
            return
        if _xp_rejected(resultado):
            raise Recusada()
