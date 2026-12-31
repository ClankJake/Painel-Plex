"""API administrativa de envio em massa."""
from datetime import datetime, timedelta, timezone
from functools import wraps
import logging

from flask import request, jsonify
from flask_babel import gettext as _
from flask_login import current_user
from werkzeug.exceptions import HTTPException
from sqlalchemy import func, case, and_

from ..auth import admin_required, login_required
from ...extensions import db, limiter
from ...models import Task, BulkCampaign, BulkDelivery, BulkTarget, UserProfile
from ...services import audit
from ...services.campanhas import execucao
from ...services.campanhas.privacidade import catalogo_variaveis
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
        except HTTPException:
            raise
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
    if 'test' in dados:
        raise Invalida(_('Use a ação de teste.'))
    chave = request.headers.get('Idempotency-Key') or dados.get('idempotency_key')
    tid, nova = execucao.criar(dados, str(current_user.id), chave)
    if nova:
        if 'parent_id' in dados:
            acao = 'campanha.continuar' if dados.get('resume') else 'campanha.reenviar'
            alterados = db.session.get(BulkCampaign, tid).totals.get('changed', 0)
            audit.registar(acao, 'campanha', tid, detalhes={'destinos_alterados_ou_indisponiveis': alterados})
        else:
            audit.registar('campanha.criar', 'campanha', tid)
    return jsonify(success=True, task_id=tid, created=nova), 202 if nova else 200


@administrativo
@limiter.limit('3 per minute', override_defaults=False)
def teste_campanha():
    dados = corpo()
    if dados.get('test') is not True or dados.get('confirm') is not True:
        raise Invalida(_('Confirme o envio administrativo de teste.'))
    tid, nova = execucao.criar(dados, str(current_user.id), dados.get('idempotency_key'))
    if nova:
        audit.registar('campanha.teste', 'campanha', tid)
    return jsonify(success=True, task_id=tid, created=nova), 202 if nova else 200


@administrativo
def previa():
    return jsonify(success=True, **execucao.preparar(corpo()).previa())


@administrativo
def contatos():
    catalogo = Catalogo(atualizar=request.args.get('refresh') == '1')
    usuarios = []
    for uid, u in catalogo.usuarios.items():
        canais = catalogo.elegiveis(uid)
        if canais:
            usuarios.append(dict(id=uid, username=u.get('username') or _('Sem nome'), channels=canais))
    motivos = dict(catalogo.motivos)
    for canal in catalogo.invalidos:
        motivos[canal] = motivos[canal] or _('Confira o campo de destino individual nas configurações.')
    push = dict(enabled=catalogo.config.get('PUSH_ENABLED') is True, operational=catalogo.push_operacional,
                available=not motivos['push'],
                users=len(catalogo.aparelhos), devices=sum(map(len, catalogo.aparelhos.values())))
    return jsonify(success=True, users=usuarios, channels=motivos, variables=VARIAVEIS,
                   placeholders=catalogo_variaveis(), push=push), 200, {'Cache-Control': 'no-store'}


@administrativo
def canais_teste():
    return jsonify(success=True, **Catalogo(teste=True).opcoes), 200, {'Cache-Control': 'no-store'}


@administrativo
@limiter.limit('90 per minute')  # O limite padrão de 50/h interromperia o polling.
def estado_da_campanha(tid):
    linha = execucao.buscar(tid)
    if not linha:
        return jsonify(success=False, message=_('Campanha não encontrada.')), 404
    resumo = execucao.resumo(*linha)
    resumo['expired'] = bool(linha[1] and not linha[1].retained)
    if resumo['status'] in ('cancelled', 'interrupted') and resumo['audience'] != 'test':
        resumo['resume_count'] = execucao.nao_iniciadas(tid).count()
    if resumo['status'] not in execucao.ATIVOS and resumo['audience'] != 'test':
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
            ('/test/channels', 'GET', canais_teste), ('', 'POST', bulk_notify), ('/test', 'POST', teste_campanha),
            ('/<tid>/deliveries', 'GET', entregas), ('/preview', 'POST', previa), ('/contacts', 'GET', contatos),
            ('/<tid>/cancel', 'POST', cancelar), ('/<tid>', 'GET', estado_da_campanha), ('', 'GET', historico)]:
        nome = 'bulk_notify' if not caminho and metodo == 'POST' else 'bulk_' + funcao.__name__
        bp.add_url_rule('/bulk-notify' + caminho, endpoint=nome, methods=[metodo], view_func=funcao)


@administrativo
def entregas(tid):
    linha = execucao.buscar(tid)
    if not linha:
        return jsonify(success=False, message=_('Campanha não encontrada.')), 404
    campanha = linha[1]
    if campanha and not campanha.retained:
        return jsonify(success=True, expired=True, items=[], counts={}, page=1, pages=0, total=0, more=False)
    pagina = request.args.get('page', 1, type=int)
    if not 1 <= pagina <= 100000:
        raise Invalida(_('Página inválida.'))
    alvo, entrega = BulkTarget, BulkDelivery
    # Campanhas anteriores ao plano imutável têm somente o diário.
    plano = db.session.query(alvo.task_id).filter_by(task_id=tid).first() is not None
    origem = alvo if plano else entrega
    ativo = campanha and campanha.status in execucao.ATIVOS
    estado = func.coalesce(entrega.status, 'pending' if ativo else 'cancelled')
    if not ativo:
        estado = case((estado == 'waiting', 'cancelled'), else_=estado)
    filho = func.coalesce(entrega.retry_id, alvo.child) if plano else entrega.retry_id
    nome = func.coalesce(UserProfile.username, UserProfile.name)
    consulta = db.session.query(origem.media_user_id, origem.channel, estado.label('estado'),
                                entrega.attempts, entrega.attempted_at, entrega.reason,
                                filho.label('filho'), nome.label('nome')).select_from(origem)
    if plano:
        consulta = consulta.outerjoin(entrega, and_(alvo.task_id == entrega.task_id,
            alvo.media_user_id == entrega.media_user_id, alvo.channel == entrega.channel))
    consulta = consulta.outerjoin(UserProfile, UserProfile.media_user_id == origem.media_user_id
                                  ).filter(origem.task_id == tid)
    busca = request.args.get('q', '').strip()[:80]
    if busca:
        consulta = consulta.filter(func.lower(nome).contains(busca.lower(), autoescape=True))
    if request.args.get('channel'):
        consulta = consulta.filter(origem.channel == request.args['channel'])
    contagem = {k: n for k, n in consulta.with_entities(estado, func.count()).group_by(estado)}
    filtro = request.args.get('status')
    total = contagem.get(filtro, 0) if filtro else sum(contagem.values())
    if filtro:
        consulta = consulta.filter(estado == filtro)
    linhas = consulta.order_by(nome, origem.media_user_id, origem.channel).offset((pagina-1)*15).limit(15).all()
    itens = []
    for registro in linhas:
        usuario = registro.nome or _('Sem nome')
        if registro.media_user_id == 'admin':
            usuario = _('Teste administrativo')
        if execucao.SEGREDO.search(usuario) or '@' in usuario or sum(c.isdigit() for c in usuario) >= 8:
            usuario = _('Nome protegido')
        itens.append(dict(username=usuario[:80], channel=registro.channel, status=registro.estado,
                          attempts=registro.attempts if registro.attempts is not None else (
                              0 if plano and not registro.attempted_at else None),
                          attempted=registro.attempted_at.isoformat() + 'Z' if registro.attempted_at else None,
                          reason=registro.reason if registro.reason in (
                              'uncertain', 'rejected', 'exhausted', 'backoff') else None,
                          reserved=bool(registro.filho)))
    return jsonify(success=True, counts=contagem, page=pagina, pages=(total+14)//15,
                   total=total, more=pagina*15 < total, items=itens)
