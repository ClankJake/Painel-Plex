"""Identidade do Telegram. Somente o banco autoriza e consome desafios."""
import hashlib
import hmac
import logging
import math
import re
import secrets
import time
from datetime import timedelta
from typing import NamedTuple

import requests
from flask import current_app
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..extensions import db
from ..models import TelegramVinculo, UserProfile, agora_utc
from . import audit

logger = logging.getLogger(__name__)

# Quanto tempo o nome do bot fica em cache. Ele não muda sozinho — só se o
# token mudar, e aí a chave da cache muda com ele.
VALIDADE_DO_NOME = 10 * 60

# O que se procura nas atualizações. O Telegram entrega o payload do deep link
# como argumento do /start.
FILA = 'fila'

_nome_em_cache = {}


# Os motivos por que não dá. 🛡️ São CÓDIGOS e não frases: a frase é da rota,
# que é quem fala com a pessoa. Isto era uma exceção cuja `str()` a rota
# devolvia no corpo da resposta, e o CodeQL marcou-o (alerta 89 do PR #44).
# Hoje não vazava nada, mas a rota é PÚBLICA e o padrão estava a uma edição
# natural de vazar: bastava alguém escrever `raise VinculoIndisponivel(f"... {e}")`
# para o erro da API do Telegram ir para o corpo da resposta.
SEM_TELEGRAM = 'sem_telegram'
OCUPADO = 'ocupado'
FALHOU = 'falhou'


class Resultado(NamedTuple):
    """O chat encontrado, ou o motivo por que não dá.

    ⚠️ `chat_id=None` e `motivo=None` juntos querem dizer "ainda não chegou",
    que NÃO é a mesma coisa que "não dá" — e a página precisa da distinção para
    dizer a coisa certa a quem está à espera de ter tocado em Começar.
    """

    chat_id: str = None
    motivo: str = None
    callback: dict = None


class _Leitor:
    """Leitura curta: o pyTelegramBotAPI converte long_polling_timeout=0 em 10s."""

    def __init__(self, token):
        self.token = token

    def get_updates(self, *, timeout, long_polling_timeout):
        from telebot.apihelper import ApiTelegramException
        from telebot.types import Update

        resposta = requests.post(
            f'https://api.telegram.org/bot{self.token}/getUpdates',
            json={'timeout': long_polling_timeout, 'limit': 100},
            timeout=timeout, allow_redirects=False)
        dados = resposta.json()
        if not resposta.ok or not dados.get('ok'):
            raise ApiTelegramException('getUpdates', resposta, dados)
        return [Update.de_json(item) for item in dados['result']]

    def get_me(self):
        from ..extensions import notifier_manager
        return notifier_manager._get_bot({'TELEGRAM_BOT_TOKEN': self.token}).get_me()


def _bot(config):
    token = config.get('TELEGRAM_BOT_TOKEN')
    return _Leitor(token) if config.get('TELEGRAM_ENABLED') and token else None


def nome_do_bot(config, api=None):
    """O @nome do bot, para montar o deep link. None quando não dá para saber.

    ⚠️ Uma falha de rede NÃO fica em cache: guardar o "não sei" deixava a
    página dez minutos sem o botão por causa de um segundo mau. É a mesma regra
    da deteção dos plugins do Jellyfin.
    """
    bot = None if api else _bot(config)
    if not api and not bot:
        return None
    chave = _hash(config['TELEGRAM_BOT_TOKEN'] if api else bot.token)
    guardado = _nome_em_cache.get(chave)
    if guardado and guardado[0] > time.monotonic():
        return guardado[1]

    try:
        nome = (api(config, 'getMe') or {}).get('username') if api else bot.get_me().username
        if not re.fullmatch(r'[a-zA-Z0-9_]{1,32}', nome or ''):
            return None
    except Exception as e:
        logger.warning(f"Não foi possível obter o nome do bot do Telegram: {type(e).__name__}")
        return None

    _nome_em_cache[chave] = (time.monotonic() + VALIDADE_DO_NOME, nome)
    return nome


def link_de_vinculo(config, codigo, nome=None):
    """`https://t.me/<bot>?start=<codigo>`, ou None se não houver bot."""
    nome = nome or nome_do_bot(config)
    if not nome or not codigo:
        return None
    return f"https://t.me/{nome}?start={codigo}"


def procurar_chat(config, codigo, aprovacao=False):
    """O `chat.id` de quem mandou `/start <codigo>`, ou o motivo de não dar."""
    from telebot.apihelper import ApiTelegramException

    try:
        bot = _bot(config)
    except (ValueError, TypeError):
        return Resultado(motivo=FALHOU)
    if not bot:
        return Resultado(motivo=SEM_TELEGRAM)
    if not codigo:
        return Resultado()

    try:
        # Sem offset para não descartar mensagens de outros consumidores e sem espera
        # longa: isto corre DENTRO de um pedido HTTP, num painel com um worker
        # gevent. Um `long_polling_timeout` grande seria o painel inteiro
        # parado à espera do Telegram.
        atualizacoes = bot.get_updates(timeout=5, long_polling_timeout=0)
    except ApiTelegramException as e:
        if getattr(e, 'error_code', None) == 409:
            # 🛡️ Há um webhook registado, ou outro processo a fazer polling com
            # o mesmo token. O painel NÃO toma o lugar dele: um `deleteWebhook`
            # aqui partia, em silêncio, o bot que o administrador tem a correr.
            logger.warning(
                "O Telegram recusou o getUpdates com 409: há um webhook registado "
                "ou outro bot a usar este token. O vínculo pelo painel não pode "
                "funcionar enquanto isso durar."
            )
            return Resultado(motivo=OCUPADO)
        logger.warning("Falha ao consultar atualizações do Telegram (código %s).", e.error_code)
        return Resultado(motivo=FALHOU)
    except Exception as e:
        logger.warning(f"Falha a ler as atualizações do Telegram: {type(e).__name__}")
        return Resultado(motivo=FALHOU)

    procurado = ("/confirmar_" if aprovacao else "/start ") + codigo
    for atualizacao in reversed(atualizacoes or []):
        if isinstance(aprovacao, str):
            callback = getattr(atualizacao, 'callback_query', None)
            dados = getattr(callback, 'json', None)
            decisao = ler_callback(dados)
            if decisao and _digest(config, decisao[1]) == aprovacao:
                return Resultado(chat_id=decisao[0], callback=dados)
            continue
        mensagem = getattr(atualizacao, 'message', None)
        texto = (getattr(mensagem, 'text', '') or '').strip()
        if texto != procurado:
            continue
        chat = getattr(mensagem, 'chat', None)
        chat_id = getattr(chat, 'id', None)
        remetente = getattr(mensagem, 'from_user', None)
        if (type(chat_id) is int and chat_id > 0 and getattr(chat, 'type', None) == 'private'
                and getattr(remetente, 'id', None) == chat_id and not getattr(remetente, 'is_bot', False)):
            return Resultado(chat_id=str(chat_id))

    # O Telegram só devolve os primeiros 100. Nunca avançar a fila alheia.
    if len(atualizacoes or []) >= 100:
        return Resultado(motivo=FILA)
    return Resultado()


VALIDADE = timedelta(minutes=15)


def _hash(valor):
    return hashlib.sha256(valor.encode()).hexdigest()


def _digest(config, codigo):
    return _hash(config['TELEGRAM_BOT_TOKEN'] + ':' + codigo)


def revogar(uid):
    """Participa da transação de edição/exclusão do perfil."""
    TelegramVinculo.query.filter_by(media_user_id=uid).delete()


class ConflitoTelegram(ValueError):
    pass


def normalizar(valor):
    """IDs de chats privados têm até 52 bits significativos."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None
    valor = str(valor).strip().lstrip('0')
    if not re.fullmatch(r'[1-9][0-9]{0,15}', valor) or int(valor) >= 2**52:
        raise ValueError("ID do Telegram inválido.")
    return valor


def _ocupado(uid, chat):
    for modelo, coluna in ((UserProfile, UserProfile.telegram_user),
                            (TelegramVinculo, TelegramVinculo.chat_id)):
        if modelo.query.filter(modelo.media_user_id != uid,
                               func.ltrim(func.trim(coluna, ' \t\r\n'), '0') == chat).first():
            return True
    return False


def inconsistencias():
    """Conta conflitos antigos sem registrar IDs, nomes ou alterar perfis."""
    donos = {}
    invalidos = divergentes = 0
    perfis = db.session.query(
            UserProfile.media_user_id, UserProfile.telegram_user, TelegramVinculo.chat_id
    ).outerjoin(TelegramVinculo, TelegramVinculo.media_user_id == UserProfile.media_user_id)
    perfis = perfis.filter(UserProfile.telegram_user.isnot(None) | TelegramVinculo.chat_id.isnot(None))
    for uid, contato, vinculo in perfis.yield_per(500):
        if vinculo and contato != vinculo:
            divergentes += 1
        for valor in {contato, vinculo}:
            try:
                chat = normalizar(valor)
            except ValueError:
                invalidos += 1
                continue
            if chat:
                donos.setdefault(chat, set()).add(uid)
    aprovacoes = TelegramVinculo.query.filter(
        TelegramVinculo.estado == 'aprovar', TelegramVinculo.desafio.isnot(None),
        TelegramVinculo.validade > agora_utc()).count()
    return dict(aprovacoes=aprovacoes, duplicados=sum(len(ids) > 1 for ids in donos.values()),
                invalidos=invalidos, divergentes=divergentes)


def revisao(uid, contato, v):
    """A revisão do contato independe da solicitação temporária."""
    dados = repr((str(uid), contato, v and v.chat_id, v and v.confirmado_em))
    return hmac.new(current_app.secret_key.encode(), ('telegram:' + dados).encode(), hashlib.sha256).hexdigest()


def validar_formulario(uid, dados):
    perfil, v = bloquear(uid)
    atual = revisao(uid, perfil and perfil.telegram_user, v)
    if (dados.get('telegram_revisao') != atual
            or dados.get('telegram_versao') != referencia(v)):
        db.session.rollback()
        raise ConflitoTelegram()


def validar_edicao(uid, valor):
    chat = normalizar(valor)
    if chat and _ocupado(uid, chat):
        raise ConflitoTelegram()
    return chat


def sincronizar_edicao(perfil, dados):
    alterado = False
    if 'telegram_user' in dados and dados['telegram_user'] != perfil.telegram_user:
        chat = validar_edicao(perfil.media_user_id, dados['telegram_user'])
        dados['telegram_user'] = chat
        alterado = chat != perfil.telegram_user
    if alterado or (dados.get('status') == 'inactive' and perfil.status != 'inactive'):
        revogar(perfil.media_user_id)


def desvincular(uid, dados):
    validar_formulario(uid, dados)
    UserProfile.query.filter_by(media_user_id=uid).update({'telegram_user': None})
    revogar(uid)
    db.session.commit()
    audit.registar('telegram.desvincular')


def confirmado(perfil, vinculo):
    return bool(perfil and perfil.status != 'inactive' and vinculo
                and vinculo.chat_id and vinculo.chat_id == perfil.telegram_user)


def situacao(perfil, vinculo):
    if confirmado(perfil, vinculo):
        return 'vinculado'
    if vinculo and vinculo.desafio and vinculo.validade and vinculo.validade > agora_utc():
        return 'pendente'
    return 'notificacoes' if perfil and perfil.telegram_user else 'disponivel'


def bloquear(uid):
    # SQLite: obter a trava de escrita antes de decidir se cria/substitui a linha.
    TelegramVinculo.query.filter_by(media_user_id=uid).update(
        {'estado': TelegramVinculo.estado}, synchronize_session=False)
    return (db.session.get(UserProfile, uid, populate_existing=True),
            db.session.get(TelegramVinculo, uid, populate_existing=True))


def autorizar_resgate(uid, segredo, convite):
    perfil, v = bloquear(uid)
    if not perfil or perfil.status == 'inactive':
        db.session.rollback()
        return 'sessao'
    try:
        esperado = normalizar(convite.get('telegram_id'))
    except ValueError:
        db.session.rollback()
        return 'conflito'
    origem = convite.get('origem_autoatendimento') or ''
    if origem.startswith('telegram:') and (not esperado or origem != 'telegram:' + esperado):
        db.session.rollback()
        return 'conflito'
    if not v:
        v = TelegramVinculo(media_user_id=uid)
        db.session.add(v)
    v.resgate = _hash(segredo)
    v.esperado = esperado
    v.aprovacao = v.enviada_em = v.falha_envio = None
    v.desafio = v.validade = v.estado = None
    estado = situacao(perfil, v)
    db.session.commit()
    return estado


def autorizado(v, segredo):
    return segredo is None or bool(v and v.resgate and secrets.compare_digest(v.resgate, _hash(segredo)))


def solicitar(config, uid, segredo=None, modo=None, versao=None, *, mensagens=True, callbacks=True):
    perfil, v = bloquear(uid)
    if not perfil or perfil.status == 'inactive' or not autorizado(v, segredo):
        db.session.rollback()
        return 'sessao', None
    if versao is not None and referencia(v) != versao:
        db.session.rollback()
        return 'substituido', None
    if v and v.chat_id:
        estado = 'vinculado' if confirmado(perfil, v) else 'conflito'
        db.session.rollback()
        return estado, None
    # Verificar o destino e o transporte sob a mesma trava que cria o desafio.
    if not mensagens or (segredo is not None and v.esperado and not callbacks):
        db.session.rollback()
        return 'incompativel', None
    if not v:
        v = TelegramVinculo(media_user_id=uid)
        db.session.add(v)
    if segredo is None:
        v.resgate = v.esperado = None
    codigo = secrets.token_urlsafe(24)
    # Enquanto há desafio, guarda somente o hash do botão anterior do mesmo
    # destinatário. Ao encerrar, a coluna volta a identificar o desafio consumido.
    v.consumido = v.aprovacao if v.esperado else None
    v.aprovacao = v.enviada_em = v.falha_envio = None
    v.desafio = _digest(config, codigo)
    v.validade = agora_utc() + VALIDADE
    v.estado = 'pendente'
    v.modo = modo
    db.session.commit()
    audit.registar('telegram.solicitar')
    return 'pendente', codigo


def encerrar(v, estado, digest=None):
    if not (digest or v.desafio):
        return False
    alterados = TelegramVinculo.query.filter_by(
        media_user_id=v.media_user_id, desafio=digest or v.desafio, chat_id=None
    ).update({'estado': estado, 'consumido': digest or v.desafio, 'desafio': None,
              'validade': None}, synchronize_session=False)
    db.session.commit()
    if alterados:
        audit.registar('telegram.' + estado)
    return bool(alterados)


def _versao(digest):
    return _hash('versao:' + digest)[:24] if digest else None


def referencia(v):
    # Versão pública, sem poder de confirmação ou de consulta da fila.
    return _versao(v.desafio) if v else None


def consultar(uid, segredo=None, cancelar=False, *, codigo=None, config=None, versao=None):
    if cancelar:
        perfil, v = bloquear(uid)
    else:
        perfil = db.session.get(UserProfile, uid, populate_existing=True)
        v = db.session.get(TelegramVinculo, uid, populate_existing=True)
    if not perfil or perfil.status == 'inactive' or not autorizado(v, segredo):
        if cancelar:
            db.session.rollback()
        return 'sessao', 0, {}
    digest = (v.desafio or v.consumido) if v else None
    if ((versao is not None and versao != _versao(digest))
            or (codigo is not None and (not isinstance(codigo, str) or len(codigo) != 32
                                        or _digest(config, codigo) != digest))
            or (cancelar and not versao)):
        if cancelar:
            db.session.rollback()
        return 'substituido', 0, {}
    # Estado e referência precisam sair da mesma leitura da linha, inclusive
    # se outro worker gerar um desafio antes de a rota serializar a resposta.
    dados = {}
    if segredo is None:
        dados['telegram_revisao'] = revisao(uid, perfil.telegram_user, v)
    if v and v.desafio and not v.chat_id:
        segundos = math.ceil((v.validade - agora_utc()).total_seconds()) if v.validade else 0
        if cancelar or segundos <= 0:
            estado = 'expirado' if segundos <= 0 else 'cancelado'
            if encerrar(v, estado):
                return estado, 0, dados
            # Outra transação consumiu ou substituiu o desafio durante a consulta.
            db.session.expire_all()
            return consultar(uid, segredo, codigo=codigo, config=config, versao=versao)
        dados.update(versao=referencia(v), verificar_fila=v.modo == 'fila',
                     reenviar_em=aguardar(v), falha_envio=bool(v.falha_envio))
        return v.estado or 'pendente', segundos, dados
    estado = (v.estado if v and v.estado in ('expirado', 'cancelado', 'conflito', 'recusado')
              else situacao(perfil, v))
    if cancelar:
        db.session.rollback()
    return estado, 0, dados


def aguardar(v):
    if not v or not v.enviada_em:
        return 0
    return max(0, math.ceil((v.enviada_em + timedelta(minutes=1) - agora_utc()).total_seconds()))


def _reservar(config, v, perfil):
    codigo = secrets.token_urlsafe(24)
    v.estado = 'aprovar'
    if v.aprovacao:
        v.consumido = v.aprovacao
    v.aprovacao = _digest(config, codigo)
    v.enviada_em = agora_utc()
    v.falha_envio = False
    dados = (perfil.username, codigo, math.ceil((v.validade - v.enviada_em).total_seconds() / 60))
    db.session.commit()
    return dados


def reenviar(config, uid, segredo, versao):
    perfil, v = bloquear(uid)
    if (not perfil or perfil.status == 'inactive' or not autorizado(v, segredo) or not v
            or not v.desafio or v.chat_id or v.estado != 'aprovar' or not v.esperado
            or not v.validade or v.validade <= agora_utc() or referencia(v) != versao or aguardar(v)):
        db.session.rollback()
        return None
    return v.esperado, _reservar(config, v, perfil)


def falhou_envio(config, codigo):
    TelegramVinculo.query.filter_by(aprovacao=_digest(config, codigo), estado='aprovar').update(
        {'falha_envio': True}, synchronize_session=False)
    db.session.commit()


def ler_callback(dados):
    if not isinstance(dados, dict) or not isinstance(dados.get('data'), str):
        return None
    escolha = re.fullmatch(r'tv:([ar]):([A-Za-z0-9_-]{32})', dados['data'])
    msg, autor = dados.get('message'), dados.get('from')
    if not escolha or not isinstance(msg, dict) or not isinstance(autor, dict):
        return None
    chat = msg.get('chat')
    if (not isinstance(chat, dict) or chat.get('type') != 'private'
            or type(chat.get('id')) is not int or chat['id'] <= 0
            or type(autor.get('id')) is not int or autor['id'] != chat['id'] or autor.get('is_bot')
            or type(msg.get('message_id')) is not int or not isinstance(dados.get('id'), str)):
        return None
    return str(chat['id']), escolha[2], escolha[1] == 'r'


def _estado_botao(v, digest, chat):
    if not v:
        anterior = TelegramVinculo.query.filter_by(consumido=digest, esperado=chat).filter(
            TelegramVinculo.desafio.isnot(None)).first()
        return 'substituido' if anterior else 'expirado'
    if v.chat_id:
        return 'repetido' if v.chat_id == chat else 'expirado'
    if v.esperado != chat:
        return 'expirado'
    if not v.desafio:
        return {'recusado': 'ja_recusado', 'expirado': 'botao_expirado'}.get(v.estado, 'expirado')


def confirmar(config, codigo, chat, aprovacao=False, *, callback=False, recusar=False):
    """Somente a transação vencedora pode devolver os dados para a mensagem."""
    try:
        chat = normalizar(chat)
    except ValueError:
        return 'expirado', None
    if not chat:
        return 'expirado', None
    digest = _digest(config, codigo)
    try:
        # Serializa também com edição, remoção e regeneração em outros workers.
        desafio = TelegramVinculo.query.filter_by(desafio=digest)
        if callback:
            desafio = TelegramVinculo.query.filter_by(aprovacao=digest)
            if estado := _estado_botao(desafio.populate_existing().first(), digest, chat):
                return estado, None
            # Se outra transação venceu, não reescrever a decisão.
            desafio.filter_by(estado='aprovar', esperado=chat).update(
                {'estado': TelegramVinculo.estado}, synchronize_session=False)
        elif aprovacao:
            # Só solicitações emitidas antes da migration aceitam o comando antigo.
            desafio = desafio.filter_by(aprovacao=None)
        if not callback:
            desafio.update({'estado': TelegramVinculo.estado}, synchronize_session=False)
        v = desafio.populate_existing().first()
        if callback and (estado := _estado_botao(v, digest, chat)):
            db.session.rollback()
            return estado, None
        if not v:
            db.session.rollback()
            if TelegramVinculo.query.filter_by(chat_id=chat, consumido=digest).first():
                return 'repetido', None
            return 'expirado', None
        if v.consumido and v.chat_id:
            repetido = v.chat_id == chat
            db.session.rollback()
            return ('repetido' if repetido else 'expirado'), None
        digest = v.desafio
        if not digest or not v.validade or v.validade <= agora_utc():
            encerrar(v, 'expirado')
            return ('botao_expirado' if callback else 'expirado'), None
        if v.esperado and v.esperado != chat:
            db.session.rollback()
            audit.registar('telegram.conflito')
            return 'conflito', None
        if aprovacao and (not v.esperado or v.estado != 'aprovar'):
            db.session.rollback()
            return 'expirado', None
        if recusar:
            if callback and aprovacao and encerrar(v, 'recusado', digest):
                return 'recusado', None
            db.session.rollback()
            return 'expirado', None
        uid = v.media_user_id
        perfil = db.session.get(UserProfile, uid, populate_existing=True)
        if not perfil or perfil.status == 'inactive':
            db.session.rollback()
            return 'expirado', None
        try:
            contato = normalizar(perfil.telegram_user)
        except ValueError:
            contato = 'invalido'
        if (contato and contato != chat) or _ocupado(uid, chat):
            encerrar(v, 'conflito', digest)
            return 'conflito', None
        consulta = TelegramVinculo.query.filter(
            TelegramVinculo.media_user_id == uid, TelegramVinculo.desafio == digest,
            TelegramVinculo.chat_id.is_(None), TelegramVinculo.validade > agora_utc())
        if v.esperado and not aprovacao:
            if v.estado != 'pendente':
                db.session.rollback()
                return 'repetido', None
            return 'aprovar', _reservar(config, v, perfil)
        etapa = 'aprovar' if v.esperado else 'pendente'
        if aprovacao != bool(v.esperado) or not consulta.filter_by(estado=etapa).update({
            'chat_id': chat, 'desafio': None, 'validade': None, 'esperado': None,
            'confirmado_em': agora_utc(), 'consumido': digest, 'estado': 'vinculado',
        }, synchronize_session=False):
            db.session.rollback()
            return 'repetido', None
        perfil.telegram_user = chat
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        atual = TelegramVinculo.query.filter_by(desafio=digest).first()
        if atual:
            encerrar(atual, 'conflito', digest)
        return 'conflito', None
    except SQLAlchemyError:
        db.session.rollback()
        audit.registar('telegram.falha')
        return 'falha', None
    audit.registar('telegram.confirmar')
    return 'vinculado', perfil


def verificar_fila(config, uid, codigo, aprovacao):
    """Apenas o portador do desafio ativo pode solicitar a leitura sem webhook."""
    if not isinstance(codigo, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32}', codigo):
        return Resultado()
    v = db.session.get(TelegramVinculo, uid)
    if not v or v.modo != 'fila' or v.desafio != _digest(config, codigo):
        return Resultado()
    esperado = v.esperado
    if aprovacao and v.aprovacao:
        aprovacao = v.aprovacao
    db.session.rollback()
    resultado = procurar_chat(config, codigo if aprovacao else 'vincular_' + codigo, aprovacao)
    if esperado and resultado.chat_id and resultado.chat_id != esperado:
        return Resultado(motivo='conflito')
    return resultado
