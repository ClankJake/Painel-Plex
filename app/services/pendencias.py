"""Trabalho recuperável salvo na mesma transação da mudança de estado."""

import json
from datetime import datetime, timezone
from uuid import NAMESPACE_URL, uuid5

from ..extensions import db
from ..models import Task


def chave(tipo, alvo):
    return str(uuid5(NAMESPACE_URL, f'painel/{tipo}/{alvo}'))


def existe(tipo, alvo):
    return db.session.get(Task, chave(tipo, alvo), populate_existing=True) is not None


def registrar(tipo, alvo):
    return db.session.merge(Task(id=chave(tipo, alvo), name=tipo, payload=str(alvo),
                          status='pending', started_at=None, progress_current=0))


def concluir(tipo, alvo):
    return Task.query.filter_by(id=chave(tipo, alvo)).delete(synchronize_session='fetch')


def pendentes(tipo, limite=10):
    linhas = (Task.query.filter_by(name=tipo, status='pending')
              .order_by(Task.started_at.asc().nullsfirst(), Task.created_at)
              .limit(limite).all())
    return [linha.payload for linha in linhas]


def iniciar(tipo, alvo):
    # O lock do chamador cobre a execução. Uma queda deixa a tarefa pendente
    # e a ordenação põe as tentativas recentes no fim da fila.
    tarefa = db.session.get(Task, chave(tipo, alvo), populate_existing=True)
    if not tarefa or tarefa.status != 'pending':
        return False
    tarefa.started_at = datetime.now(timezone.utc).replace(tzinfo=None)
    tarefa.progress_current += 1
    db.session.commit()
    return True


def acesso_restaurado(txid):
    tarefa = db.session.get(Task, chave('pix', txid))
    return json.loads(tarefa.result) if tarefa and tarefa.result else None


def registrar_acesso(txid, restauro):
    """Permite repetir a transação local sem reenviar um convite já emitido."""
    tarefa = db.session.get(Task, chave('pix', txid))
    if not tarefa:
        raise ValueError("Confirmação financeira indisponível.")
    # Nunca persistir as credenciais temporárias da recriação no Jellyfin.
    tarefa.result = json.dumps({k: restauro.get(k) for k in ('success', 'media_user_id', 'link', 'link_pendente')})
    db.session.commit()
