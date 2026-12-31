"""Fila durável. O agendador e a rota oferecem trabalho ao mesmo consumidor."""
from collections import defaultdict
from datetime import timedelta
import json
import logging
import re
import threading
import time
import uuid

from flask import current_app
from flask_babel import gettext as _
from sqlalchemy import bindparam, tuple_
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.exc import IntegrityError

from ... import extensions as ext
from ...extensions import db
from ...config import load_or_create_config
from ...models import BulkTarget as Alvo, BulkProvider as Provedor
from ...models import BulkCampaign as Campanha, BulkDelivery as Entrega
from ...models import PixPayment, PushSubscription, UserProfile, Task, agora_utc
from .entrega import Transporte, Recusada, Adiar
from .privacidade import FINANCEIRAS
from .plano import CANAIS, Plano, Invalida, Alterada, SEGREDO, assinatura

logger = logging.getLogger(__name__)
NOME = 'bulk_notification'
ATIVOS = ('pending', 'running')
VAGAS = threading.BoundedSemaphore(8)
LIMITE = timedelta(minutes=5)


def consulta():
    return db.session.query(Task, Campanha).outerjoin(
        Campanha, Campanha.task_id == Task.id).filter(Task.name == NOME)


def buscar(tid):
    return consulta().filter(Task.id == tid).populate_existing().first()


def dados_antigos(tarefa):
    try:
        dados = json.loads(tarefa.payload or '{}')
        return dados if isinstance(dados, dict) else {}
    except ValueError:
        return {}


def resumo(tarefa, campanha):
    inicio = tarefa.started_at
    fim = tarefa.completed_at
    antigos = dados_antigos(tarefa)
    mensagem = antigos.get('message')
    if not isinstance(mensagem, str) or SEGREDO.search(mensagem):
        mensagem = ''
    totais = campanha.totals if campanha else {}
    return dict(task_id=tarefa.id, status=campanha.status if campanha else tarefa.status,
                admin=campanha.admin if campanha else None,
                audience=campanha.audience if campanha else antigos.get('target_audience'),
                channels=campanha.channels.split(',') if campanha and campanha.channels else [],
                parent_id=campanha.parent_id if campanha else None,
                message=mensagem,
                created=tarefa.created_at.isoformat() + 'Z' if tarefa.created_at else None,
                started=inicio.isoformat() + 'Z' if inicio else None, ended=fim.isoformat() + 'Z' if fim else None,
                duration=round(max(0, ((fim or agora_utc()) - inicio).total_seconds()), 2) if inicio else None,
                cancelling=bool(campanha and campanha.cancel_requested),
                current=totais.get('processed', tarefa.progress_current), total=totais.get('eligible', tarefa.progress_total),
                totals=totais, legacy=not totais)


def recusadas(tid, reserva=None):
    return Entrega.query.filter_by(task_id=tid, status='failed', retry_id=reserva)


def falhas_de(tid, reserva=None):
    falhas = defaultdict(list)
    linhas = recusadas(tid, reserva)
    for uid, canal in linhas.with_entities(Entrega.media_user_id, Entrega.channel):
        falhas[uid].append(canal)
    return falhas


def nao_iniciadas(tid, reserva=None):
    tentativa = db.session.query(Entrega.task_id).filter(
        Entrega.task_id == Alvo.task_id, Entrega.channel == Alvo.channel,
        Entrega.media_user_id == Alvo.media_user_id).exists()
    return Alvo.query.filter_by(task_id=tid, child=reserva).filter(~tentativa)


def restantes(tid, reserva=None):
    pares = defaultdict(list)
    for linha in nao_iniciadas(tid, reserva).yield_per(400):
        pares[linha.media_user_id].append(linha.channel)
    return pares


def destinos_de(tid):
    return {(uid, canal): destino for uid, canal, destino in db.session.query(
        Alvo.media_user_id, Alvo.channel, Alvo.destination).filter(Alvo.task_id == tid).yield_per(400)}


def preparar(dados, atualizar=False):
    if 'test' in dados:
        if dados['test'] is not True or set(dados) - {
                'test', 'message', 'channels', 'phone', 'device_id', 'confirmation', 'idempotency_key', 'confirm', 'confirm_shared'}:
            raise Invalida(_('O teste usa exclusivamente o destino administrativo configurado.'))
        return Plano(dict(dados, target_audience='test'))
    if {'confirm', 'confirm_shared', 'phone', 'device_id', 'sealed_phone'} & dados.keys():
        raise Invalida(_('Use a ação de teste.'))
    if 'parent_id' not in dados:
        if 'resume' in dados:
            raise Invalida(_('Informe a campanha original.'))
        return Plano(dados, atualizar=atualizar)
    if set(dados) - {'parent_id', 'confirmation', 'idempotency_key', 'acknowledge', 'resume'}:
        raise Invalida(_('O reenvio aceita apenas a campanha de origem.'))
    pai = dados['parent_id']
    linha = buscar(pai) if isinstance(pai, str) else None
    if not linha or not linha[1] or linha[1].status in ATIVOS:
        raise Invalida(_('Campanha indisponível para reenvio.'))
    if not isinstance(dados.get('resume', False), bool):
        raise Invalida(_('Ação de continuação inválida.'))
    retomar = dados.get('resume') is True
    if linha[1].audience == 'test':
        raise Invalida(_('Use um novo teste administrativo.'))
    if retomar and linha[1].status not in ('interrupted', 'cancelled'):
        raise Invalida(_('Apenas campanhas interrompidas ou canceladas permitem continuação.'))
    falhas = restantes(pai) if retomar else falhas_de(pai)
    if retomar and not falhas:
        raise Invalida(_('Não há um plano retido com envios comprovadamente não iniciados.'))
    if not falhas:
        raise Invalida(_('Não há falhas confirmadas disponíveis para reenvio.'))
    original = dados_antigos(linha[0])
    originais = destinos_de(pai)
    db.session.commit()  # Encerrar a leitura antes de atualizar o diretório de mídia.
    # Recalcular os contatos, inclusive quando um dos canais originais foi desligado.
    plano = Plano(dict(message=original.get('message'), target_audience='specific',
                       user_ids=list(falhas)), falhas, atualizar, originais)
    plano.totais.update(selected=len(falhas), ignored=len(falhas)-len(plano.destinos))
    if retomar and not plano.destinos and plano.alterados:
        raise Alterada(_('Destinos alterados ou indisponíveis: %(n)s. Crie uma nova campanha.', n=sum(plano.alterados.values())))
    plano.vincular(pai, retomar)
    return plano


def criar(dados, admin, chave):
    if not isinstance(chave, str) or not re.fullmatch(r'[\w.-]{8,128}', chave):
        raise Invalida(_('Chave de envio inválida ou ausente.'))
    tid = str(uuid.uuid5(uuid.NAMESPACE_URL, f'bulk/{admin}/{chave}'))
    digest = assinatura({k: v for k, v in dados.items() if k not in ('confirmation', 'idempotency_key')})

    def existente():
        atual = db.session.get(Campanha, tid)
        if atual and atual.request_hash != digest:
            raise Alterada(_('Chave já utilizada por outra solicitação.'))
        return atual

    if existente():
        return tid, False
    db.session.commit()
    plano = preparar(dados, atualizar=True)
    plano.verificar(dados)
    if plano.teste and dados.get('confirm') is not True:
        raise Invalida(_('Confirme o envio de teste.'))
    if (plano.teste and {'discord', 'webhook'}.intersection(plano.dados['channels'])
            and dados.get('confirm_shared') is not True):
        raise Invalida(_('Confirme o envio de teste aos destinos compartilhados.'))
    if dados.get('confirmation') != plano.confirmacao:
        raise Alterada(_('Confira a nova prévia e confirme o público novamente.'))
    pai = plano.dados.get('parent_id')
    try:
        db.session.add(Task(id=tid, name=NOME, progress_total=len(plano.destinos),
                            payload=json.dumps(dict(plano.dados, confirmation=plano.assinatura, acknowledge=plano.revisar), ensure_ascii=False)))
        db.session.flush()
        db.session.add(Campanha(task_id=tid, admin=admin, request_hash=digest, parent_id=pai,
                                 audience=plano.publico_exibido, status='pending',
                                 channels=','.join(plano.dados['channels']), totals=plano.totais))
        db.session.flush()
        lote = []
        for uid, canais in plano.destinos.items():
            for canal in canais:
                lote.append(dict(task_id=tid, media_user_id=uid, channel=canal,
                                 destination=plano.identidade(uid, canal)))
                if len(lote) == 400:
                    db.session.bulk_insert_mappings(Alvo, lote)
                    lote = []
        if lote:
            db.session.bulk_insert_mappings(Alvo, lote)
        if pai:
            # Compare e reserve o conjunto exato, inclusive contra cliques de dois administradores.
            for canal, contagem in plano.totais['channels'].items():
                ids = [uid for uid, cs in plano.destinos.items() if canal in cs]
                reservadas = 0
                for i in range(0, len(ids), 400):
                    grupo = ids[i:i+400]
                    if plano.dados.get('resume'):
                        reservadas += nao_iniciadas(pai).filter(Alvo.channel == canal, Alvo.media_user_id.in_(
                            grupo)).update(dict(child=tid), synchronize_session=False)
                    else:
                        reservadas += recusadas(pai).filter(Entrega.channel == canal, Entrega.media_user_id.in_(
                            grupo)).update(dict(retry_id=tid), synchronize_session=False)
                if reservadas != contagem['total']:
                    raise Alterada(_('Reenvio já solicitado.'))
        db.session.commit()
    except Alterada:
        db.session.rollback()
        raise
    except IntegrityError:
        db.session.rollback()
        if existente():
            return tid, False
        raise
    disparar(tid)
    return tid, True


def emitir(tid, evento, estado, totais, cancelando=False):
    try:
        ext.socketio.emit('bulk_notification_' + evento,
                          dict(task_id=tid, status=estado, totals=totais, cancelling=cancelando, current=totais.get('processed', 0),
                               total=totais.get('eligible', 0)), namespace='/dashboard', to='bulk:' + tid)
    except Exception:
        logger.warning('Falha ao publicar progresso da campanha %s', tid)


def limite_global(config):
    return min(8, max(1, int(config.get('BULK_MAX_CAMPAIGNS', 2))))


def prontas(agora):
    return consulta().filter(Task.status == 'pending', db.or_(
        Campanha.next_at.is_(None), Campanha.next_at <= agora)).order_by(
            db.func.coalesce(Campanha.next_at, Task.created_at), Task.id)


def adquirir(tid, config=None):
    """O primeiro comando de escrita decide o dono até no SQLite."""
    limite = limite_global(config or load_or_create_config())
    agora = agora_utc()
    # Evitar que novas chegadas imediatas passem à frente de uma fila antiga.
    elegiveis = prontas(agora).with_entities(Task.id).limit(limite).subquery()
    dono = str(uuid.uuid4())
    if Task.query.filter_by(id=tid, name=NOME, status='pending').filter(
            Task.id.in_(db.select(elegiveis.c.id))).update(
            dict(status='running', started_at=db.func.coalesce(Task.started_at, agora)), synchronize_session=False) != 1:
        db.session.rollback()
        return None
    campanha = db.session.get(Campanha, tid, populate_existing=True)
    if not campanha:
        campanha = Campanha(task_id=tid, status='pending')
        db.session.add(campanha)
    elif campanha.status != 'pending' or campanha.cancel_requested:
        db.session.rollback()
        return None
    ocupadas = {n for n, in db.session.query(Campanha.slot).filter(Campanha.slot.isnot(None))}
    vaga = next((i for i in range(limite) if i not in ocupadas), None)
    # Mesmo com uma vaga livre, não ultrapassar pendências mais antigas.
    prontas_antes = prontas(agora).with_entities(Task.id, Task.created_at, Campanha.next_at).limit(limite).all()
    if prontas_antes:
        # O UPDATE condicional tirou a própria tarefa da fila nesta transação.
        atual = db.session.get(Task, tid, populate_existing=True)
        ordem = (campanha.next_at or atual.created_at or agora, tid)
        ocupacao = len(ocupadas) + sum(((n or c or agora), t) < ordem for t, c, n in prontas_antes)
    else:
        ocupacao = len(ocupadas)
    if vaga is None or ocupacao >= limite:
        db.session.rollback()
        return None
    campanha.status, campanha.heartbeat, campanha.owner = 'running', agora, dono
    campanha.slot, campanha.next_at = vaga, None
    existentes = {c for c, in db.session.query(Provedor.channel)}
    for c in set(CANAIS) - existentes:
        db.session.add(Provedor(channel=c))
    try:
        db.session.commit()  # A restrição UNIQUE arbitra processos em bancos com escritores simultâneos.
    except IntegrityError:
        db.session.rollback()
        return None
    return dono


def _liberar(tid, pai):
    if pai:
        # A reserva de uma tentativa já iniciada nunca volta ao pai.
        iniciadas = db.session.query(Entrega.media_user_id, Entrega.channel).filter_by(task_id=tid)
        Alvo.query.filter_by(task_id=pai, child=tid).filter(
            ~tuple_(Alvo.media_user_id, Alvo.channel).in_(iniciadas)).update(
            dict(child=None), synchronize_session=False)
        Entrega.query.filter_by(task_id=pai, retry_id=tid).filter(
            ~tuple_(Entrega.media_user_id, Entrega.channel).in_(iniciadas)).update(
            dict(retry_id=None), synchronize_session=False)


def _reconciliar(tid, totais):
    # A leitura única do diário também cobre quedas entre canais da mesma pessoa.
    totais.pop('waiting', None)
    grupos = defaultdict(list)
    previstos = {}
    for canal in totais['channels'].values():
        canal.update(accepted=0, failed=0, unknown=0)
    registros = Entrega.query.filter_by(task_id=tid)
    for uid, canal, resultado, quantidade in registros.with_entities(
            Entrega.media_user_id, Entrega.channel, Entrega.status, Entrega.planned).yield_per(500):
        if resultado == 'waiting':
            continue
        previstos[uid] = quantidade
        totais['channels'][canal][resultado] += 1
        grupos[uid].append(resultado)
    totais.update(processed=len(grupos), accepted=0, partial=0, failed=0, unknown=0)
    for uid, resultados in grupos.items():
        totais[classificar(resultados, previstos[uid])] += 1


def _encerrar_plano(tid):
    # O plano mínimo já contém os pares. O histórico não precisa guardar IDs
    # duplicados no JSON da tarefa nem a assinatura da prévia.
    tarefa = db.session.get(Task, tid, populate_existing=True)
    dados = dados_antigos(tarefa)
    if 'confirmation' in dados:
        tarefa.payload = json.dumps(dict(message=dados.get('message'),
                                        target_audience=dados.get('target_audience')), ensure_ascii=False)
    Entrega.query.filter_by(task_id=tid, status='waiting').update(
        dict(status='cancelled', reason=None), synchronize_session=False)


def finalizar(tid, dono, estado, totais, vencida=None, *, revisar=False):
    consulta_dono = Campanha.query.filter_by(task_id=tid, status='running', owner=dono)
    if vencida:
        consulta_dono = consulta_dono.filter(Campanha.heartbeat < vencida)
    if consulta_dono.update(dict(owner=None, slot=None, next_at=None, status=estado), synchronize_session=False) != 1:
        db.session.rollback()
        return
    campanha = db.session.get(Campanha, tid, populate_existing=True)
    if campanha.cancel_requested and not vencida:
        estado = 'cancelled'
    Provedor.query.filter_by(owner=dono).update(dict(owner=None, expires_at=None), synchronize_session=False)
    Entrega.query.filter_by(task_id=tid, status='processing').update(
        dict(status='unknown', reason='uncertain'), synchronize_session=False)
    if totais is None:
        totais = campanha.totals
    if estado in ('interrupted', 'cancelled', 'failed') and totais:
        _reconciliar(tid, totais)
    if revisar:
        totais['review_required'] = True
    _encerrar_plano(tid)
    campanha.status, campanha.totals = estado, totais
    campanha.cancel_requested = False
    flag_modified(campanha, 'totals')
    # Se a filha puder continuar, a reserva pertence só a ela.
    if estado == 'failed':
        _liberar(tid, campanha.parent_id)
    Task.query.filter_by(id=tid, name=NOME).update(
        dict(status='completed' if estado == 'completed' else 'failed', result=estado,
             completed_at=agora_utc(), progress_current=totais.get('processed', 0)), synchronize_session=False)
    db.session.commit()
    emitir(tid, 'error' if estado in ('failed', 'interrupted') else 'end', estado, totais)


def cancelar(tid):
    if Task.query.filter_by(id=tid, name=NOME, status='pending').update(
            dict(status='failed', result='cancelled', completed_at=agora_utc()), synchronize_session=False):
        campanha = db.session.get(Campanha, tid, populate_existing=True)
        if campanha:
            campanha.status = 'cancelled'
            campanha.next_at = None
            if campanha.totals.get('waiting'):
                _reconciliar(tid, campanha.totals)
                flag_modified(campanha, 'totals')
                Task.query.filter_by(id=tid).update(dict(progress_current=campanha.totals['processed']))
            _encerrar_plano(tid)
        else:
            db.session.add(Campanha(task_id=tid, status='cancelled'))
        db.session.commit()
        emitir(tid, 'end', 'cancelled', buscar(tid)[1].totals)
    elif Campanha.query.filter_by(task_id=tid, status='running').update(
            dict(cancel_requested=True), synchronize_session=False):
        db.session.commit()
        emitir(tid, 'progress', 'running', buscar(tid)[1].totals, cancelando=True)
    else:
        db.session.rollback()
        raise Alterada(_('A campanha não está em andamento.'))


class Parar(Exception):
    pass


def classificar(resultados, previstos):
    if 'unknown' in resultados:
        return 'unknown'
    if 'accepted' in resultados:
        return 'accepted' if resultados.count('accepted') == previstos else 'partial'
    return 'failed'


def vinculo(plano, uid, canal):
    """Condição da própria reserva. Não abre uma leitura por destinatário."""
    if canal == 'push':
        aparelhos = [(a['id'], a['endpoint'], a['auth'], a['p256dh']) for a in plano.aparelhos[uid]]
        sub = PushSubscription
        pertence = db.select(db.func.count()).select_from(sub).where(
            sub.media_user_id == (None if plano.teste else uid),
            tuple_(sub.id, sub.endpoint, sub.auth, sub.p256dh).in_(aparelhos)).scalar_subquery() == len(aparelhos)
        if plano.teste:
            return pertence
        # Não permita uma troca de servidor entre o planejamento e a reserva.
        conflito = db.select(UserProfile.media_user_id).where(
            UserProfile.media_user_id == uid, UserProfile.media_server_type.isnot(None),
            UserProfile.media_server_type != '', UserProfile.media_server_type != plano.servidor[0]).exists()
        return db.and_(pertence, ~conflito)
    if plano.teste:
        return None
    rota = plano.rotas.get(canal)
    campo = rota.campo if rota else {'whatsapp': 'phone_number', 'telegram': 'telegram_id',
                                      'discord': 'discord_user_id'}.get(canal)
    perfil = plano.perfis.get(uid, {})
    condicoes = []
    if campo in ('telegram_id', 'phone_number', 'discord_user_id'):
        coluna = 'telegram_user' if campo == 'telegram_id' else campo
        if coluna in perfil:
            condicoes.append(getattr(UserProfile, coluna) == perfil[coluna])
    if plano.campos[canal] & FINANCEIRAS:
        # Mesmo durante uma passagem longa, uma renovação ou confirmação
        # entre dois envios invalida a reserva antes de chamar o provedor.
        condicoes.extend([UserProfile.screen_limit == perfil.get('screen_limit'),
                          UserProfile.expiration_date == perfil.get('expiration_date')])
        for estado in ('PROCESSANDO', 'CONCLUIDA'):
            quantidade = plano.pagamentos.get(uid, {}).get(estado, (0,))[0]
            condicoes.append(db.select(db.func.count()).select_from(PixPayment).where(
                PixPayment.media_user_id == uid, PixPayment.status == estado).scalar_subquery() == quantidade)
    if condicoes:
        return db.select(UserProfile.media_user_id).where(
            UserProfile.media_user_id == uid, UserProfile.media_server_type == perfil.get('media_server_type'),
            *condicoes).exists()


def executar(tid, dono, plano):
    """Uma passagem pelos canais prontos. O que aguarda volta à fila sem ocupar vaga."""
    totais = plano.totais
    controle = Campanha.query.filter_by(task_id=tid, owner=dono, status='running', cancel_requested=False)
    anteriores = {(uid, canal): (estado, vezes or 1) for uid, canal, estado, vezes in
                  db.session.query(Entrega.media_user_id, Entrega.channel, Entrega.status, Entrega.attempts)
                  .filter(Entrega.task_id == tid)}
    completos = defaultdict(list)
    for (uid, canal), (estado, vezes) in anteriores.items():
        if estado == 'waiting':
            continue
        if estado not in ('accepted', 'failed', 'unknown') or canal not in plano.destinos.get(uid, ()):
            raise Alterada()
        totais['channels'][canal][estado] += 1
        completos[uid].append(estado)
    for uid, resultados in completos.items():
        if len(resultados) == len(plano.destinos[uid]):
            totais['processed'] += 1
            totais[classificar(resultados, len(resultados))] += 1
    if not controle.update(dict(audience=plano.publico_exibido, channels=','.join(plano.dados['channels']),
                                totals=totais, heartbeat=agora_utc()), synchronize_session=False):
        db.session.rollback()
        return finalizar(tid, dono, 'cancelled', totais)
    Task.query.filter_by(id=tid).update(dict(progress_total=len(plano.destinos)))
    db.session.commit()
    emitir(tid, 'start', 'running', totais)

    def verificar():
        agora = agora_utc()
        if not controle.filter(Campanha.heartbeat >= agora - LIMITE).update(
                dict(heartbeat=agora), synchronize_session=False):
            db.session.rollback()
            raise Parar()
        Provedor.query.filter_by(owner=dono).update(dict(expires_at=agora+LIMITE), synchronize_session=False)
        db.session.commit()

    def pausa(segundos):
        while segundos > 1:
            ext.notifier_manager._sleep(1)
            verificar()
            segundos -= 1
        if segundos:
            ext.notifier_manager._sleep(segundos)
        verificar()

    def atualizar_aparelhos():
        aceitos = transporte.aparelhos_aceitos
        if plano.teste and aceitos:
            # IN com (id, NULL) nunca compara como verdadeiro em SQL.
            PushSubscription.query.filter_by(id=aceitos[0][0], media_user_id=None).update(
                dict(last_success_at=agora_utc()), synchronize_session=False)
            aceitos.clear()
        for i in range(0, len(aceitos), 100):
            PushSubscription.query.filter(tuple_(PushSubscription.id, PushSubscription.media_user_id).in_(
                aceitos[i:i+100])).update(dict(last_success_at=agora_utc()), synchronize_session=False)
        aceitos.clear()

    bloqueados = {}
    espera = totais['waiting'] = {}

    def suspender(canal, ate):
        bloqueados[canal] = ate
        n = totais['channels'][canal]
        faltam = n['total'] - n['accepted'] - n['failed'] - n['unknown']
        if faltam:
            espera[canal] = dict(until=ate.isoformat() + 'Z', count=faltam)

    # Reutilizar os comandos no laço de envio. A posse da campanha é conferida
    # em cada transação. Só o resumo publicado precisa ser serializado em JSON.
    tabela = Campanha.__table__
    diario = Entrega.__table__
    provedor = Provedor.__table__
    batimento = tabela.update().where(
        tabela.c.task_id == tid, tabela.c.owner == dono, tabela.c.status == 'running',
        tabela.c.cancel_requested.is_(False), tabela.c.heartbeat >= bindparam('validade'))
    registrar_resposta = diario.update().where(
        diario.c.task_id == tid, diario.c.media_user_id == bindparam('pessoa'),
        diario.c.channel == bindparam('via'), diario.c.status == 'processing')
    reservar = provedor.update().where(
        provedor.c.channel == bindparam('via'),
        db.or_(provedor.c.next_at.is_(None), provedor.c.next_at <= bindparam('agora')),
        db.or_(provedor.c.owner.is_(None), provedor.c.expires_at < bindparam('agora'),
               provedor.c.owner == dono))
    liberar = provedor.update().where(provedor.c.channel == bindparam('via'), provedor.c.owner == dono)
    iniciar = diario.insert()

    def registrar(anterior, proxima=None, publicar=False):
        # A resposta e a próxima reserva dividem uma transação curta. A reserva
        # passa a incerta se o processo morrer antes de registrar o resultado.
        agora = agora_utc()
        conexao = db.session.connection()
        parametros = dict(heartbeat=agora, validade=agora - LIMITE)
        if publicar or proxima is None:
            parametros['totals'] = totais
        alteradas = conexao.execute(batimento, parametros).rowcount
        if not alteradas:
            db.session.rollback()
            if not Campanha.query.filter_by(task_id=tid, status='running', owner=dono,
                                             cancel_requested=True).update(dict(heartbeat=agora), synchronize_session=False):
                db.session.rollback()
                raise Parar()
            conexao = db.session.connection()
        if anterior:
            uid, canal, resultado, motivo, ate = anterior
            if conexao.execute(registrar_resposta, dict(pessoa=uid, via=canal,
                                                       status=resultado, reason=motivo)).rowcount != 1:
                raise Alterada()
            if not alteradas or ate or not proxima or proxima[1] != canal:
                conexao.execute(liberar, dict(via=canal, owner=None, expires_at=None, next_at=ate))
        if publicar or len(transporte.aparelhos_aceitos) >= 100 or not proxima:
            atualizar_aparelhos()
        if publicar and alteradas:
            Task.query.filter_by(id=tid).update(dict(progress_current=totais['processed']), synchronize_session=False)
        reservado = False
        if proxima and alteradas:
            uid, canal = proxima
            condicao = vinculo(plano, uid, canal)
            comando = reservar.where(condicao) if condicao is not None else reservar
            if conexao.execute(comando, dict(via=canal, agora=agora, owner=dono,
                                               expires_at=agora+LIMITE)).rowcount == 1:
                tentativa = anteriores.get(proxima, (None, 0))[1] + 1
                dados = dict(status='processing', attempted_at=agora, attempts=tentativa, reason=None)
                if proxima in anteriores:
                    if not Entrega.query.filter_by(task_id=tid, media_user_id=uid, channel=canal,
                            status='waiting').update(dados, synchronize_session=False):
                        raise Alterada()
                else:
                    conexao.execute(iniciar, dict(task_id=tid, media_user_id=uid, channel=canal,
                                                 planned=len(plano.destinos[uid]), **dados))
                transporte.tentativa = tentativa
                transporte.atraso = None
                reservado = True
            else:
                if condicao is not None and not conexao.scalar(db.select(condicao)):
                    db.session.commit()  # Preservar o resultado anterior.
                    raise Alterada()
                ate = db.session.query(Provedor.next_at).filter_by(channel=canal).scalar()
                suspender(canal, ate if ate and ate > agora else agora + timedelta(seconds=1))
        db.session.commit()
        if not alteradas:
            raise Parar()
        return reservado

    transporte = Transporte(plano, tid, pausa, anteriores)
    ultimo = time.monotonic()
    try:
        intervalo = max(0, float(plano.config.get('BULK_SEND_INTERVAL_SECONDS', 0.2)))
        anterior = None
        iniciou = False
        for indice, (uid, canais) in enumerate(plano.destinos.items()):
            prontos = [c for c in canais if c not in bloqueados and
                       anteriores.get((uid, c), ('waiting',))[0] == 'waiting']
            if not prontos:
                continue
            if iniciou and intervalo:
                if intervalo > 1:
                    pausa(intervalo)
                else:
                    ext.notifier_manager._sleep(intervalo)
            elif indice and indice % 20 == 0:
                ext.notifier_manager._sleep(0)
            valores = plano.valores(uid, link=transporte.links.get(uid)) if plano.usados(uid) else {}
            for canal in prontos:
                try:
                    if plano.teste:
                        # Outra entrega pode ter levado tempo. Confira novamente
                        # a configuração e a titularidade antes de cada reserva.
                        revisao = Plano(plano.dados)
                        if revisao.assinatura != plano.assinatura:
                            raise Alterada()
                    pedido = transporte.montar(uid, canal, valores)
                except Exception:
                    if anterior:
                        registrar(anterior)
                    raise
                reservado = registrar(anterior, (uid, canal))
                anterior = None
                if not reservado:
                    continue
                iniciou = True
                motivo = ate = None
                try:
                    transporte.enviar(uid, canal, pedido)
                    resultado = 'accepted'
                except Adiar:
                    if transporte.tentativa >= transporte.maximo:
                        resultado, motivo = 'failed', 'exhausted'
                    else:
                        resultado, motivo = 'waiting', 'backoff'
                except Recusada:
                    resultado, motivo = 'failed', 'rejected'
                except Parar:
                    raise
                except Exception:
                    resultado, motivo = 'unknown', 'uncertain'
                if resultado != 'waiting':
                    completos[uid].append(resultado)
                    totais['channels'][canal][resultado] += 1
                if transporte.atraso is not None:
                    ate = agora_utc() + timedelta(seconds=min(transporte.atraso, 315360000))
                    suspender(canal, ate)
                anterior = (uid, canal, resultado, motivo, ate)
            if len(completos[uid]) == len(canais):
                totais['processed'] += 1
                totais[classificar(completos[uid], len(canais))] += 1
            publicar = time.monotonic() - ultimo >= .75
            if intervalo or publicar or (anterior and anterior[-1]):
                registrar(anterior, publicar=publicar)
                anterior = None
            if publicar:
                emitir(tid, 'progress', 'running', totais)
                ultimo = time.monotonic()
        if anterior:
            registrar(anterior)
        if espera:
            proximo = min(bloqueados[c] for c in espera)
            if not controle.update(dict(status='pending', slot=None, owner=None, next_at=proximo,
                                        heartbeat=agora_utc(), totals=totais), synchronize_session=False):
                db.session.rollback()
                raise Parar()
            Task.query.filter_by(id=tid).update(dict(status='pending', progress_current=totais['processed']))
            db.session.commit()
            emitir(tid, 'progress', 'pending', totais)
            return
        aceitas = sum(c['accepted'] for c in totais['channels'].values())
        estado = 'completed' if totais['accepted'] == len(plano.destinos) and aceitas else (
            'partial' if aceitas else 'failed')
        finalizar(tid, dono, estado, totais)
    except Parar:
        atualizar_aparelhos()
        finalizar(tid, dono, 'interrupted', None)
    finally:
        transporte.http.close()


def consumir(tid):
    dono = adquirir(tid)
    if not dono:
        return
    try:
        tarefa, campanha = buscar(tid)
        dados = dados_antigos(tarefa)
        # Mesmo o início imediato pode esperar. Releia os vínculos após
        # adquirir a vaga, sem segurar transação durante a consulta externa.
        if not campanha.request_hash:
            raise Alterada()
        pai = campanha.parent_id
        retomar = dados.get('resume') is True
        reserva = (restantes if retomar else falhas_de)(pai, tid) if pai else None
        originais = destinos_de(pai) if pai else None
        alvos = destinos_de(tid)
        totais = campanha.totals
        db.session.commit()
        if (dados.get('test') is True) != (campanha.audience == 'test'):
            raise Alterada()
        plano = Plano(dados, reserva, atualizar=True, originais=originais)
        if pai:
            plano.vincular(pai, retomar)
        plano.verificar(dados)
        if (dados.get('confirmation') != plano.assinatura or dados.get('parent_id') != pai or
                alvos != {(uid, c): plano.identidade(uid, c) for uid, cs in plano.destinos.items() for c in cs}):
            raise Alterada()
        if pai:
            for campo in ('selected', 'ignored', 'changed', 'changed_channels', 'missing', 'no_contact',
                          'variables', 'affected', 'incompatible'):
                plano.totais[campo] = totais[campo]
        executar(tid, dono, plano)
    except Exception as erro:
        db.session.rollback()
        logger.error('Falha na campanha %s (%s)', tid, type(erro).__name__)
        # Se o contexto mudou durante a espera, não refazer tentativas:
        # expor só as nunca iniciadas para nova revisão pelo administrador.
        houve_tentativas = Entrega.query.filter_by(task_id=tid).first() is not None
        finalizar(tid, dono, 'interrupted' if houve_tentativas else 'failed', None,
                  revisar=isinstance(erro, Invalida))


def disparar(tid):
    app = current_app._get_current_object()
    if not VAGAS.acquire(blocking=False):
        return  # Continua pendente para o próximo ciclo do agendador.

    def trabalho():
        try:
            with app.test_request_context('/'):
                consumir(tid)
        except Exception as erro:
            # Erros de banco podem carregar os parâmetros SQL. A fila ou a
            # reconciliação de heartbeat resolverá a pendência.
            logger.error('Execução de %s indisponível (%s)', tid, type(erro).__name__)
        finally:
            VAGAS.release()

    try:
        ext.socketio.start_background_task(trabalho)
    except Exception:
        VAGAS.release()
        logger.warning('Campanha %s na fila do agendador', tid)


def processar_fila():
    limite = agora_utc() - LIMITE
    vencidas = Campanha.query.filter(Campanha.status == 'running', Campanha.heartbeat < limite)
    for tid, dono in vencidas.with_entities(Campanha.task_id, Campanha.owner).all():
        finalizar(tid, dono, 'interrupted', None, limite)
    # Tarefas antigas não têm heartbeat nem um registro seguro de tentativas.
    antigas = consulta().filter(Task.status == 'running', Campanha.task_id.is_(None),
                                db.func.coalesce(Task.started_at, Task.created_at) < limite)
    for tarefa, _campanha in antigas.all():
        if Task.query.filter_by(id=tarefa.id, status='running').update(
                dict(status='failed', result='interrupted', completed_at=agora_utc())):
            db.session.add(Campanha(task_id=tarefa.id, status='interrupted'))
    db.session.commit()
    # Durante um adiamento não há dono nem vaga. O agendador dá sinal de vida.
    Campanha.query.filter(Campanha.status == 'pending', Campanha.next_at > agora_utc()).update(
        dict(heartbeat=agora_utc()), synchronize_session=False)
    limite_fila = limite_global(load_or_create_config())
    ids = prontas(agora_utc()).with_entities(Task.id).limit(limite_fila).all()
    db.session.commit()
    for tid, in ids:
        disparar(tid)


def limpar_historico():
    # Após 90 dias conservar apenas o resumo e a chave de idempotência.
    expirar = consulta().filter(Campanha.retained.is_(True), Task.completed_at < agora_utc()-timedelta(days=90),
                                ~Campanha.status.in_(ATIVOS))
    while lote := expirar.with_entities(Task.id).limit(50).all():
        ids = [tid for tid, in lote]
        Alvo.query.filter(Alvo.task_id.in_(ids)).delete(synchronize_session=False)
        Entrega.query.filter(Entrega.task_id.in_(ids)).delete(synchronize_session=False)
        Task.query.filter(Task.id.in_(ids)).update(dict(payload=None), synchronize_session=False)
        Campanha.query.filter(Campanha.task_id.in_(ids)).update(dict(retained=False), synchronize_session=False)
        db.session.commit()
