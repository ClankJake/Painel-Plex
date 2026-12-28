"""Validação, elegibilidade e prévia sobre a mesma fotografia do servidor."""
from collections import defaultdict, Counter
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import html
import json
import math
import re
from urllib.parse import urlsplit

from flask import current_app
from flask_babel import gettext as _

from ... import extensions as ext
from ...config import load_or_create_config
from ...models import PixPayment
from ...utils.identity import normalize_user_id, normalize_user_ids
from .encaminhamento import individual, rota
from .telegram import contato, fragmentos
from .teste import catalogo_teste, configurar, sem_mencoes
from .privacidade import FINANCEIRAS, Invalida, LINKS, PUBLICAS, VARIAVEIS, campos, restricoes, resumo_push
from .. import audit
from ..data_manager import get_app_timezone
from ..boletim_whatsapp import telefone
from ..push_manager import _cortar, MAXIMO_DO_CORPO, MAXIMO_DO_TITULO
from ..notifier_manager import get_greeting, _PLACEHOLDER_RE, substitute_placeholders

CANAIS = ('whatsapp', 'telegram', 'discord', 'webhook', 'push')
PUBLICOS = ('active', 'blocked', 'all', 'specific')
SEGREDO = re.compile(
    r'(?i)(?:/(?:pay|s|reset-password)/[^\s{}]+|https?://hooks\.slack\.com/services/|'
    r'\b(?:bearer\s+\S+|(?:token|password|senha|api[_-]?key|secret)\s*[:=]\s*\S+|'
    r'https?://(?:[^\s/]*@|\S*?/(?:pay|api/webhooks|reset-password|bot\d+)\S*|\S*?[?&](?:key|auth|sig|token|access_token|api_key)=\S*)))')


class Alterada(Invalida):
    pass


def assinatura(dados):
    bruto = json.dumps(dados, sort_keys=True, separators=(',', ':')).encode()
    return hmac.new(current_app.secret_key.encode(), bruto, hashlib.sha256).hexdigest()


def identificador(valor):
    uid = normalize_user_id(valor) if type(valor) in (str, int) else None
    if not uid or not re.fullmatch(
            r'(?:[1-9][0-9]{0,63}|[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})', uid):
        raise Invalida(_('Identificador de usuário inválido.'))
    return uid


def validar(dados):
    publicos = ('test',) if isinstance(dados, dict) and dados.get('test') is True else PUBLICOS
    if not isinstance(dados, dict) or dados.get('target_audience') not in publicos:
        raise Invalida(_('Público inválido.'))
    texto = dados.get('message')
    if (not isinstance(texto, str) or not texto.strip() or len(texto) > 8000
            or re.search(r'[\x00\ud800-\udfff]', texto)):
        raise Invalida(_('Escreva uma mensagem de até 8.000 caracteres.'))
    if SEGREDO.search(texto):
        raise Invalida(_('Remova credenciais e links privados. Para pagamentos, use {payment_link}.'))
    campos(texto)
    ids = dados.get('user_ids')
    if dados['target_audience'] == 'specific':
        if not isinstance(ids, list) or not 0 < len(ids) <= 20000:
            raise Invalida(_('Selecione entre 1 e 20.000 usuários.'))
        ids = normalize_user_ids(identificador(v) for v in ids)
    elif ids not in (None, []):
        raise Invalida(_('Lista de usuários incompatível com o público.'))
    canais = dados.get('channels')
    if 'channels' in dados and (not isinstance(canais, list) or not 0 < len(canais) <= len(CANAIS)
                               or any(c not in CANAIS for c in canais) or len(set(canais)) != len(canais)):
        raise Invalida(_('Selecione canais válidos.'))
    return dict(message=texto, target_audience=dados['target_audience'], user_ids=ids,
                **({'channels': canais} if canais else {}))


def endpoint(valor):
    if not valor:
        return None
    url = urlsplit(valor.strip())
    porta = url.port or (443 if url.scheme == 'https' else 80)
    return (url.scheme, url.hostname, porta, url.path or '/', url.query, url.username, url.password)


def _url(valor):
    try:
        url = urlsplit((valor or '').strip())
        return url.scheme in ('http', 'https') and bool(url.hostname) and url.port != 0
    except ValueError:
        return False


def base_pagamento(config):
    base = (config.get('APP_BASE_URL') or '').strip().rstrip('/')
    if not _url(base) or re.search(r'[\s?#@]', base):
        return None
    return base


def _aparelhos(usuarios, teste=False):
    from ...blueprints.api.schemas import SubscricaoPushSchema

    aparelhos = defaultdict(list)
    itens = (ext.data_manager.get_push_subscriptions(None) if teste
             else ext.data_manager.get_all_push_subscriptions())
    for item in itens:
        dono = item.get('media_user_id')
        uid = normalize_user_id(dono)
        if 'media_user_id' not in item or type(item.get('id')) is not int:
            continue
        if (teste and dono is not None) or (not teste and uid not in usuarios):
            continue
        try:
            SubscricaoPushSchema(endpoint=item.get('endpoint'), keys=item)
        except ValueError:
            continue
        aparelhos['admin' if teste else uid].append(item)
    return aparelhos


def _motivo(canal, config, modelo, titulo, push_operacional):
    if config.get(canal.upper() + '_ENABLED') is not True:
        return _('Desativado nas configurações')
    if canal == 'push':
        if not ext.push_manager:
            return _('Serviço indisponível')
        if not push_operacional:
            return _('Chaves VAPID indisponíveis')
        try:
            if not isinstance(modelo, str) or '{message}' not in modelo or not isinstance(titulo, str) or not titulo.strip():
                raise Invalida()
            campos(modelo, True)
            campos(titulo, True)
            if SEGREDO.search(modelo + ' ' + titulo):
                raise Invalida()
        except Invalida:
            return _('Modelo de mensagem inválido')
    elif canal == 'telegram':
        if not re.fullmatch(r'[0-9]+:[^\s:]+', config.get('TELEGRAM_BOT_TOKEN') or ''):
            return _('Token ausente ou inválido')
    elif canal == 'whatsapp':
        if not _url(config.get('WHATSAPP_API_URL')):
            return _('Endereço da API inválido')
        provedor = (config.get('WHATSAPP_PROVIDER') or 'evolution').lower()
        if provedor not in ('evolution', 'gowa', 'waha', 'custom'):
            return _('Provedor inválido')
        if provedor == 'custom':
            modelo_api = config.get('WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE')
            if modelo_api and not all(campo in modelo_api for campo in ('{phone}', '{message}')):
                return _('Inclua {phone} e {message} no modelo da API')
        try:
            _url_api, _cabecalhos, payload = ext.notifier_manager._build_whatsapp_request(config, '5511999999999', '...')
            if not isinstance(payload, dict):
                raise ValueError()
        except ValueError:
            return _('Verifique a instância e o modelo da API')
    else:
        if not _url(config.get('DISCORD_WEBHOOK_URL' if canal == 'discord' else 'WEBHOOK_URL')):
            return _('Endereço do webhook inválido')
        if not isinstance(modelo, str) or not isinstance(
                ext.notifier_manager._format_template(modelo, {}, is_json=True), dict):
            return _('Modelo JSON inválido')
    if not isinstance(modelo, str) or '{message}' not in modelo:
        return _('Inclua {message} no modelo')
    return None


class Catalogo:
    def __init__(self, atualizar=False, teste=False):
        self.config = load_or_create_config()
        self.usuarios = {}
        usuarios = [] if teste else ext.media_server.get_all_users(force_refresh=atualizar)
        for u in usuarios or []:
            uid = identificador(u.get('id'))
            self.usuarios[uid] = dict(id=uid, username=u.get('username'), email=u.get('email'),
                                      is_disabled=u.get('is_disabled'))
        tipo = self.config.get('MEDIA_SERVER_TYPE')
        servidor = None if teste else ext.media_server.get_server_identifier()
        self.servidor = (tipo, servidor, endpoint(self.config.get('JELLYFIN_URL' if tipo == 'jellyfin' else 'PLEX_URL')))
        self._identidades = {}
        self._rotas_assinadas = {}
        perfis = () if teste else ext.data_manager.perfis_para_campanha()
        self.perfis = {}
        outros = set()
        for perfil in perfis:
            uid = normalize_user_id(perfil['media_user_id'])
            if perfil.get('media_server_type') and perfil['media_server_type'] != tipo:
                outros.add(uid)
            else:
                self.perfis[uid] = perfil
        resolver = ext.notifier_manager._resolve_template
        self.modelos = {c: resolver(self.config, c.upper(), 'bulk') for c in CANAIS}
        self.modelos['title'] = resolver(self.config, 'PUSH', 'bulk', 'TITLE')
        self.rotas = {c: rota(self.config, c) for c in ('whatsapp', 'webhook')}
        self.invalidos = {c for c, destino in self.rotas.items() if individual(self.config, c) and not destino}
        self.push_operacional = bool(ext.push_manager and ext.push_manager.disponivel_para_campanha(self.config)
                                     and self.config.get('PUSH_ENABLED') is True)
        self.motivos = {c: _motivo(c, self.config, self.modelos[c], self.modelos['title'], self.push_operacional)
                        for c in CANAIS}
        # A inscrição já identifica o titular. O diretório atual é obrigatório,
        # o perfil complementar é opcional e um vínculo conflitante veta o envio.
        self.aparelhos = _aparelhos(self.usuarios.keys() - outros, teste) if self.push_operacional else {}
        if teste:
            self.opcoes = catalogo_teste(self)

    def contatos(self, uid):
        p = self.perfis.get(uid, {})
        chat = contato(p)[0]
        numero = telefone(p.get('phone_number'), self.config)
        rota_web = self.rotas['webhook']
        webhook = rota_web.resolver(dict(telegram_id=chat, media_user_id=uid, phone_number=numero)) if rota_web else 'shared'
        return dict(telegram=chat,
                    discord=p.get('discord_user_id'),
                    whatsapp=numero, webhook=webhook,
                    push=sorted(a['endpoint'] for a in self.aparelhos.get(uid, ())))

    def elegiveis(self, uid):
        return [c for c, v in self.contatos(uid).items() if v and str(v).strip() and not self.motivos[c] and c not in self.invalidos]

    def publico(self, dados):
        alvo = dados['target_audience']
        if alvo == 'specific':
            if not set(dados['user_ids']).issubset(self.usuarios):
                raise Invalida(_('Há usuários fora deste servidor. Confira a seleção.'))
            return dados['user_ids']
        if alvo == 'all':
            return list(self.usuarios)
        bloqueados = {normalize_user_id(u['media_user_id']) for u in ext.data_manager.get_blocked_users_list()}
        bloqueados.update(uid for uid, u in self.usuarios.items() if u['is_disabled'])
        return [uid for uid in self.usuarios if (uid in bloqueados) == (alvo == 'blocked')]


def pagamentos(ids):
    # Um pagamento pode ser confirmado antes da atualização do perfil.
    # Agregue por usuário, inclusive quando a cobrança foi criada há dias.
    db = ext.db
    resultado = {}
    for i in range(0, len(ids), 400):
        linhas = db.session.query(PixPayment.media_user_id, PixPayment.status, db.func.count(),
                                  db.func.max(PixPayment.created_at)).filter(
            PixPayment.media_user_id.in_(ids[i:i+400]),
            PixPayment.status.in_(('PROCESSANDO', 'CONCLUIDA'))
        ).group_by(PixPayment.media_user_id, PixPayment.status)
        for uid, estado, quantidade, ultima in linhas:
            resultado.setdefault(uid, {})[estado] = (quantidade, ultima)
    return resultado


class Plano(Catalogo):
    def __init__(self, dados, falhas=None, atualizar=False, originais=None):
        self.fuso = get_app_timezone()
        self.teste = dados.get('test') is True
        self.dados = validar(dados)
        super().__init__(atualizar, self.teste)
        if self.teste:
            configurar(self, dados)
        self.alterados = Counter()
        if falhas is not None:
            canais = sorted({c for cs in falhas.values() for c in cs})
            seguros = defaultdict(list)
            for uid, lista in falhas.items():
                disponiveis = self.elegiveis(uid) if uid in self.usuarios else ()
                for c in lista:
                    if c not in disponiveis or (originais or {}).get((uid, c)) != self.identidade(uid, c):
                        self.alterados[c] += 1
                    else:
                        seguros[uid].append(c)
            falhas = seguros
            self.dados['user_ids'] = sorted(seguros)
            self.dados.setdefault('channels', sorted({c for cs in seguros.values() for c in cs}) or canais)
        canais = self.dados.setdefault('channels', [c for c in CANAIS if not self.motivos[c]])
        if not canais or any(self.motivos[c] for c in canais):
            if self.alterados:
                raise Alterada(_('Destinos alterados ou indisponíveis: %(n)s. Crie uma nova campanha.', n=sum(self.alterados.values())))
            raise Invalida(_('Selecione pelo menos um canal disponível.'))
        ids = ['admin'] if self.teste else self.publico(self.dados)
        if not ids and not self.alterados:
            raise Invalida(_('Nenhum usuário encontrado para esse público.'))
        self.publico_exibido = self.dados['target_audience']
        self.destinos = {}
        self.campos = {}
        self.bloqueios = {}
        self.resumir_push = False
        self.modelos_usados = {c: self.modelos[c] for c in canais}
        mensagem = self.dados['message']
        for canal in canais:
            titulo = self.modelos['title'] if canal == 'push' else ''
            if titulo:
                self.modelos_usados['title'] = titulo
            modelo = self.modelos[canal]
            if SEGREDO.search(modelo + ' ' + titulo):
                raise Invalida(_('Remova os links privados e credenciais do modelo de %(canal)s.', canal=canal))
            usados = campos(mensagem) | campos(modelo, True) | campos(titulo, True)
            privados = restricoes(canal, self.config, modelo, mensagem, titulo, self.rotas.get(canal))
            if privados:
                self.bloqueios[canal] = sorted(privados)
            if canal == 'push' and usados - PUBLICAS:
                self.resumir_push = True
                usados = set()
            self.campos[canal] = usados

        contagem = dict.fromkeys(canais, 0)
        incompatibilidade = dict.fromkeys(canais, 0)
        faltas = Counter()
        impacto = Counter()
        sem_contato = sem_dados = 0
        contatos = {}
        personalizacao = {}
        financeiros = []
        base = base_pagamento(self.config)
        for uid in ids:
            permitidos = falhas.get(uid, ()) if falhas is not None else canais
            destinos = self.contatos(uid)
            disponiveis = [c for c in canais if c in permitidos and destinos[c] and str(destinos[c]).strip()]
            if not disponiveis:
                sem_contato += 1
                continue
            p = self.perfis.get(uid, {})
            link = 'disponível' if p.get('tem_link') and base else None
            valores = self.valores(uid, link=link) if any(self.campos[c] for c in disponiveis) else {}
            afetadas = set()
            for c in disponiveis:
                ausentes = self.campos[c] - valores.keys()
                if c in self.bloqueios or ausentes:
                    incompatibilidade[c] += 1
                    afetadas.update(ausentes)
                    continue
                self.destinos.setdefault(uid, []).append(c)
                contagem[c] += 1
            faltas.update(afetadas)
            impacto.update(afetadas.union(*(self.bloqueios.get(c, ()) for c in disponiveis)))
            sem_dados += bool(afetadas)
            if uid in self.destinos:
                contatos[uid] = {c: self.identidade(uid, c) for c in self.destinos[uid]}
                usados = self.usados(uid)
                personalizacao[uid] = {k: valores[k] for k in usados - {'date_time', 'greeting', 'days_left'}}
                if usados & FINANCEIRAS and not self.teste:
                    financeiros.append(uid)
                    personalizacao[uid]['origem'] = (p.get('expiration_date'), p.get('screen_limit'))
        if self.teste and (self.bloqueios or any(n != 1 for n in contagem.values())):
            raise Invalida(_('Confira os canais e remova os dados privados de destinos compartilhados.'))
        self.revisar = bool(self.bloqueios or sem_dados or self.resumir_push)
        self.totais = dict(selected=len(ids), eligible=len(self.destinos), ignored=len(ids)-len(self.destinos),
                           no_contact=sem_contato, missing=sem_dados, incompatible=incompatibilidade,
                           variables=dict(faltas), affected=dict(impacto), processed=0, accepted=0, partial=0, failed=0, unknown=0,
                           channels={c: dict(total=n, accepted=0, failed=0, unknown=0) for c, n in contagem.items()})
        prefixos = tuple(c.upper() + '_' for c in canais)
        config = {k: v for k, v in self.config.items() if k.startswith(prefixos)
                  and isinstance(v, (str, int, bool))}
        for chave in ('BULK_WEBHOOK_INDIVIDUAL', 'BULK_SEND_INTERVAL_SECONDS', 'MEDIA_SERVER_TYPE', 'PLEX_URL', 'JELLYFIN_URL', 'APP_BASE_URL', 'SCREEN_PRICES', 'RENEWAL_PRICE'):
            config[chave] = self.config.get(chave)
        self.totais.update(changed=sum(self.alterados.values()), changed_channels=dict(self.alterados))
        self.revisar |= bool(self.alterados)
        # A prévia inclui também as exclusões. Na fila da filha só os pares
        # efetivamente confirmados terão reserva na campanha original.
        self.pagamentos = pagamentos(financeiros)
        self.assinatura = assinatura([self.dados['message'], self.publico_exibido, canais,
                                     sorted(ids) if falhas is None else None,
                                     contatos, self.modelos_usados, config, personalizacao,
                                     str(self.fuso), self.pagamentos, self.resumir_push])

    @property
    def confirmacao(self):
        return assinatura([self.assinatura, self.totais])

    def identidade(self, uid, canal):
        chave = (uid, canal)
        if chave not in self._identidades:
            if canal not in self._rotas_assinadas:
                config = self.config
                url = {'discord': 'DISCORD_WEBHOOK_URL', 'webhook': 'WEBHOOK_URL',
                       'whatsapp': 'WHATSAPP_API_URL'}.get(canal)
                campos_rota = {
                    'whatsapp': ('WHATSAPP_PROVIDER', 'WHATSAPP_INSTANCE', 'WHATSAPP_API_KEY',
                                 'WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE'),
                    'webhook': ('BULK_WEBHOOK_INDIVIDUAL', 'WEBHOOK_AUTHORIZATION_HEADER'),
                    'telegram': ('TELEGRAM_BOT_TOKEN',),
                }
                caminho = self.rotas.get(canal)
                self._rotas_assinadas[canal] = assinatura([
                    self.servidor, canal, endpoint(config.get(url)),
                    [config.get(k) for k in campos_rota.get(canal, ())],
                    [caminho.caminho, caminho.campo, caminho.sufixo] if caminho else None,
                    self.modelos[canal] if canal == 'webhook' else None,
                ])
            destino = self.contatos(uid)[canal]
            if canal == 'push':
                destino = sorted((a['endpoint'], a['p256dh'], a['auth']) for a in self.aparelhos[uid])
            # Versão no campo existente. Só o HMAC é gravado no diário.
            self._identidades[chave] = 'v3:' + assinatura([self._rotas_assinadas[canal], uid, destino])[:61]
        return self._identidades[chave]

    def vincular(self, pai, retomar):
        self.dados.update(parent_id=pai, resume=retomar)
        self.assinatura = assinatura([self.assinatura, pai, retomar])

    def usados(self, uid):
        return set().union(*(self.campos[c] for c in self.destinos[uid]))

    def valores(self, uid, exemplo=False, link=None):
        exemplo = exemplo or self.teste
        agora = datetime.now(self.fuso)
        p = self.perfis.get(uid, {})
        usuario = self.usuarios.get(uid, {})
        if exemplo:
            p = dict(name='Ana', screen_limit=2, media_user_id='123', phone_number='5500000000000',
                     discord_user_id='456', telegram_user='ana', telegram_id='789')
            usuario = dict(username='ana', email='ana@example.org')
            link = 'https://example.org/renovar'
        valores = ext.notifier_manager._build_placeholders(usuario, p, {})
        valores['telegram_id'], valores['telegram_user'] = contato(p)
        if not exemplo:
            valores['name'] = str(valores.get('name') or '').strip() or usuario.get('username')
            valores['phone_number'] = telefone(p.get('phone_number'), self.config)
        telas = p.get('screen_limit')
        preco = plano = None
        if isinstance(telas, int) and telas >= 0:
            valor = self.config.get('SCREEN_PRICES', {}).get(str(telas), self.config.get('RENEWAL_PRICE'))
            if exemplo:
                valor = '29.90'
            try:
                numero = float(str(valor).replace(',', '.'))
            except ValueError:
                numero = 0
            fmt, plano = ext.notifier_manager._get_price_and_plan({'RENEWAL_PRICE': str(numero)}, telas)
            if numero > 0 and math.isfinite(numero):
                preco = fmt
        data = dias = None
        if exemplo:
            data, dias = (agora + timedelta(days=7)).strftime('%d/%m/%Y'), 7
        elif p.get('expiration_date'):
            try:
                fim = datetime.fromisoformat(p['expiration_date'])
                fim = (fim if fim.tzinfo else fim.replace(tzinfo=timezone.utc)).astimezone(self.fuso)
                data, dias = fim.strftime('%d/%m/%Y'), (fim.date() - agora.date()).days
            except (ValueError, TypeError):
                pass
        # Não transformar um lembrete de prazo em "faltam -1 dias".
        if dias is not None and dias < 0:
            dias = None
        valores.update(greeting=get_greeting(agora), payment_link=link, paymentlink=link, price=preco, plan_name=plano, planname=plano,
                       date=data, days_left=dias, date_time=agora.strftime('%d/%m/%Y %H:%M'))
        return {k: str(valores[k]) for k in VARIAVEIS if valores.get(k) is not None and str(valores[k]).strip()}

    def verificar(self, dados):
        if not self.destinos:
            if self.alterados:
                raise Invalida(_('Os destinos mudaram ou não podem ser verificados. Crie uma nova campanha.'))
            if self.bloqueios:
                raise Invalida(_('Os canais selecionados não permitem dados pessoais. Confira a prévia.'))
            raise Invalida(_('Nenhum destinatário com contato e dados necessários.'))
        if self.revisar and dados.get('acknowledge') is not True and not (self.teste and dados.get('confirm') is True):
            raise Invalida(_('Confirme a seleção reduzida ou o resumo de privacidade na prévia.'))

    def render(self, canal, valores, limites=None):
        if canal in self.bloqueios or self.campos[canal] - valores.keys():
            raise Invalida(_('Canal incompatível ou dados obrigatórios indisponíveis.'))
        if canal == 'push' and self.resumir_push:
            resumo = resumo_push()
            if self.teste:
                resumo['title'] = _('Teste administrativo')
            return resumo
        gestor = ext.notifier_manager
        modelo = self.modelos[canal]
        texto = self.dados['message']
        if canal == 'telegram':
            # Converta apenas marcação do modelo, nunca os valores do usuário.
            marcadores = []
            def proteger(match):
                marcadores.append(match.group())
                return f'\x01{len(marcadores)-1}\x01'
            protegido = _PLACEHOLDER_RE.sub(proteger, modelo)
            modelo = re.sub(r'\x01(\d+)\x01', lambda m: marcadores[int(m[1])],
                            gestor._convert_md_to_html(protegido))
            valores = {k: html.escape(v) for k, v in valores.items()}
            texto = html.escape(texto)
        mensagem = substitute_placeholders(texto, valores)
        if self.teste:
            mensagem = '[TESTE] ' + mensagem
        campos = dict(valores, message=mensagem)
        corpo = gestor._format_template(modelo, campos, is_json=canal in ('discord', 'webhook'))
        if canal == 'push':
            titulo = gestor._format_template(self.modelos['title'], campos)
            if self.teste:
                titulo = '[TESTE] ' + titulo
            if limites is not None and (len(titulo) > MAXIMO_DO_TITULO or len(corpo) > MAXIMO_DO_CORPO):
                limites.add(canal)
            return dict(title=_cortar(titulo, MAXIMO_DO_TITULO), body=_cortar(corpo, MAXIMO_DO_CORPO))
        if self.teste and canal in ('discord', 'webhook'):
            corpo = sem_mencoes(corpo)
        if canal == 'discord' and corpo:
            if limites is not None and (len(corpo.get('content') or '') > 2000 or any(
                    len(e.get('description') or '') > 4096 for e in corpo.get('embeds') or [])):
                limites.add(canal)
            corpo['allowed_mentions'] = {'parse': [], 'users': [valores['discord_user_id']]
                                         if not self.teste and 'discord_user_id' in valores else []}
            return gestor._enforce_discord_limits(corpo)
        return corpo

    def previa(self):
        exemplo = self.valores(None, exemplo=True)
        cortes = set()
        amostras = {}
        partes = 0
        for canal in self.dados['channels']:
            if canal in self.bloqueios:
                amostras[canal] = (_('Confira a finalidade e o campo de destino individual nas configurações.')
                                   if canal in self.invalidos else
                                   _('Dados privados em destino compartilhado ou não verificado.'))
                continue
            amostra = audit._serializavel(self.render(canal, exemplo, cortes))
            if canal == 'telegram':
                partes = len(fragmentos(amostra))
            if SEGREDO.search(json.dumps(amostra, ensure_ascii=False)):
                amostra = _('Modelo com dados protegidos.')
            amostras[canal] = amostra
        intervalo = max(0, float(self.config.get('BULK_SEND_INTERVAL_SECONDS', .2)))
        mensagens = sum(len(cs) for cs in self.destinos.values())
        mensagens += max(0, partes-1) * self.totais['channels'].get('telegram', {}).get('total', 0)
        return dict(totals=self.totais, destinations=self.mascaras if self.teste else {},
                    confirmation=self.confirmacao, audience=self.publico_exibido,
                    warnings=sorted(self.totais['variables']), samples=amostras, privacy=self.bloqueios,
                    truncated=sorted(cortes), characters=len(self.dados['message']), telegram_parts=partes,
                    push_summary=self.resumir_push, review=self.revisar,
                    estimated_seconds=math.ceil(mensagens * .2 + max(0, len(self.destinos)-1)*intervalo))
