"""Reserva durável e recuperação do PIX. Uma consulta nunca emite cobrança."""
import base64
import hmac
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

import qrcode
from flask import current_app, request, session
from flask_login import current_user
from sqlalchemy import case, or_, select

from .. import extensions
from ..models import PixPayment, Task
from ..utils.identity import same_user
from . import pendencias
from .pricing_manager import dinheiro


def versao(perfil):
    """Uma aba aberta antes de outra renovação precisa recarregar as opções."""
    ultimo = PixPayment.query.filter_by(
        media_user_id=perfil['media_user_id'], deleted_at=None, status='CONCLUIDA',
    ).order_by(PixPayment.created_at.desc(), PixPayment.txid.desc()).first()
    dados = (perfil['media_user_id'], perfil.get('expiration_date'), perfil.get('screen_limit'),
             perfil.get('status'), ultimo.txid if ultimo else None)
    chave = current_app.secret_key
    return hmac.digest(chave.encode() if isinstance(chave, str) else chave,
                       repr(dados).encode(), 'sha256').hex()


def chave_pedido(uid, publico):
    chave = request.headers.get('Idempotency-Key')
    if chave and len(chave) <= 128:
        return sha256(f'{uid}/{publico}/{chave}'.encode()).hexdigest()


def reservar(usuario, valor, provedor, telas, cupom, credito, proporcional, original, chave):
    operacao = uuid4().hex
    # A chave provisória é também o txid definitivo na Efí. Nos outros dois
    # provedores o vínculo com o id remoto é feito pela referência externa.
    extensions.data_manager.create_pix_payment(
        operacao, usuario['media_user_id'], usuario['username'], valor, provedor, telas,
        operacao, cupom, referral_credit_used=credito, is_proration=proporcional,
        operation_id=operacao, request_key=chave, original_cents=int(dinheiro(original) * 100))
    return operacao


def validade(dados):
    """Aceita apenas instantes com fuso ou o calendário retornado pela Efí."""
    try:
        calendario = dados.get('calendario')
        if calendario:
            fim = datetime.fromisoformat(calendario['criacao']) + timedelta(seconds=int(calendario['expiracao']))
        else:
            fim = datetime.fromisoformat(dados.get('date_of_expiration') or dados.get('expiresAt'))
        if fim.tzinfo:
            return fim.astimezone(timezone.utc).isoformat()
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def vincular(operacao, txid, codigo=None, vencimento=None):
    if not operacao or not txid:
        return None
    campos = {PixPayment.txid: str(txid)}
    if codigo and isinstance(codigo, str) and len(codigo) <= 2048:
        # O webhook pode concluir a cobrança antes de a resposta de criação chegar.
        campos[PixPayment.pix_code] = case((PixPayment.status == 'ATIVA', codigo), else_=None)
    if vencimento:
        campos[PixPayment.expires_at] = vencimento
    mudou = PixPayment.query.filter(
        PixPayment.operation_id == operacao, PixPayment.txid.in_((operacao, str(txid))),
        PixPayment.deleted_at.is_(None),
    ).update(campos, synchronize_session=False)
    extensions.db.session.commit()
    return extensions.data_manager.get_pix_payment(str(txid)) if mudou else None


def pendente(uid):
    revisao = select(Task.payload).where(Task.name.in_(('pix_revisao', 'pix_divergencia')))
    return PixPayment.query.filter(
        PixPayment.media_user_id == uid, PixPayment.deleted_at.is_(None),
        or_(PixPayment.status == 'PROCESSANDO', PixPayment.txid.in_(revisao),
            (PixPayment.status == 'ATIVA') & (PixPayment.operation_id.isnot(None) |
             (PixPayment.created_at >= (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()))),
    ).order_by(PixPayment.created_at.desc(), PixPayment.txid.desc()).first()


def permitido(linha, perfil, publico):
    return not publico or (not linha.is_proration and linha.screens == (perfil.get('screen_limit') or 0))


def memorizar(linha):
    # Recibo da sessão somente para consulta. Continua válido durante a
    # rotação do link de pagamento, sem conceder uma nova autorização de compra.
    recibos = session.get('pix_receipts', [])
    identificador = linha.operation_id or linha.txid
    if identificador not in recibos:
        session['pix_receipts'] = [*recibos[-4:], identificador]


def titular(linha):
    return ((current_user.is_authenticated and same_user(current_user.id, linha.media_user_id))
            or (linha.operation_id or linha.txid) in session.get('pix_receipts', []))


def resumo(linha):
    memorizar(linha)
    revisao = pendencias.existe('pix_revisao', linha.txid)
    return dict(txid=linha.txid, screens=linha.screens, value=linha.value,
                status=linha.status, expires_at=linha.expires_at, is_proration=linha.is_proration,
                financial_confirmed=linha.status in ('PROCESSANDO', 'CONCLUIDA') or revisao,
                applied=linha.status == 'CONCLUIDA', requires_review=revisao or pendencias.existe('pix_divergencia', linha.txid),
                uncertain=linha.status == 'ATIVA' and not linha.pix_code)


def codigo_pix(linha):
    if not linha.pix_code:
        return {}
    imagem = BytesIO()
    try:
        qrcode.make(linha.pix_code).save(imagem, format='PNG')
    except (qrcode.exceptions.DataOverflowError, ValueError):
        return dict(pix_copy_paste=linha.pix_code)
    return dict(pix_copy_paste=linha.pix_code,
                qr_code_image='data:image/png;base64,' + base64.b64encode(imagem.getvalue()).decode('ascii'))
