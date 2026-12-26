"""API administrativa de envio em massa."""
from datetime import datetime, timedelta, timezone
from functools import wraps
import logging

from flask import request, jsonify
from flask_babel import gettext as _
from flask_login import current_user
from sqlalchemy import func

from ..auth import admin_required, login_required
from ...extensions import db, limiter
from ...models import Task, BulkCampaign
from ...services import audit
from ...services.campanhas import execucao
from ...services.campanhas.plano import Catalogo, CANAIS, VARIAVEIS, Alterada, Invalida
from ...services.data_manager import get_app_timezone

logger = logging.getLogger(__name__)


def administrativo(funcao):
    @wraps(funcao)
    @login_required
    @admin_required
    def executar(*args, **kwargs):
        try:
            return funcao(*args, **kwargs)
        except Invalida as erro:
            db.session.rollback()
            return jsonify(success=False, message=str(erro)), 409 if isinstance(erro, Alterada) else 400
        except Exception as erro:
            db.session.rollback()
            logger.error('Operação de campanha indisponível (%s)', type(erro).__name__)
            return jsonify(success=False, message=_('Não foi possível processar a campanha.')), 503
    return executar


def corpo():
    if (request.content_length or 0) > 1_500_000:
        raise Invalida(_('Solicitação muito grande.'))
    valor = request.get_json(silent=True)
    if not isinstance(valor, dict):
        raise Invalida(_('JSON inválido.'))
    return valor


@administrativo
def bulk_notify():
    dados = corpo()
    chave = request.headers.get('Idempotency-Key') or dados.get('idempotency_key')
    tid, nova = execucao.criar(dados, str(current_user.id), chave)
    if nova:
        audit.registar('campanha.reenviar' if 'parent_id' in dados else 'campanha.criar', 'campanha', tid)
    return jsonify(success=True, task_id=tid, created=nova), 202 if nova else 200


@administrativo
def previa():
    return jsonify(success=True, **execucao.preparar(corpo()).previa())


@administrativo
def contatos():
    catalogo = Catalogo()
    usuarios = []
    for uid, u in catalogo.usuarios.items():
        canais = catalogo.elegiveis(uid)
        if canais:
            usuarios.append(dict(id=uid, username=u.get('username') or _('Sem nome'), channels=canais))
    return jsonify(success=True, users=usuarios, channels=catalogo.motivos, variables=VARIAVEIS)


@administrativo
@limiter.limit('90 per minute')  # O limite padrão de 50/h interromperia o polling.
def estado_da_campanha(tid):
    linha = execucao.buscar(tid)
    if not linha:
        return jsonify(success=False, message=_('Campanha não encontrada.')), 404
    resumo = execucao.resumo(*linha)
    if resumo['status'] not in execucao.ATIVOS:
        resumo['retry_count'] = execucao.recusadas(tid).count()
    return jsonify(success=True, **resumo)


@administrativo
def cancelar(tid):
    if corpo().get('confirm') is not True:
        raise Invalida(_('Confirme o cancelamento.'))
    execucao.cancelar(tid)
    audit.registar('campanha.cancelar', 'campanha', tid)
    return jsonify(success=True)


@administrativo
def historico():
    args = request.args
    consulta = execucao.consulta()
    busca = args.get('q', '').strip()[:120]
    if busca:
        consulta = consulta.filter(db.or_(Task.payload.contains(busca, autoescape=True),
                                          Task.id.contains(busca, autoescape=True),
                                          BulkCampaign.admin.contains(busca, autoescape=True)))
    if args.get('status'):
        consulta = consulta.filter(func.coalesce(BulkCampaign.status, Task.status) == args['status'])
    if args.get('channel'):
        if args['channel'] not in CANAIS:
            raise Invalida(_('Canal inválido.'))
        consulta = consulta.filter(BulkCampaign.channels.contains(args['channel']))
    try:
        pagina = max(1, min(100000, int(args.get('page', 1))))
        for chave in ('from', 'to'):
            if args.get(chave):
                dia = datetime.strptime(args[chave], '%Y-%m-%d') + timedelta(days=int(chave == 'to'))
                limite = get_app_timezone().localize(dia).astimezone(
                    timezone.utc).replace(tzinfo=None)
                consulta = consulta.filter(Task.created_at >= limite if chave == 'from' else Task.created_at < limite)
    except (ValueError, OverflowError):
        raise Invalida(_('Período ou página inválida.')) from None
    linhas = consulta.order_by(Task.created_at.desc(), Task.id.desc()).offset((pagina-1)*10).limit(11).all()
    return jsonify(success=True, page=pagina, more=len(linhas) > 10,
                   items=[execucao.resumo(*linha) for linha in linhas[:10]])


def registrar(bp):
    for caminho, metodo, funcao in [
            ('', 'POST', bulk_notify), ('/preview', 'POST', previa), ('/contacts', 'GET', contatos),
            ('/<tid>/cancel', 'POST', cancelar), ('/<tid>', 'GET', estado_da_campanha), ('', 'GET', historico)]:
        nome = 'bulk_notify' if not caminho and metodo == 'POST' else 'bulk_' + funcao.__name__
        bp.add_url_rule('/bulk-notify' + caminho, endpoint=nome, methods=[metodo], view_func=funcao)
