# app/services/data_manager.py

import os
import hashlib
import json
import logging
import math
import secrets
import calendar
import pytz
from datetime import datetime, timedelta, timezone
from functools import wraps

from ..extensions import db
from . import pendencias
from ..models import (
    Invitation, BlockedUser, UserProfile, PixPayment, Notification, PasswordReset,
    UnlockedAchievement, ShortLink, Coupon, CouponUsage, Task, StreamTerminationLog,
    PushSubscription, ExclusaoDePerfil, agora_utc
)
from sqlalchemy import case, func, or_, select, String
from sqlalchemy.exc import IntegrityError
from flask_babel import gettext as _, ngettext
from collections import defaultdict
from tzlocal import get_localzone_name
from ..utils.identity import normalize_user_id
from ..utils.log_sanitizer import mask_code

logger = logging.getLogger(__name__)

# Janela em que uma cobrança por pagar ainda "segura" o crédito de indicações
# que reservou. Passado este tempo o PIX está, na prática, abandonado (os QR
# Codes expiram muito antes) e o saldo volta a ficar disponível.
RESERVED_CREDIT_MAX_AGE_HOURS = 24

# Mesma ideia para os cupões: uma cobrança gerada e ainda por pagar "segura" o
# uso do cupão que reservou. Sem isto, o limite de utilizações só era verificado
# na criação da cobrança e só descontado na confirmação — pelo meio, dezenas de
# pessoas podiam gerar cobranças com o mesmo cupão de uso único e pagá-las todas.
#
# A janela é curta de propósito: todos os provedores geram PIX com 20 minutos de
# validade, por isso uma cobrança mais antiga já não é pagável e não faz sentido
# continuar a segurar o cupão. Assim o limite fica protegido sem que um QR Code
# abandonado bloqueie o cupão (ou o próprio utilizador) durante horas.
RESERVED_COUPON_MAX_AGE_MINUTES = 30

# Quantas transações são trazidas de cada vez ao exportar o relatório CSV.
EXPORT_BATCH_SIZE = 500


# Quantos dias vale um link de pagamento, quando o config não diz outra coisa.
DIAS_DE_VALIDADE_DO_PAYMENT_TOKEN = 30


def _validade_do_payment_token(config=None):
    """A partir de quando um link de pagamento deixa de servir.

    `0` (ou um valor sem sentido) quer dizer SEM VALIDADE, que é o
    comportamento antigo — fica disponível para quem dependa de links de vida
    longa, mas não é o padrão: um token que nunca expira é uma credencial
    portadora eterna a viajar por Telegram e WhatsApp.
    """
    try:
        from ..config import load_or_create_config
        dias = int((config if config is not None else load_or_create_config()).get(
            'PAYMENT_TOKEN_VALIDITY_DAYS', DIAS_DE_VALIDADE_DO_PAYMENT_TOKEN))
    except (TypeError, ValueError):
        dias = DIAS_DE_VALIDADE_DO_PAYMENT_TOKEN

    if dias <= 0:
        return None
    # Guardada sem fuso, como o resto das colunas `DateTime` desta base de dados.
    return (datetime.now(timezone.utc) + timedelta(days=dias)).replace(tzinfo=None)


def tipo_de_servidor_configurado():
    """Que servidor de média este painel administra, para marcar o que grava.

    Lê-se do config e não do manager: isto corre em jobs de fundo e em rotas,
    e a camada de dados não deve depender de um objeto que pode ainda não ter
    sido construído.
    """
    try:
        from ..config import load_or_create_config
        from .media_server import resolve_media_server_type

        return resolve_media_server_type(load_or_create_config().get('MEDIA_SERVER_TYPE'))
    except Exception as e:  # pragma: no cover - defensivo
        logger.debug(f"Não foi possível determinar o tipo de servidor: {e}")
        return None


def normalize_coupon_code(code):
    """
    Forma canónica de um código de cupão: sem espaços à volta e em maiúsculas.

    A interface já enviava tudo em maiúsculas, mas só no JavaScript — quem
    chamasse a API diretamente conseguia criar 'promo25' e 'PROMO25' como cupões
    distintos, e um código guardado em maiúsculas nunca era encontrado quando o
    utilizador o escrevia em minúsculas.
    """
    if code is None:
        return None
    return str(code).strip().upper()

# --- HELPERS ---
def get_app_timezone():
    """Obtém o fuso horário real do sistema (respeita a variável TZ do Docker)."""
    tz_env = os.environ.get('TZ')
    if tz_env:
        try:
            return pytz.timezone(tz_env)
        except pytz.UnknownTimeZoneError:
            pass
    try: 
        return pytz.timezone(get_localzone_name())
    except Exception: 
        return pytz.UTC

# --- DECORADOR PARA TRANSAÇÕES DA BASE DE DADOS ---
def db_transaction(f):
    """
    Decorador para gerir transações da base de dados de forma automática.
    Efetua o commit em caso de sucesso ou o rollback em caso de erro.
    """
    @wraps(f)
    def wrapper(*args, **kwargs):
        try:
            result = f(*args, **kwargs)
            db.session.commit()
            return result
        except Exception as e:
            db.session.rollback()
            if any(k in f.__name__ for k in ('campanha', 'push', 'pix', 'renovacao', 'set_user_profile', 'add_unlocked_achievements')):
                # Os parâmetros SQL podem incluir credenciais, links de convite ou tokens.
                logger.error("Falha na operação %s (%s)", f.__name__, type(e).__name__)
            else:
                logger.error(f"Erro na transação da base de dados em {f.__name__}: {e}", exc_info=True)
            raise
    return wrapper


class DataManager:
    """Responsável por carregar e salvar dados da aplicação usando SQLAlchemy ORM."""
    
    def __init__(self):
        pass

    # --- MÉTODOS DE TAREFAS ---
    @db_transaction
    def create_task(self, name, payload):
        task = Task(name=name, payload=json.dumps(payload))
        db.session.add(task)
        db.session.flush() # 🛡️ Força a BD a gerar o ID antes de devolver o resultado!
        logger.info(f"Tarefa '{name}' criada na base de dados.")
        return self._row_to_dict(task)

    def get_next_pending_task(self, name):
        return Task.query.filter_by(name=name, status='pending').order_by(Task.created_at).with_for_update().first()

    @db_transaction
    def update_task(self, task_id, updates):
        task = Task.query.get(task_id)
        if task:
            for key, value in updates.items():
                if hasattr(task, key):
                    setattr(task, key, value)
            return self._row_to_dict(task)
        return None

    # --- MÉTODOS DE CUPÕES ---
    @db_transaction
    def create_coupon(self, details):
        """Cria ou restaura um cupão. Devolve None se o código já estiver em uso."""
        detalhes = dict(details)
        codigo = normalize_coupon_code(detalhes.get('code'))
        detalhes['code'] = codigo
        existentes = Coupon.query.filter(func.upper(Coupon.code) == codigo)
        # Um cupão visível tem prioridade sobre qualquer variante antiga apagada.
        existentes = existentes.order_by(
            Coupon.deleted_at.is_not(None), Coupon.code != codigo, Coupon.id
        )
        candidato = existentes.with_entities(Coupon.id).limit(1).scalar_subquery()

        # Começa pela escrita para serializar criações simultâneas no SQLite.
        # Ao restaurar a mesma linha, o ID, a contagem e os resgates são preservados.
        restaurados = Coupon.query.filter(
            Coupon.id == candidato, Coupon.deleted_at.is_not(None), Coupon.owner_id.is_(None)
        ).update({
            Coupon.code: codigo,
            Coupon.discount_type: detalhes.get('discount_type'),
            Coupon.value: detalhes.get('value'),
            Coupon.max_uses: detalhes.get('max_uses', 1),
            Coupon.expires_at: detalhes.get('expires_at'),
            Coupon.is_active: detalhes.get('is_active', True),
            Coupon.deleted_at: None,
        }, synchronize_session=False)
        existente = existentes.populate_existing().first()
        if existente is not None:
            return self._row_to_dict(existente) if restaurados else None

        new_coupon = Coupon(**detalhes)
        db.session.add(new_coupon)
        db.session.flush()
        return self._row_to_dict(new_coupon)

    def get_coupon_by_code(self, code):
        """Procura um cupão ignorando maiúsculas/minúsculas e espaços à volta."""
        normalizado = normalize_coupon_code(code)
        if not normalizado:
            return None
        coupon = Coupon.query.filter(
            func.upper(Coupon.code) == normalizado, Coupon.deleted_at.is_(None)
        ).first()
        return self._row_to_dict(coupon) if coupon else None

    def get_coupon_by_id(self, coupon_id, incluir_apagados=False):
        consulta = Coupon.query.filter(Coupon.owner_id.is_(None), Coupon.id == coupon_id)
        if not incluir_apagados:
            consulta = consulta.filter(Coupon.deleted_at.is_(None))
        return self._row_to_dict(consulta.first())

    def get_all_coupons(self, apagados=False):
        estado = Coupon.deleted_at.is_not(None) if apagados else Coupon.deleted_at.is_(None)
        coupons = (Coupon.query.filter(estado, Coupon.owner_id.is_(None))
                   .order_by(Coupon.created_at.desc()).all())
        return [self._row_to_dict(c) for c in coupons]

    @db_transaction
    def delete_coupon(self, coupon_id):
        """Marca um cupão como apagado, sem apagar quem o usou.

        🛡️ O DELETE de antes arrastava consigo, por `cascade='all,
        delete-orphan'`, todas as linhas de `coupon_usages` — ou seja, o
        registo de QUEM já tinha usado aquele cupão. E é esse registo que
        impede a mesma pessoa de o usar outra vez. Apagar um cupão para o
        recriar a seguir (que é o que se faz para lhe corrigir o valor) dava a
        toda a gente um segundo desconto.
        """
        coupon = Coupon.query.filter(
            Coupon.owner_id.is_(None), Coupon.id == coupon_id, Coupon.deleted_at.is_(None)
        ).first()
        if coupon:
            coupon.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
            # Um cupão apagado também não pode continuar a ser aceite: a
            # procura por código ignora os apagados, mas desativá-lo torna a
            # intenção explícita para quem olhe direto para a tabela.
            coupon.is_active = False
            return True
        return False

    @db_transaction
    def edit_coupon(self, coupon_id, code, changes):
        return Coupon.query.filter(
            Coupon.owner_id.is_(None), Coupon.id == coupon_id, Coupon.deleted_at.is_(None),
            func.upper(Coupon.code) == normalize_coupon_code(code)
        ).update(changes, synchronize_session=False) == 1

    @db_transaction
    def restore_coupon(self, coupon_id):
        # Instalações antigas podem ter variantes do código com outra capitalização.
        from sqlalchemy.orm import aliased
        outro = aliased(Coupon)
        em_uso = db.session.query(outro.id).filter(
            func.upper(outro.code) == func.upper(Coupon.code), outro.deleted_at.is_(None)
        ).correlate(Coupon).exists()
        return Coupon.query.filter(
            Coupon.owner_id.is_(None), Coupon.id == coupon_id, Coupon.deleted_at.is_not(None), ~em_uso
        ).update({Coupon.deleted_at: None, Coupon.is_active: True}, synchronize_session=False) == 1

    @db_transaction
    def purge_coupon(self, coupon_id):
        apagado = Coupon.query.filter(Coupon.owner_id.is_(None), Coupon.id == coupon_id, Coupon.deleted_at.is_not(None))
        codigo = apagado.with_entities(Coupon.code).scalar_subquery()
        # O primeiro UPDATE adquire a escrita no SQLite. A desvinculação e a
        # exclusão só são confirmadas juntas, mesmo quando há uma restauração concorrente.
        CouponUsage.query.filter(
            CouponUsage.coupon_id == coupon_id, codigo.is_not(None)
        ).update({CouponUsage.archived_coupon_code: codigo, CouponUsage.coupon_id: None},
                 synchronize_session=False)
        return apagado.delete(synchronize_session=False) == 1

    @db_transaction
    def toggle_coupon_active(self, coupon_id):
        coupon = Coupon.query.filter(
            Coupon.owner_id.is_(None), Coupon.id == coupon_id, Coupon.deleted_at.is_(None)
        ).first()
        if coupon:
            coupon.is_active = not coupon.is_active
            return self._row_to_dict(coupon)
        return None

    @db_transaction
    def record_coupon_usage(self, code, media_user_id):
        return self._registrar_cupom(code, media_user_id)

    def _cupom_privado(self, code, uid, *, confirmando=False):
        """Reserva/uso atômico. A primeira escrita também serializa o SQLite."""
        codigo = normalize_coupon_code(code)
        privados = Coupon.query.filter(func.upper(Coupon.code) == codigo, Coupon.owner_id.is_not(None))
        if not privados.update({Coupon.use_count: Coupon.use_count}, synchronize_session=False):
            return None
        cupom = privados.populate_existing().one()
        if (cupom.owner_id != normalize_user_id(uid) or cupom.use_count or not cupom.is_active
                or cupom.deleted_at or (not confirmando and cupom.expires_at and cupom.expires_at <= agora_utc())):
            raise ValueError("Cupom indisponível.")
        if not confirmando:
            corte = (datetime.now(timezone.utc) - timedelta(minutes=RESERVED_COUPON_MAX_AGE_MINUTES)).isoformat()
            if PixPayment.query.filter(func.upper(PixPayment.coupon_code) == codigo,
                    PixPayment.deleted_at.is_(None), or_(PixPayment.status == 'PROCESSANDO',
                    (PixPayment.status == 'ATIVA') & or_(PixPayment.operation_id.isnot(None), PixPayment.created_at >= corte))).first():
                raise ValueError("Cupom reservado.")
        return cupom

    def _registrar_cupom(self, code, media_user_id, *, confirmando=False):
        """
        Regista o uso de um cupão. É IDEMPOTENTE: registar duas vezes o mesmo par
        (utilizador, cupão) não faz nada e não levanta erro.

        ⚠️ Isto não é um detalhe: 'coupon_usages' tem uma restrição de unicidade
        em (media_user_id, coupon_id) e este método é chamado ao confirmar um
        pagamento. Uma segunda inserção levantava IntegrityError, que subia até ao
        processamento do pagamento e o marcava como 'FALHOU' — DEPOIS de a
        assinatura já ter sido renovada. O cliente pagava, era renovado, e a
        transação desaparecia do relatório financeiro e do CSV.
        """
        self._cupom_privado(code, media_user_id, confirmando=confirmando)
        normalizado = normalize_coupon_code(code)
        coupon = Coupon.query.filter(
            func.upper(Coupon.code) == normalizado, Coupon.deleted_at.is_(None)
        ).first() if normalizado else None
        if not coupon or not media_user_id:
            logger.warning(f"Tentativa de registar o uso de um cupão inválido ({mask_code(code)}) ou para um utilizador inválido.")
            return False

        if self.has_user_used_coupon(media_user_id, normalizado):
            logger.info(
                f"Uso do cupão '{mask_code(coupon.code)}' pelo utilizador ID {media_user_id} já estava registado. "
                "Nada a fazer (registo idempotente)."
            )
            return False

        coupon.use_count += 1
        new_usage = CouponUsage(media_user_id=media_user_id, coupon_id=coupon.id)
        db.session.add(new_usage)
        logger.info(f"Uso do cupão '{mask_code(coupon.code)}' registado para o utilizador ID {media_user_id}. Contagem: {coupon.use_count}.")
        return True

    def has_user_used_coupon(self, media_user_id, code):
        # 🚀 OTIMIZAÇÃO: Busca apenas o ID para ser instantâneo, em vez de carregar a linha toda
        normalizado = normalize_coupon_code(code)
        if not normalizado:
            return False
        usage_exists = db.session.query(CouponUsage.id).outerjoin(Coupon).filter(
            (func.upper(Coupon.code) == normalizado) |
            (func.upper(CouponUsage.archived_coupon_code) == normalizado),
            CouponUsage.media_user_id == media_user_id
        ).first()
        return usage_exists is not None

    def get_reserved_coupon_uses(self, code,
                                 max_age_minutes=RESERVED_COUPON_MAX_AGE_MINUTES):
        """
        Quantas cobranças ainda por pagar já reservaram este cupão.

        O 'use_count' só sobe quando o pagamento é confirmado. Entre gerar a
        cobrança e pagá-la existe uma janela em que o cupão continua a parecer
        disponível: com um cupão de uso único, dez pessoas geravam dez cobranças e
        pagavam as dez com desconto. Contar aqui as cobranças abertas fecha essa
        janela — o mesmo padrão já usado para o crédito de indicações.

        A janela de idade vale apenas para cobranças antigas sem identificador
        de operação. As demais aguardam confirmação ou baixa do provedor.
        """
        normalizado = normalize_coupon_code(code)
        if not normalizado:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=int(max_age_minutes))).isoformat()
        query = db.session.query(func.count(PixPayment.txid)).filter(
            func.upper(PixPayment.coupon_code) == normalizado,
            PixPayment.status.in_(('ATIVA', 'PROCESSANDO')),
            or_(PixPayment.operation_id.isnot(None), PixPayment.status == 'PROCESSANDO', PixPayment.created_at >= cutoff),
            PixPayment.deleted_at.is_(None),
        )
        return int(query.scalar() or 0)

    def has_user_pending_coupon_charge(self, media_user_id, code,
                                       max_age_minutes=RESERVED_COUPON_MAX_AGE_MINUTES):
        """
        Indica se o utilizador já tem uma cobrança aberta com este cupão.

        Sem esta verificação, a mesma pessoa gerava duas cobranças com o mesmo
        cupão (o 'já usou' só é registado na confirmação) e pagava ambas com
        desconto. O PIX que ela já tem continua válido e pagável — só não pode
        gerar um segundo em paralelo enquanto o primeiro não expira.
        """
        normalizado = normalize_coupon_code(code)
        if not normalizado or not media_user_id:
            return False
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=int(max_age_minutes))).isoformat()
        existe = db.session.query(PixPayment.txid).filter(
            PixPayment.media_user_id == media_user_id,
            func.upper(PixPayment.coupon_code) == normalizado,
            PixPayment.status.in_(('ATIVA', 'PROCESSANDO')),
            or_(PixPayment.operation_id.isnot(None), PixPayment.status == 'PROCESSANDO', PixPayment.created_at >= cutoff),
            PixPayment.deleted_at.is_(None),
        ).first()
        return existe is not None

    # --- MÉTODOS DE GAMIFICAÇÃO ---
    def get_unlocked_achievements(self, media_user_id):
        achievements = UnlockedAchievement.query.filter_by(media_user_id=media_user_id, revoked_at=None).all()
        return {ach.achievement_id for ach in achievements}

    @db_transaction
    def add_unlocked_achievements(self, media_user_id, username, achievements_to_add):
        # Importações antigas não geram eventos de XP nem avisos.
        from sqlalchemy.dialects.sqlite import insert
        rows = [dict(media_user_id=media_user_id, username=username, achievement_id=identifier)
                for identifier in {a['id'] for a in achievements_to_add}]
        if rows:
            db.session.info['achievement_changed'] = True
            db.session.execute(insert(UnlockedAchievement.__table__).on_conflict_do_nothing(
                index_elements=['media_user_id', 'achievement_id', 'scope']), rows)

    # --- MÉTODOS DE NOTIFICAÇÃO ---
    @db_transaction
    def create_notification(self, message, category='info', link=None, media_user_id=None):
        return self._criar_notificacao(message, category, link, media_user_id)

    def _criar_notificacao(self, message, category, link, media_user_id=None):
        notification = Notification(
            message=message, category=category, link=link,
            media_user_id=media_user_id, timestamp=datetime.now(timezone.utc)
        )
        db.session.add(notification)
        db.session.flush() 
        return self._row_to_dict(notification)

    def get_notifications(self, media_user_id=None, limit=10, include_read=False):
        query = Notification.query.filter_by(media_user_id=media_user_id).order_by(Notification.timestamp.desc())
        if not include_read:
            query = query.filter_by(is_read=False)
        notifications = query.limit(limit).all()
        return [self._row_to_dict(n) for n in notifications]

    def get_unread_notification_count(self, media_user_id=None):
        return Notification.query.filter_by(media_user_id=media_user_id, is_read=False).count()

    @db_transaction
    def mark_all_as_read(self, media_user_id=None):
        # 🚀 OTIMIZAÇÃO: synchronize_session=False previne consumo excessivo de RAM
        updated_rows = Notification.query.filter_by(media_user_id=media_user_id, is_read=False).update({'is_read': True}, synchronize_session=False)
        return updated_rows
            
    @db_transaction
    def delete_all_notifications(self, media_user_id=None):
        num_rows_deleted = db.session.query(Notification).filter_by(media_user_id=media_user_id).delete(synchronize_session=False)
        return num_rows_deleted

    @db_transaction
    def update_user_notification_timestamp(self, media_user_id):
        profile = UserProfile.query.get(media_user_id)
        if profile:
            profile.last_notification_sent = datetime.now(timezone.utc).isoformat()
            return True
        return False

    # --- MÉTODOS DE NOTIFICAÇÕES PUSH ---
    # ⚠️ `media_user_id=None` é o ADMINISTRADOR, a mesma convenção das
    # notificações do sino. Não é "toda a gente": para isso há
    # `get_all_push_subscriptions`.

    @db_transaction
    def registar_push_subscription(self, media_user_id, endpoint, p256dh, auth,
                                   device_label=None, *, sync=False, previous_endpoint=None):
        """Renova o aparelho e aposenta o endereço anterior na mesma transação."""
        from hmac import compare_digest
        from .web_push import de_b64url

        media_user_id = normalize_user_id(media_user_id)
        subscricao = PushSubscription.query.filter_by(endpoint=endpoint).first()
        if subscricao is not None and subscricao.media_user_id != media_user_id:
            # A troca explícita de conta no mesmo navegador exige as duas chaves.
            if (sync or not compare_digest(de_b64url(subscricao.auth), de_b64url(auth))
                    or not compare_digest(de_b64url(subscricao.p256dh), de_b64url(p256dh))):
                return None
        if previous_endpoint and previous_endpoint != endpoint:
            anterior = PushSubscription.query.filter_by(endpoint=previous_endpoint).first()
            if anterior is not None:
                if anterior.media_user_id != media_user_id:
                    return None
                if not device_label:
                    device_label = anterior.device_label
                db.session.delete(anterior)

        if subscricao is None:
            subscricao = PushSubscription(endpoint=endpoint)
            db.session.add(subscricao)

        subscricao.media_user_id = media_user_id
        subscricao.p256dh = p256dh
        subscricao.auth = auth
        if device_label:
            subscricao.device_label = device_label
        db.session.flush()
        return self._row_to_dict(subscricao)

    @db_transaction
    def remover_push_subscription(self, endpoint, media_user_id, *, auth=None):
        """Não apaga uma inscrição que já trocou de conta ou foi renovada."""
        query = PushSubscription.query.filter_by(endpoint=endpoint, media_user_id=media_user_id)
        if auth is not None:
            query = query.filter_by(auth=auth)
        apagadas = query.delete(
            synchronize_session=False)
        return apagadas > 0

    def get_push_subscriptions(self, media_user_id=None):
        """Os aparelhos de uma pessoa (ou do administrador, com `None`)."""
        linhas = PushSubscription.query.filter_by(media_user_id=media_user_id).all()
        return [self._row_to_dict(linha) for linha in linhas]

    def get_all_push_subscriptions(self):
        """Todos os aparelhos subscritos, de toda a gente."""
        return [self._row_to_dict(linha) for linha in PushSubscription.query.all()]

    @db_transaction
    def marcar_push_entregue(self, endpoint):
        """Regista que a última entrega a este aparelho foi aceite."""
        return PushSubscription.query.filter_by(endpoint=endpoint).update(
            {'last_success_at': datetime.now(timezone.utc)}, synchronize_session=False)

    # --- MÉTODOS DE AUDITORIA ---
    @db_transaction
    def log_stream_termination(self, media_user_id, username, media_title, platform, reason,
                               timestamp=None):
        """Regista um corte na auditoria.

        `timestamp` existe para os cortes que NÃO foram do painel: os que o
        plugin StreamLimiter deu sozinho são lidos do log do Jellyfin minutos
        depois de acontecerem, e gravá-los com a hora da leitura punha-os todos
        empilhados no mesmo instante, fora de ordem com os restantes.
        """
        log_entry = StreamTerminationLog(
            media_user_id=media_user_id, username=username, media_title=media_title,
            platform=platform, reason=reason,
            timestamp=timestamp or datetime.now(timezone.utc)
        )
        db.session.add(log_entry)
        db.session.flush()  # O evento em tempo real precisa do ID gerado pelo banco.
        return self._row_to_dict(log_entry)

    def get_last_termination_timestamp(self, reason):
        """Quando foi o último corte registado com esta razão (None se nenhum).

        É a marca de água de quem importa cortes de fora: sem ela, cada leitura
        do log do servidor voltava a gravar o que já lá estava.
        """
        # ⚠️ A marca de água conta os cortes APAGADOS também, de propósito: ela
        # não serve para mostrar nada, serve para não voltar a importar o que já
        # foi importado. Ignorar os apagados fazia a importação seguinte reler
        # tudo desde o início e duplicar o que tinha sido escondido.
        ultimo = (StreamTerminationLog.query
                  .filter(StreamTerminationLog.reason == reason)
                  .order_by(StreamTerminationLog.timestamp.desc())
                  .first())
        return ultimo.timestamp if ultimo else None

    def _visible_terminations(self):
        return (StreamTerminationLog.query
                .filter(StreamTerminationLog.deleted_at.is_(None))
                .order_by(StreamTerminationLog.timestamp.desc(), StreamTerminationLog.id.desc()))

    def get_stream_termination_logs(self, limit=20):
        return [self._row_to_dict(log) for log in self._visible_terminations().limit(limit)]

    def termination_page(self, page, size, search='', reason=''):
        query = self._visible_terminations()
        if reason:
            query = query.filter(StreamTerminationLog.reason == reason)
        if search:
            fields = (StreamTerminationLog.username, StreamTerminationLog.media_title,
                      StreamTerminationLog.platform)
            query = query.filter(or_(*(field.icontains(search, autoescape=True) for field in fields)))
        total = query.order_by(None).count()
        pages = max(1, (total + size - 1) // size)
        page = min(page, pages)
        rows = query.offset((page - 1) * size).limit(size)
        return {'logs': [self._row_to_dict(row) for row in rows], 'total': total,
                'pagina': page, 'paginas': pages, 'por_pagina': size}

    @db_transaction
    def delete_stream_termination_log(self, log_id):
        """Tira um corte da Auditoria de Cortes, sem o apagar da base de dados.

        🛡️ A auditoria de cortes é o único registo de que alguém foi
        interrompido, e porquê — e tinha um botão que a apagava para sempre,
        linha a linha ou toda de uma vez. Uma auditoria que se apaga com um
        clique não responde à pergunta para que existe.
        """
        log_entry = StreamTerminationLog.query.filter(
            StreamTerminationLog.id == log_id,
            StreamTerminationLog.deleted_at.is_(None),
        ).first()
        if log_entry:
            log_entry.deleted_at = datetime.now(timezone.utc).replace(tzinfo=None)
            return True
        return False

    @db_transaction
    def clear_all_stream_termination_logs(self):
        """Limpa a Auditoria de Cortes da VISTA. Nada sai da base de dados.

        🛡️ Era um `DELETE` sem cláusula nenhuma: um botão que apagava para
        sempre, de uma vez, todo o registo de quem tinha sido interrompido e
        porquê. Continua a limpar o ecrã — é para isso que serve — mas as
        linhas ficam, marcadas com a data.
        """
        return (db.session.query(StreamTerminationLog)
                .filter(StreamTerminationLog.deleted_at.is_(None))
                .update({'deleted_at': datetime.now(timezone.utc).replace(tzinfo=None)},
                        synchronize_session=False))

    # --- MÉTODOS FINANCEIROS OTIMIZADOS ---
    def get_financial_summary(self, year, month, renewal_days=7):
        local_tz = get_app_timezone()

        # 1. Delimitar o mês consultado no fuso horário do painel.
        first_weekday, last_day = calendar.monthrange(year, month)
        local_start = local_tz.localize(datetime(year, month, 1, 0, 0, 0))
        local_end = local_tz.localize(datetime(year, month, last_day, 23, 59, 59, 999999))

        # Converter para as horas UTC exatas para a consulta na base de dados
        utc_start_str = local_start.astimezone(timezone.utc).isoformat()
        utc_end_str = local_end.astimezone(timezone.utc).isoformat()

        payments_in_month = db.session.query(PixPayment).filter(
            PixPayment.created_at >= utc_start_str,
            PixPayment.created_at <= utc_end_str,
            PixPayment.status == 'CONCLUIDA',
            PixPayment.deleted_at.is_(None),
        ).order_by(PixPayment.created_at.desc()).all()

        total_revenue = 0.0
        sales_count = 0
        daily_revenue_map = defaultdict(float)
        weekly_revenue_map = defaultdict(float)
        recent_transactions = []
        
        for i, payment in enumerate(payments_in_month):
            total_revenue += payment.value
            sales_count += 1
            
            if i < 10:
                recent_transactions.append(self._row_to_dict(payment))
            
            try:
                # 2. Ao ler a data, converte-a de UTC para a hora local do painel
                dt_utc = datetime.fromisoformat(payment.created_at)
                if dt_utc.tzinfo is None:
                    dt_utc = dt_utc.replace(tzinfo=timezone.utc)
                
                dt_local = dt_utc.astimezone(local_tz)
                
                day = dt_local.day
                week_num = (first_weekday + day - 1) // 7 + 1
                
                daily_revenue_map[day] += payment.value
                weekly_revenue_map[week_num] += payment.value
            except (ValueError, TypeError):
                continue
        
        # Semanas de segunda a domingo. Preservar também os intervalos sem pagamentos.
        last_week = (first_weekday + last_day - 1) // 7 + 1
        weekly_revenue_dict = {f"Semana {w}": weekly_revenue_map[w] for w in range(1, last_week + 1)}

        # 3. Otimização de Utilizadores a Expirar
        today_local = datetime.now(local_tz).date()
        
        search_start_str = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        search_end_str = (datetime.now(timezone.utc) + timedelta(days=renewal_days + 2)).isoformat()
        
        expiring_users_query = db.session.query(UserProfile).outerjoin(BlockedUser).filter(
            BlockedUser.media_user_id == None, 
            UserProfile.expiration_date.isnot(None), 
            UserProfile.expiration_date != '',
            UserProfile.expiration_date >= search_start_str, 
            UserProfile.expiration_date <= search_end_str
        ).all()
        
        upcoming_expirations = []
        for p in expiring_users_query:
            try:
                exp_date_utc = datetime.fromisoformat(p.expiration_date)
                if exp_date_utc.tzinfo is None:
                    exp_date_utc = exp_date_utc.replace(tzinfo=timezone.utc)
                
                # Cálculo matemático perfeito (Data Local - Hoje Local = Dias Restantes)
                days_left = (exp_date_utc.astimezone(local_tz).date() - today_local).days
                
                if 0 <= days_left <= renewal_days:
                    days_text = ngettext('%(num)d dia restante', '%(num)d dias restantes', days_left) % {'num': days_left} if days_left > 0 else _("Hoje")
                    
                    upcoming_expirations.append({
                        'username': p.username, 
                        'expiration_date': exp_date_utc.astimezone(local_tz).strftime('%d/%m/%Y'), 
                        'days_left': days_left, 
                        'days_left_text': days_text, 
                        'screen_limit': p.screen_limit
                    })
            except (ValueError, TypeError): continue
        
        # Ordenamos para que os que vencem "Hoje" (0 dias) apareçam sempre no topo da lista
        upcoming_expirations.sort(key=lambda x: x['days_left'])
        
        return {
            "total_revenue": total_revenue, 
            "sales_count": sales_count, 
            "recent_transactions": recent_transactions, 
            "daily_revenue": dict(daily_revenue_map), 
            "weekly_revenue": weekly_revenue_dict, 
            "upcoming_expirations": upcoming_expirations
        }

    def _payments_for_export_query(self, start_date_iso, end_date_iso):
        return PixPayment.query.filter(
            PixPayment.status == 'CONCLUIDA',
            PixPayment.created_at >= start_date_iso,
            PixPayment.created_at <= end_date_iso,
            PixPayment.deleted_at.is_(None),
        ).order_by(PixPayment.created_at.asc())

    def get_payments_for_export(self, start_date_iso, end_date_iso):
        try:
            payments = self._payments_for_export_query(start_date_iso, end_date_iso).all()
            return [self._row_to_dict(p) for p in payments]
        except Exception:
            return []

    def iter_payments_for_export(self, start_date_iso, end_date_iso, batch_size=EXPORT_BATCH_SIZE):
        """
        Igual a 'get_payments_for_export', mas devolve um ITERADOR que só traz da
        base de dados um lote de cada vez.

        A exportação é servida em streaming, mas isso não servia de nada enquanto
        o primeiro passo era carregar o período inteiro para memória: num
        relatório de vários anos, o painel construía a lista toda (e um dicionário
        por transação) antes de enviar um único byte.
        """
        query = self._payments_for_export_query(start_date_iso, end_date_iso)
        for payment in query.yield_per(int(batch_size)):
            yield self._row_to_dict(payment)

    def get_latest_completed_payment(self, media_user_id):
        payment = PixPayment.query.filter_by(
            media_user_id=media_user_id,
            status='CONCLUIDA'
        ).filter(PixPayment.deleted_at.is_(None)).order_by(PixPayment.created_at.desc()).first()
        return self._row_to_dict(payment) if payment else None
        
    # --- MÉTODOS para Perfis de Utilizador ---
    def get_user_profile(self, media_user_id):
        profile = UserProfile.query.get(media_user_id)
        return self._row_to_dict(profile) if profile else None

    def get_user_profile_by_username(self, username):
        profile = UserProfile.query.filter(func.lower(UserProfile.username) == username.lower()).first()
        return self._row_to_dict(profile) if profile else None
    
    def get_user_profile_by_contacto(self, canal, valor):
        """Localiza o utilizador vinculado a um ID de `canal` ('telegram', 'discord').

        🐛 NOTA: os nomes das colunas DIVERGEM entre o convite e o perfil — em
        `user_profiles` são `telegram_user` e `discord_user_id`, em
        `invitations` são `telegram_id` e `discord_id`. Já houve código a ler
        `profile.get("telegram_id")`, que devolve SEMPRE None por essa coluna
        não existir no perfil, e a parecer funcionar por causa de um `or` à
        frente. Quem faz a ponte é o mapa `CONTACTOS`, em
        `media_server/invitations.py`.

        A comparação é feita como texto e sem espaços, porque o ID pode chegar
        como número (de um bot) ou como string (de um formulário).
        """
        # ⚠️ O WhatsApp entrou aqui quando a página de convite passou a pedir
        # o número: o telefone tem de ser tão único como os outros, porque é
        # por ele que o `/pay/<token>` viaja — e esse link funciona para quem o
        # tiver. Duas pessoas no mesmo número é o mesmo problema de sempre,
        # noutro canal.
        colunas = {
            'telegram': UserProfile.telegram_user,
            'discord': UserProfile.discord_user_id,
            'whatsapp': UserProfile.phone_number,
        }
        coluna = colunas.get(canal)
        if coluna is None or valor is None or str(valor).strip() == "":
            return None

        profile = UserProfile.query.filter(
            func.trim(func.cast(coluna, String)) == str(valor).strip()
        ).first()
        return self._row_to_dict(profile) if profile else None

    @db_transaction
    def remover_telegram_bloqueado(self, uid, chat):
        # Uma resposta 403 atrasada não deve apagar o novo destinatário.
        from .telegram_vinculo import revogar
        if chat and UserProfile.query.filter_by(media_user_id=uid, telegram_user=str(chat)).update(
                {'telegram_user': None}):
            revogar(uid)

    def get_user_profile_by_telegram(self, telegram_id):
        """O nome antigo, que continua a ser chamado de vários sítios."""
        return self.get_user_profile_by_contacto('telegram', telegram_id)

    def get_user_profiles_by_username(self, usernames):
        if not usernames: return {}
        try:
            profiles = UserProfile.query.filter(func.lower(UserProfile.username).in_([u.lower() for u in usernames])).all()
            return {p.username: self._row_to_dict(p) for p in profiles}
        except Exception: return {}

    def perfis_para_campanha(self):
        """Projeção em lote sem bibliotecas, preferências, tokens ou dados de XP."""
        p = UserProfile
        consulta = db.session.query(p.media_user_id, p.media_server_type, p.name, p.email,
                                    p.telegram_user, p.discord_user_id, p.phone_number,
                                    p.expiration_date, p.screen_limit,
                                    (p.payment_token.isnot(None) & (func.trim(p.payment_token) != '')).label('tem_link'))
        return (dict(linha._mapping) for linha in consulta.yield_per(400))

    def get_all_user_profiles(self):
        profiles = UserProfile.query.all()
        return [self._row_to_dict(p) for p in profiles]

    def get_user_profile_by_email(self, email):
        """
        Localiza um utilizador pelo email (comparação sem distinção de maiúsculas).
        Usado para ligar notificações vindas do Overseerr ao utilizador do painel.
        """
        if not email:
            return None
        try:
            profile = UserProfile.query.filter(
                func.lower(UserProfile.email) == str(email).strip().lower()
            ).first()
            return self._row_to_dict(profile) if profile else None
        except Exception:
            return None

    def get_user_profile_by_referral_code(self, code):
        """Localiza quem pode indicar pelo código, inclusive para links já emitidos."""
        if not code:
            return None
        try:
            profile = UserProfile.query.filter(
                self._requisitos_para_indicar(),
                func.upper(UserProfile.referral_code) == str(code).strip().upper()
            ).first()
            return self._row_to_dict(profile) if profile else None
        except Exception:
            return None

    @staticmethod
    def _pagamento_confirmado(media_user_id, *, assinatura_paga=False):
        consulta = select(PixPayment.txid).where(
            PixPayment.media_user_id == media_user_id,
            PixPayment.status == 'CONCLUIDA',
            PixPayment.deleted_at.is_(None),
        )
        if assinatura_paga:
            consulta = consulta.where(PixPayment.value > 0, PixPayment.is_proration.is_(False))
        return consulta.exists()

    @classmethod
    def _requisitos_para_indicar(cls):
        # Como em estado_do_teste, um vencimento de assinatura substitui os
        # dados do teste. Só o fim do teste, por si só, não libera o programa.
        fora_de_teste = or_(
            func.coalesce(UserProfile.trial_end_date, '') == '',
            func.coalesce(UserProfile.expiration_date, '') != '',
        )
        return fora_de_teste & cls._pagamento_confirmado(UserProfile.media_user_id, assinatura_paga=True)

    @classmethod
    def _indicador_habilitado(cls, media_user_id):
        return select(UserProfile.media_user_id).where(
            UserProfile.media_user_id == media_user_id, cls._requisitos_para_indicar()
        ).correlate(None).exists()

    def pode_indicar(self, media_user_id):
        return bool(db.session.scalar(select(self._indicador_habilitado(media_user_id))))

    def get_users_referred_by(self, media_user_id):
        campos = db.session.query(
            UserProfile.media_user_id, UserProfile.username, UserProfile.referred_by, UserProfile.referral_rewarded,
            self._pagamento_confirmado(UserProfile.media_user_id, assinatura_paga=True).label('pagou'),
        ).filter(UserProfile.referred_by == media_user_id).order_by(
            UserProfile.username, UserProfile.media_user_id
        )
        return [dict(row._mapping) for row in campos]

    @db_transaction
    def vincular_indicacao(self, indicado, indicador):
        # UNION elimina repetições, inclusive em ciclos de dados antigos.
        perfil = UserProfile.__table__
        cadeia = select(perfil.c.media_user_id, perfil.c.referred_by).where(
            perfil.c.media_user_id == indicador, self._requisitos_para_indicar()
        ).cte('cadeia', recursive=True)
        cadeia = cadeia.union(select(perfil.c.media_user_id, perfil.c.referred_by).join(
            cadeia, perfil.c.media_user_id == cadeia.c.referred_by
        ))
        # A cadeia tem de chegar a uma raiz e não pode passar pelo indicado.
        # A consulta e a atribuição usam a mesma instrução de escrita do SQLite.
        resultado = db.session.execute(perfil.update().where(
            perfil.c.media_user_id == indicado,
            perfil.c.referred_by.is_(None),
            perfil.c.referral_rewarded.is_(False),
            ~self._pagamento_confirmado(indicado),
            ~select(cadeia.c.media_user_id).where(cadeia.c.media_user_id == indicado).exists(),
            select(cadeia.c.media_user_id).where(
                ~select(perfil.c.media_user_id).where(perfil.c.media_user_id == cadeia.c.referred_by)
                .correlate(cadeia).exists()
            ).exists(),
        ).values(referred_by=indicador).returning(perfil.c.media_user_id))
        return resultado.scalar_one_or_none() is not None

    # ------------------------------------------------------------------
    # OPERAÇÕES ATÓMICAS DO PROGRAMA DE INDICAÇÕES
    # ------------------------------------------------------------------
    # Estes métodos escrevem APENAS a coluna em causa, com um UPDATE ... WHERE,
    # em vez de ler o perfil inteiro, alterá-lo em memória e voltar a gravá-lo.
    # Duas razões, ambas com consequências reais:
    #   • dinheiro: o mesmo webhook entregue duas vezes (ou duas cobranças a
    #     serem confirmadas ao mesmo tempo) não pode somar nem abater crédito a
    #     dobrar — o que acontecia com o padrão ler-alterar-gravar;
    #   • gravar o perfil completo a partir de uma leitura antiga sobrepõe
    #     campos que outro fluxo (renovação, sincronização com o Plex) acabou de
    #     mudar entre a leitura e a escrita.

    @db_transaction
    def set_user_referral_code(self, media_user_id, code):
        """
        Atribui um código de indicação, mas só se o utilizador ainda não tiver um.
        Devolve o código que ficou efetivamente em vigor — o novo, ou o que já lá
        estava caso outro pedido em paralelo se tenha antecipado.

        Propaga IntegrityError se o código colidir com o de outro utilizador
        (há um índice único na coluna); quem chama deve gerar outro e tentar de novo.
        """
        uid = media_user_id
        updated = UserProfile.query.filter(
            UserProfile.media_user_id == uid, self._requisitos_para_indicar(),
            (UserProfile.referral_code.is_(None)) | (UserProfile.referral_code == '')
        ).update({UserProfile.referral_code: code}, synchronize_session=False)

        if updated:
            return code

        # Já tinha código (ou o perfil não existe): devolve o que está gravado.
        row = db.session.query(UserProfile.referral_code).filter(
            UserProfile.media_user_id == uid, self._requisitos_para_indicar()
        ).first()
        return row[0] if row else None

    @db_transaction
    def add_referral_credit(self, media_user_id, amount):
        """Soma crédito de indicações ao saldo. Devolve o valor somado."""
        value = round(float(amount or 0), 2)
        if value <= 0:
            return 0.0
        updated = UserProfile.query.filter(
            UserProfile.media_user_id == media_user_id
        ).update(
            {UserProfile.referral_credit: func.coalesce(UserProfile.referral_credit, 0.0) + value},
            synchronize_session=False
        )
        return value if updated else 0.0

    @db_transaction
    def consume_referral_credit(self, media_user_id, amount):
        """
        Abate crédito do saldo e devolve o valor efetivamente consumido. O saldo
        nunca fica negativo: se o pedido exceder o disponível, consome só o resto.
        """
        uid = media_user_id
        wanted = round(max(0.0, float(amount or 0)), 2)
        if wanted <= 0:
            return 0.0

        self._travar_saldo(uid)
        valor = min(wanted, self.get_available_referral_credit(uid))
        saldo = UserProfile.referral_credit
        if valor:
            UserProfile.query.filter_by(media_user_id=uid).update(
                {saldo: func.round(saldo - valor, 2)}, synchronize_session=False)
        return valor

    def _travar_saldo(self, uid):
        # O primeiro UPDATE serializa escritores também no SQLite, onde
        # SELECT FOR UPDATE não oferece exclusão mútua.
        saldo = UserProfile.referral_credit
        UserProfile.query.filter_by(media_user_id=uid).update({saldo: saldo}, synchronize_session=False)

    def _validar_reserva(self, uid, valor, txid):
        valor = float(valor or 0)
        if not math.isfinite(valor) or valor < 0 or valor != round(valor, 2):
            raise ValueError("Crédito inválido.")
        reservado = self._consulta_credito_reservado(uid, exclude_txid=txid).scalar_subquery()
        saldo = UserProfile.referral_credit
        if not UserProfile.query.filter(
                UserProfile.media_user_id == uid, func.round(saldo - reservado, 2) >= valor
        ).update({saldo: saldo}, synchronize_session=False):
            raise ValueError("Saldo insuficiente para reservar crédito.")
        return valor

    def _consulta_credito_reservado(self, media_user_id, exclude_txid=None,
                                   max_age_hours=RESERVED_CREDIT_MAX_AGE_HOURS):
        corte = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
        consulta = select(func.coalesce(func.sum(PixPayment.referral_credit_used), 0.0)).where(
            PixPayment.media_user_id == media_user_id,
            PixPayment.status.in_(('ATIVA', 'PROCESSANDO')),
            PixPayment.referral_credit_used > 0,
            PixPayment.txid.not_in(select(Task.payload).where(
                Task.name == 'pix_sem_saldo', Task.payload.isnot(None))),
            or_(PixPayment.operation_id.isnot(None), PixPayment.status == 'PROCESSANDO', PixPayment.created_at >= corte),
            PixPayment.deleted_at.is_(None),
        )
        if exclude_txid:
            consulta = consulta.where(PixPayment.txid != exclude_txid)
        return consulta

    def get_reserved_referral_credit(self, media_user_id, exclude_txid=None,
                                     max_age_hours=RESERVED_CREDIT_MAX_AGE_HOURS):
        consulta = self._consulta_credito_reservado(media_user_id, exclude_txid, max_age_hours)
        return round(db.session.scalar(consulta), 2)

    def get_available_referral_credit(self, media_user_id):
        # Saldo e reservas precisam refletir o mesmo instante se um webhook
        # estiver confirmando outra cobrança durante a cotação.
        reservado = self._consulta_credito_reservado(media_user_id).scalar_subquery()
        disponivel = select(UserProfile.referral_credit - reservado).where(UserProfile.media_user_id == media_user_id)
        return max(0.0, round(db.session.scalar(disponivel) or 0.0, 2))

    @db_transaction
    def entregar_recompensa(self, indicado, indicador, limite, *, credito=None, calcular_vencimento=None):
        """Confirma os dois pagamentos, o teto e a entrega em uma única transação."""
        candidatos = UserProfile.query.filter(
            UserProfile.media_user_id == indicado,
            UserProfile.media_user_id != indicador,
            UserProfile.referred_by == indicador,
            UserProfile.referral_rewarded.is_(False),
            self._pagamento_confirmado(indicado, assinatura_paga=True),
            self._indicador_habilitado(indicador),
        )
        if limite:
            total = select(func.count()).select_from(UserProfile).where(
                UserProfile.referred_by == indicador, UserProfile.referral_rewarded.is_(True)
            ).scalar_subquery()
            candidatos = candidatos.filter(total < limite)

        if not candidatos.update({UserProfile.referral_rewarded: True}, synchronize_session=False):
            return None

        # O UPDATE acima já adquiriu a trava de escrita do SQLite. Leia o saldo
        # ou vencimento atual dentro da mesma transação, inclusive entre workers.
        perfil = UserProfile.query.populate_existing().filter_by(media_user_id=indicador).one()
        if calcular_vencimento is None:
            perfil.referral_credit = round(perfil.referral_credit + credito, 2)
            return {}

        vencimento = calcular_vencimento(perfil.expiration_date)
        anterior = {campo: getattr(perfil, campo) for campo in (
            'trial_job_id', 'trial_end_date', 'expiration_job_id', 'username'
        )}
        if (perfil.expiration_job_id or '').startswith('xp_end_'):
            from .xp.store import subscription_change
            subscription_change(db.session, perfil, {"expiration_date": vencimento.isoformat()}, source='referral')
        perfil.expiration_date = vencimento.isoformat()
        perfil.trial_end_date = perfil.trial_job_id = None
        return {**anterior, 'expiration_date': perfil.expiration_date}

    @db_transaction
    def registrar_tarefa_de_vencimento(self, media_user_id, vencimento, job_id):
        return UserProfile.query.filter_by(
            media_user_id=media_user_id, expiration_date=vencimento
        ).update({UserProfile.expiration_job_id: job_id}, synchronize_session=False)

    def count_rewarded_referrals(self, media_user_id):
        """Quantas indicações deste utilizador já foram efetivamente recompensadas."""
        try:
            return UserProfile.query.filter(
                UserProfile.referred_by == media_user_id,
                UserProfile.referral_rewarded.is_(True)
            ).count()
        except Exception:
            return 0

    def user_has_completed_payment(self, media_user_id, *, assinatura_paga=False):
        consulta = self._pagamento_confirmado(media_user_id, assinatura_paga=assinatura_paga)
        return bool(db.session.scalar(select(consulta)))

    def reset_all_users_xp(self):
        """Compatibilidade com chamadas antigas, inclusive frações e histórico."""
        from ..config import load_or_create_config
        from .xp.seasons import reset
        affected = UserProfile.query.count()
        reset(load_or_create_config(), force=True)
        return affected

    def _perfis_do_boletim(self, servidor, *, config=None, agora=None, privado=False):
        """Perfis ativos com acesso vigente, mesmo se a tarefa de bloqueio ainda não rodou."""
        from ..config import load_or_create_config
        from .media_server.jellyfin.identity import chave_de

        if config is None:
            config = load_or_create_config()
        normalizar = chave_de if servidor == 'jellyfin' else normalize_user_id
        admin = normalizar(config.get('ADMIN_USER_ID'))
        nome_admin = (config.get('ADMIN_USER') or '').strip().casefold()
        fuso = get_app_timezone()
        agora = (agora or datetime.now(fuso)).astimezone(fuso)
        bloqueados = {normalizar(uid) for uid, in db.session.query(BlockedUser.media_user_id)}
        campos = [UserProfile.media_user_id, UserProfile.username, UserProfile.email,
                  UserProfile.expiration_date, UserProfile.trial_end_date, UserProfile.hide_from_leaderboard]
        if privado:
            campos.append(UserProfile.phone_number)
        perfis = db.session.query(*campos).filter(
            UserProfile.status == 'active',
            or_(UserProfile.media_server_type.is_(None), UserProfile.media_server_type == servidor),
        )
        for perfil in perfis:
            uid = normalizar(perfil.media_user_id)
            if not uid or uid == admin or uid in bloqueados:
                continue
            if nome_admin and nome_admin in {perfil.username.strip().casefold(), (perfil.email or '').strip().casefold()}:
                continue
            if perfil.expiration_date:
                try:
                    fim = datetime.fromisoformat(perfil.expiration_date)
                    # O banco antigo guarda instantes UTC sem sufixo.
                    if fim.tzinfo is None:
                        fim = fim.replace(tzinfo=timezone.utc)
                    if fim.astimezone(fuso) <= agora:
                        continue
                except (ValueError, TypeError, OverflowError):
                    continue
            elif perfil.trial_end_date:
                # Sem vencimento e sem teste é vitalício. A assinatura paga substitui o teste.
                continue
            yield perfil

    def assinantes_do_boletim(self, servidor, *, config=None, agora=None):
        perfis = self._perfis_do_boletim(servidor, config=config, agora=agora)
        return {p.media_user_id for p in perfis if p.hide_from_leaderboard is False}

    def telefones_do_boletim(self, config):
        from .boletim_whatsapp import telefone
        perfis = self._perfis_do_boletim(config.get('MEDIA_SERVER_TYPE', 'plex'), config=config, privado=True)
        return sorted({numero for p in perfis if (numero := telefone(p.phone_number, config))})

    def get_private_user_ids(self):
        """Lê só os IDs privados. Uma falha de consulta não equivale a uma lista vazia."""
        privados = db.session.query(UserProfile.media_user_id).filter(UserProfile.hide_from_leaderboard.is_(True))
        return {uid for (uid,) in privados}

    def get_user_profiles_by_id(self, media_user_ids):
        if not media_user_ids: return {}
        try:
            profiles = UserProfile.query.filter(UserProfile.media_user_id.in_(media_user_ids)).all()
            return {p.media_user_id: self._row_to_dict(p) for p in profiles}
        except Exception: return {}

    def titulares_do_whatsapp(self, numero, config):
        from .notifier_manager import NotifierManager

        contatos = db.session.query(UserProfile.media_user_id, UserProfile.phone_number)
        for uid, telefone in contatos.filter(UserProfile.phone_number.isnot(None)).yield_per(256):
            if telefone == numero or NotifierManager.normalize_phone(telefone, config) == numero:
                yield uid

    def _contato_do_convite_whatsapp(self, media_user_id, numero, dados):
        from ..config import load_or_create_config
        from .notifier_manager import NotifierManager

        # A verificação e a criação do perfil usam a mesma transação de escrita
        # no SQLite, inclusive quando a conta ainda não tem uma linha.
        perfil = UserProfile.query.filter_by(media_user_id=media_user_id)
        perfil.update({UserProfile.phone_number: UserProfile.phone_number}, synchronize_session=False)
        atual = perfil.with_entities(UserProfile.phone_number).scalar()
        config = load_or_create_config()
        dados = dados.copy()
        dados.pop('phone_number', None)
        if atual and atual != numero and NotifierManager.normalize_phone(atual, config) != numero:
            return dados
        if not any(uid != normalize_user_id(media_user_id) for uid in self.titulares_do_whatsapp(numero, config)):
            dados['phone_number'] = numero
        return dados

    @db_transaction
    def set_user_profile(self, media_user_id, profile_data, *, whatsapp_do_convite=None, reimportar=False):
        if whatsapp_do_convite:
            profile_data = self._contato_do_convite_whatsapp(media_user_id, whatsapp_do_convite, profile_data)
        if profile_data.get('overseerr_access') is False and not {'media_user_id', 'payment_token'} <= profile_data.keys():
            # A revogação local cancela uma importação mesmo com a API fora do ar.
            if pendencias.concluir('seerr', media_user_id):
                pendencias.registrar('seerr_remover', media_user_id)
            pendencias.concluir('seerr_suspenso', media_user_id)
        perfil = self._salvar_perfil(media_user_id, profile_data)
        if reimportar:
            self._agendar_seerr(perfil)
        return perfil

    @db_transaction
    def definir_permissao_seerr(self, uid, acesso):
        # Só uma decisão explícita pode substituir uma revogação pendente.
        pendencias.concluir('seerr', uid)
        pendencias.concluir('seerr_suspenso', uid)
        if acesso and self.get_blocked_user(uid):
            # O bloqueio pode ter sido gravado durante a chamada HTTP.
            acesso = False
        if acesso:
            pendencias.concluir('seerr_remover', uid)
        else:
            pendencias.registrar('seerr_remover', uid)
        return self._salvar_perfil(uid, {'overseerr_access': acesso})

    def _suspender_importacao(self, uid):
        if pendencias.concluir('seerr', uid):
            pendencias.registrar('seerr_suspenso', uid)
            pendencias.registrar('seerr_remover', uid)

    def _agendar_seerr(self, perfil):
        if perfil.get('overseerr_access') and not perfil.get('pending_invite_link'):
            uid = perfil['media_user_id']
            if self.get_blocked_user(uid):
                pendencias.registrar('seerr_suspenso', uid)
            else:
                pendencias.registrar('seerr', uid)

    @db_transaction
    def salvar_renovacao_com_credito(self, media_user_id, profile_data, *, txid, credito, coupon_code, reimportar=False,
                                     xp_basis=None, request_key=None, original_cents=None):
        """O débito, o vencimento e o recibo da renovação gratuita têm o mesmo commit."""
        if not math.isfinite(credito) or credito < 0 or credito != round(credito, 2):
            raise ValueError("Crédito inválido.")
        reservado = self._consulta_credito_reservado(media_user_id).scalar_subquery()
        saldo = UserProfile.referral_credit
        if not UserProfile.query.filter(
            UserProfile.media_user_id == media_user_id, func.round(saldo - reservado, 2) >= credito
        ).update({UserProfile.referral_credit: func.round(saldo - credito, 2)}, synchronize_session=False):
            raise ValueError("Saldo de indicação insuficiente para renovar.")
        perfil = self._salvar_perfil(media_user_id, profile_data,
            xp_change={'source': 'credit', 'payment': txid, 'basis': xp_basis})
        if reimportar:
            self._agendar_seerr(perfil)
        pendencias.registrar('pix_indicacoes', txid)
        if request_key:
            token = pendencias.registrar('pix_token', txid)
            token.result = self._resumo_do_token(perfil.get('payment_token'))
        if coupon_code:
            self._validar_vaga_cupom(coupon_code, media_user_id)
            if not self._registrar_cupom(coupon_code, media_user_id):
                raise ValueError("Cupom indisponível.")
        db.session.add(PixPayment(
            txid=txid, media_user_id=media_user_id, username=perfil['username'],
            value=0.0, provider='Manual', status='CONCLUIDA', screens=profile_data.get('screen_limit'),
            created_at=datetime.now(timezone.utc).isoformat(), coupon_code=coupon_code,
            description="Renovação com crédito de indicação" if credito else "Renovação Cupom 100%",
            referral_credit_used=credito, request_key=request_key, original_cents=original_cents,
        ))

    def _salvar_perfil(self, media_user_id, profile_data, *, xp_change=None):
        """Cria ou atualiza o perfil local de um utilizador.

        ⚠️ **Criar exige um `username`** — a coluna é NOT NULL. Quem chama isto
        com um dicionário PARCIAL (só o XP, só o estado) está a contar que o
        perfil já exista; quando não existia, o que aparecia no log era um
        `IntegrityError` sobre um INSERT de trinta colunas, que não diz a
        ninguém o que faltava. Diz-se aqui.
        """
        from .telegram_vinculo import bloquear, sincronizar_edicao
        profile_data = dict(profile_data or {})
        # Uma tarefa com uma cópia antiga nunca é uma edição de contato.
        if {'media_user_id', 'payment_token'} <= profile_data.keys():
            profile_data.pop('telegram_user', None)
        if 'telegram_user' in profile_data or profile_data.get('status') == 'inactive':
            profile, _ = bloquear(media_user_id)
        else:
            profile = UserProfile.query.get(media_user_id)
        novo = profile is None
        if novo:
            if not (profile_data or {}).get('username'):
                raise ValueError(
                    f"Não se cria um perfil sem 'username' (media_user_id={media_user_id})."
                )
            profile = UserProfile(media_user_id=media_user_id)
            # Que servidor de média criou este perfil. Sem isto, todos os
            # perfis criados pelo painel ficavam com a coluna a NULL — e a
            # coluna existe precisamente para não confundir um ID do Plex com
            # um GUID do Jellyfin que por acaso coincida. Quem passa o valor
            # explicitamente (o registo de contas do Jellyfin) manda.
            profile.media_server_type = (
                (profile_data or {}).get('media_server_type') or tipo_de_servidor_configurado()
            )
        if not profile.payment_token:
            profile.payment_token = secrets.token_urlsafe(32)
            profile.payment_token_expires_at = _validade_do_payment_token()
        
        if not novo and 'expiration_date' in profile_data and (profile.expiration_job_id or '').startswith('xp_end_'):
            from .xp.store import subscription_change
            subscription_change(db.session, profile, profile_data, **(xp_change or {}))
        sincronizar_edicao(profile, profile_data)
        for key, value in profile_data.items():
            # Uma cópia antiga do perfil não pode desfazer uma sincronização.
            if not novo and key in ('xp', 'lifetime_xp', 'xp_last_sync_at', 'achievement_preferences') and 'media_user_id' in profile_data:
                continue
            if not novo and key == 'overseerr_access' and {'media_user_id', 'payment_token'} <= profile_data.keys():
                # Uma cópia completa pode preceder a última decisão de acesso.
                continue
            # Depois da criação, estes campos pertencem às operações de indicação.
            if not novo and key in ('referred_by', 'referral_code', 'referral_rewarded', 'referral_credit'):
                continue
            if hasattr(profile, key):
                setattr(profile, key, value)
        
        db.session.add(profile)
        return self._row_to_dict(profile)
    
    # As tabelas que guardam a identidade de um utilizador, e a coluna onde a
    # guardam. Uma coluna nova que cite `user_profiles.media_user_id` tem de
    # entrar aqui, ou uma migração de identidade deixa-a a apontar para um
    # perfil que já não existe.
    _TABELAS_COM_IDENTIDADE = (
        ('telegram_vinculos', 'media_user_id'),
        ('xp_closing_sync', 'media_user_id'),
        ('xp_results', 'media_user_id'),
        ('xp_accounts', 'media_user_id'),
        ('xp_sync_status', 'media_user_id'),
        ('xp_deliveries', 'media_user_id'),
        ('xp_events', 'media_user_id'),
        ('coupon_usages', 'media_user_id'),
        ('coupons', 'owner_id'),
        ('xp_store_entries', 'user_id'),
        ('reward_redemptions', 'user_id'),
        ('blocked_users', 'media_user_id'),
        ('pix_payments', 'media_user_id'),
        ('notifications', 'media_user_id'),
        ('achievement_blocks', 'media_user_id'),
        ('achievement_states', 'media_user_id'),
        ('achievement_plays', 'media_user_id'),
        ('unlocked_achievements', 'media_user_id'),
        ('stream_termination_logs', 'media_user_id'),
        # Um pedido de reposição em curso quando a conta é recriada: sem isto
        # ficava a apontar para um perfil que já não existe, e o link que a
        # pessoa tinha acabado de receber deixava de funcionar sem explicação.
        ('password_resets', 'media_user_id'),
        # Quem indicou quem: aponta para um perfil sem ser chave estrangeira.
        ('user_profiles', 'referred_by'),
    )

    @db_transaction
    def migrar_identidade(self, antigo, novo):
        """Muda o `media_user_id` de um perfil e de tudo o que lhe aponta.

        ⚠️ **Isto existe por uma razão só**: num servidor de contas locais, uma
        conta apagada e recriada volta com um identificador NOVO — o Jellyfin
        atribui um GUID ao criar e não aceita que se lhe imponha um. Sem migrar,
        a pessoa reaparecia como um estranho: sem pagamentos, sem XP, sem
        conquistas e sem a data de vencimento que acabou de pagar.

        Não é uma fusão de perfis: se já existir um perfil com o identificador
        novo, recusa-se. Juntar dois históricos é uma decisão de quem administra,
        não de uma rotina automática.

        ⚠️ **As chaves estrangeiras são agora IMPOSTAS** (`e1c7a4f92db6` ligou o
        `PRAGMA foreign_keys`), e isso muda o que este método pode fazer. Mudar
        a chave primária do perfil com filhas a apontar-lhe é, para o SQLite,
        uma violação — a não ser que a chave diga `ON UPDATE CASCADE`, que é o
        que as tabelas de ESTADO dizem. Elas seguem sozinhas; o ciclo abaixo
        passa por lá e não encontra nada para mudar, o que está certo.

        Quem PRECISA mesmo do ciclo são as tabelas de HISTÓRICO — os pagamentos
        e a auditoria de cortes — que não têm chave estrangeira de propósito
        (têm de sobreviver ao perfil) e por isso ninguém as arrasta.

        Tudo corre na MESMA transação: ou muda tudo, ou não muda nada. Metade
        migrada seria pior do que não migrar.
        """
        from sqlalchemy import text

        antigo = normalize_user_id(antigo)
        novo = normalize_user_id(novo)

        if not antigo or not novo:
            raise ValueError("Migrar identidade exige os dois identificadores.")
        if antigo == novo:
            return False

        if not UserProfile.query.get(antigo):
            raise ValueError(f"Não há perfil com o identificador '{antigo}'.")
        if UserProfile.query.get(novo):
            raise ValueError(
                f"Já existe um perfil com o identificador '{novo}': migrar juntaria "
                "dois históricos numa só pessoa."
            )

        # Uma solicitação anterior à recriação não autoriza o novo identificador.
        from ..models import TelegramVinculo
        TelegramVinculo.query.filter_by(media_user_id=antigo, chat_id=None).delete()
        # O perfil primeiro: as outras tabelas citam-no.
        db.session.execute(
            text('UPDATE user_profiles SET media_user_id = :novo WHERE media_user_id = :antigo'),
            {'novo': novo, 'antigo': antigo},
        )

        for tabela, coluna in self._TABELAS_COM_IDENTIDADE:
            db.session.execute(
                text(f'UPDATE "{tabela}" SET "{coluna}" = :novo WHERE "{coluna}" = :antigo'),
                {'novo': novo, 'antigo': antigo},
            )

        db.session.info['achievement_changed'] = True
        self._migrar_identidade_nos_convites(antigo, novo)

        logger.info(f"Identidade migrada: '{antigo}' passa a ser '{novo}'.")
        return True

    def _migrar_identidade_nos_convites(self, antigo, novo):
        """`invitations.claimed_by_ids` é uma lista JSON, não uma coluna de ID.

        É por ela que se sabe quem já resgatou um convite — deixá-la para trás
        deixava a porta aberta a resgatar de novo um convite já usado.
        """
        for convite in Invitation.query.all():
            try:
                ids = json.loads(convite.claimed_by_ids or '[]')
            except (json.JSONDecodeError, TypeError):
                continue

            if not isinstance(ids, list) or not any(normalize_user_id(i) == antigo for i in ids):
                continue

            convite.claimed_by_ids = json.dumps(
                [novo if normalize_user_id(i) == antigo else i for i in ids]
            )
            db.session.add(convite)

    # =========================================================================
    # REPOSIÇÃO DE PALAVRA-PASSE
    # =========================================================================

    # Meia hora: tempo de sobra para ler uma notificação e escrever uma
    # palavra-passe nova, e curto o suficiente para um link esquecido num
    # histórico de Telegram deixar de servir.
    VALIDADE_DA_REPOSICAO_MINUTOS = 30

    @staticmethod
    def _resumo_do_token(token):
        return hashlib.sha256(str(token or '').encode('utf-8')).hexdigest()

    @db_transaction
    def criar_pedido_de_reposicao(self, media_user_id):
        """Cria um pedido e devolve o token EM CLARO, uma única vez.

        🛡️ O que fica guardado é o resumo: a partir daqui, só quem recebeu a
        notificação tem o token. Nem o administrador o consegue ler na base de
        dados — o que é o objetivo.

        Pedir de novo invalida o pedido anterior: dois links válidos ao mesmo
        tempo é uma porta a mais aberta, e quem pediu outra vez está a usar o
        último que recebeu.
        """
        media_user_id = normalize_user_id(media_user_id)
        if not media_user_id:
            raise ValueError("Um pedido de redefinição precisa de um usuário.")

        PasswordReset.query.filter_by(media_user_id=media_user_id, used_at=None).delete()

        token = secrets.token_urlsafe(32)
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add(PasswordReset(
            token_hash=self._resumo_do_token(token),
            media_user_id=media_user_id,
            created_at=agora,
            expires_at=agora + timedelta(minutes=self.VALIDADE_DA_REPOSICAO_MINUTOS),
        ))
        return token

    def ler_pedido_de_reposicao(self, token):
        """O pedido correspondente a este token, sem o consumir.

        Serve a página do formulário, que precisa de saber se vale a pena
        mostrá-lo. Devolve `(media_user_id, motivo)`: o motivo diz `'expirado'`,
        `'usado'` ou `'invalido'` — são três coisas diferentes para quem está do
        outro lado, e um "link inválido" para todas seria mentira em duas delas.
        """
        if not token:
            return None, 'invalido'

        pedido = PasswordReset.query.get(self._resumo_do_token(token))
        if not pedido:
            return None, 'invalido'
        if pedido.used_at is not None:
            return None, 'usado'
        if pedido.expires_at < datetime.now(timezone.utc).replace(tzinfo=None):
            return None, 'expirado'
        return pedido.media_user_id, ''

    @db_transaction
    def consumir_pedido_de_reposicao(self, token):
        """Marca o pedido como usado e devolve `(media_user_id, motivo)`.

        ⚠️ Marcar ANTES de mudar a palavra-passe seria perder o pedido se o
        servidor de média recusasse; marcar DEPOIS deixava a janela para dois
        pedidos em paralelo usarem o mesmo token. Quem chama marca aqui e, se o
        servidor recusar, diz à pessoa que peça outro — é o lado seguro do erro.
        """
        media_user_id, motivo = self.ler_pedido_de_reposicao(token)
        if not media_user_id:
            return None, motivo

        pedido = PasswordReset.query.get(self._resumo_do_token(token))
        pedido.used_at = datetime.now(timezone.utc).replace(tzinfo=None)
        db.session.add(pedido)
        return media_user_id, ''

    @db_transaction
    def limpar_pedidos_de_reposicao_antigos(self, dias=7):
        """Os pedidos usados e os expirados não têm de ficar para sempre."""
        limite = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=dias)
        apagados = PasswordReset.query.filter(PasswordReset.created_at < limite).delete()
        if apagados:
            logger.info(f"Limpeza: {apagados} pedido(s) de reposição de palavra-passe antigos removidos.")
        return apagados

    @db_transaction
    def delete_user_profile(self, media_user_id):
        profile = UserProfile.query.get(media_user_id)
        if profile:
            db.session.merge(ExclusaoDePerfil(media_user_id=profile.media_user_id,
                                              username=profile.username, excluido_em=agora_utc()))
            from .telegram_vinculo import revogar
            revogar(media_user_id)
            Coupon.query.filter_by(owner_id=profile.media_user_id).update({Coupon.is_active: False})
            db.session.delete(profile)
            return True
        return False

    # --- MÉTODOS do token de pagamento ---
    #
    # 🛡️ O `payment_token` é uma credencial PORTADORA: quem tiver o link
    # `/pay/<token>` vê o nome e o vencimento de quem lá está, e pode gerar uma
    # cobrança. Ele viaja por Telegram, Discord e WhatsApp — canais que a pessoa
    # pode reencaminhar sem pensar, e que ficam no histórico do telemóvel para
    # sempre.
    #
    # Até aqui esse token **nunca expirava e nunca mudava**: o primeiro link
    # enviado a alguém continuava a funcionar anos depois, e um dump da base de
    # dados entregava o de toda a gente, em texto puro e prontos a usar. Agora
    # tem validade, é renovado quando se manda um link novo, e é trocado depois
    # de um pagamento ser confirmado.

    def perfil_por_payment_token(self, token):
        """O perfil dono deste token, ou None se ele não existir ou ter expirado.

        ⚠️ **Todas as rotas públicas de pagamento passam por aqui.** Enquanto
        cada uma fazia o seu `filter_by(payment_token=...)`, acrescentar a
        verificação de validade obrigava a lembrar-se dela em cinco sítios — e
        o sítio esquecido não dava erro, dava um token eterno.
        """
        return self.validar_payment_token(token)[0]

    def validar_payment_token(self, token):
        if not isinstance(token, str) or not token:
            return None, 'invalid_token'
        perfil = UserProfile.query.filter_by(payment_token=token).first()
        if not perfil:
            return None, 'invalid_token'
        validade = perfil.payment_token_expires_at
        # Sem validade gravada é um perfil anterior a esta mudança: vale, e é
        # renovado no próximo link que lhe for enviado. Invalidar de repente os
        # links que já estão no telemóvel de toda a gente seria uma migração a
        # cortar o acesso a quem quer pagar.
        if validade and validade <= datetime.now(timezone.utc).replace(tzinfo=None):
            return None, 'expired_token'
        return perfil, None

    @db_transaction
    def tokens_para_campanha(self, ids, config):
        """Renova a validade somente para quem receberá um link, em lotes."""
        tokens = {}
        agora = agora_utc()
        validade = _validade_do_payment_token(config)
        for inicio in range(0, len(ids), 300):
            consulta = UserProfile.query.filter(UserProfile.media_user_id.in_(ids[inicio:inicio + 300]),
                                                UserProfile.payment_token.isnot(None),
                                                UserProfile.payment_token != '')
            vencido = UserProfile.payment_token_expires_at < agora
            # Até 300 IDs + 2 parâmetros por ramo, abaixo do limite de 999
            # do SQLite antigo. Revalidar a data na própria escrita preserva um
            # token renovado em paralelo entre a leitura e o UPDATE.
            trocar = {uid: secrets.token_urlsafe(32) for uid, in
                      consulta.filter(vencido).with_entities(UserProfile.media_user_id)}
            alteracoes = {UserProfile.payment_token_expires_at: validade}
            if trocar:
                novo = case(trocar, value=UserProfile.media_user_id, else_=UserProfile.payment_token)
                alteracoes[UserProfile.payment_token] = case((vencido, novo), else_=UserProfile.payment_token)
            consulta.update(alteracoes, synchronize_session=False)
            tokens.update(consulta.with_entities(UserProfile.media_user_id, UserProfile.payment_token).all())
        return tokens

    @db_transaction
    def garantir_payment_token(self, media_user_id):
        """Um token VÁLIDO para este perfil, renovando-o se for preciso.

        É por aqui que passa quem vai ENVIAR um link. Renovar no envio (e não
        num relógio qualquer) é o que faz a validade ser útil sem ser um
        incómodo: o link que a pessoa acabou de receber está sempre bom, e o que
        ela recebeu há três meses já não.
        """
        agora = datetime.now(timezone.utc).replace(tzinfo=None)
        perfil = UserProfile.query.filter_by(media_user_id=media_user_id)
        precisa_de_token = or_(UserProfile.payment_token.is_(None), UserProfile.payment_token == '',
                               UserProfile.payment_token_expires_at < agora)
        # Decidir na própria escrita evita que duas solicitações simultâneas
        # emitam links diferentes e invalidem o primeiro antes da entrega.
        perfil.update({
            UserProfile.payment_token: case((precisa_de_token, secrets.token_urlsafe(32)), else_=UserProfile.payment_token),
            UserProfile.payment_token_expires_at: _validade_do_payment_token(),
        }, synchronize_session=False)
        return perfil.with_entities(UserProfile.payment_token).scalar()

    @db_transaction
    def rodar_payment_token(self, media_user_id, *, txid=None):
        """Troca o token depois de um pagamento confirmado.

        🛡️ O link já cumpriu o que tinha a fazer. Deixá-lo a funcionar era
        manter viva, indefinidamente, uma credencial que passou por três
        aplicações de mensagens — e que qualquer pessoa com acesso ao telemóvel
        ou ao histórico da conversa podia voltar a abrir.

        Quem recarregar a página de pagamento a seguir vê a mensagem de link
        inválido, que já diz o que fazer ("solicite um novo link").
        """
        perfil = db.session.get(UserProfile, media_user_id, populate_existing=True)
        if not perfil:
            return None
        if txid is not None:
            tarefa = db.session.get(Task, pendencias.chave('pix_token', txid))
            if not tarefa or perfil.pending_invite_link:
                return None
            esperado = tarefa.result
            if not pendencias.concluir('pix_token', txid):
                return None
            if self._resumo_do_token(perfil.payment_token) != esperado:
                # Outra renovação já invalidou o link usado neste pagamento.
                return None

        perfil.payment_token = secrets.token_urlsafe(32)
        perfil.payment_token_expires_at = _validade_do_payment_token()
        return perfil.payment_token

    def get_all_user_expirations(self):
        profiles = UserProfile.query.filter(UserProfile.expiration_date.isnot(None), UserProfile.expiration_date != '').all()
        return {p.media_user_id: self._row_to_dict(p) for p in profiles}

    def get_all_trial_users(self):
        profiles = UserProfile.query.filter(UserProfile.trial_end_date.isnot(None), UserProfile.trial_end_date != '').all()
        return {p.media_user_id: self._row_to_dict(p) for p in profiles}

    # --- MÉTODOS de Pagamento PIX ---
    def get_and_lock_pix_payment(self, txid):
        try:
            return self._row_to_dict(db.session.query(PixPayment).filter_by(txid=txid).with_for_update().first())
        except Exception: 
            db.session.rollback()
            raise

    def _validar_vaga_cupom(self, codigo, uid):
        # Serializa a última vaga entre contas diferentes, inclusive no SQLite.
        consulta = Coupon.query.filter(func.upper(Coupon.code) == normalize_coupon_code(codigo),
                                       Coupon.deleted_at.is_(None), Coupon.is_active.is_(True))
        if not consulta.update({Coupon.use_count: Coupon.use_count}, synchronize_session=False):
            raise ValueError("Cupom indisponível.")
        cupom = consulta.populate_existing().one()
        if cupom.expires_at and cupom.expires_at <= agora_utc():
            raise ValueError("Cupom expirado.")
        if (self.has_user_used_coupon(uid, codigo) or self.has_user_pending_coupon_charge(uid, codigo)
                or (cupom.max_uses and cupom.use_count + self.get_reserved_coupon_uses(codigo) >= cupom.max_uses)):
            raise ValueError("Cupom indisponível.")

    @db_transaction
    def create_pix_payment(self, txid, media_user_id, username, value, provider, screens, external_reference, coupon_code=None,
                           *, referral_credit_used=0.0, is_proration=False, operation_id=None,
                           request_key=None, original_cents=None):
        if operation_id or referral_credit_used:
            self._travar_saldo(media_user_id)
        payment = db.session.get(PixPayment, txid, populate_existing=True)
        if payment is not None:
            # Um retorno repetido do provedor não reabre uma cobrança confirmada.
            if (payment.media_user_id != normalize_user_id(media_user_id)
                    or payment.value != value or payment.provider != provider
                    or payment.screens != screens or payment.coupon_code != coupon_code
                    or payment.is_proration != is_proration or payment.referral_credit_used != referral_credit_used):
                raise ValueError("Os dados da cobrança diferem do registro existente.")
            return self._row_to_dict(payment)
        if operation_id:
            from .pix import pendente
            if pendente(media_user_id):
                raise ValueError("Cobrança em andamento.")
            if coupon_code:
                self._validar_vaga_cupom(coupon_code, media_user_id)
        if referral_credit_used:
            referral_credit_used = self._validar_reserva(media_user_id, referral_credit_used, txid)
        if coupon_code:
            self._cupom_privado(coupon_code, media_user_id)
        payment = PixPayment(txid=txid, referral_credit_used=referral_credit_used, is_proration=is_proration,
                             operation_id=operation_id, request_key=request_key, original_cents=original_cents)
        payment.media_user_id = media_user_id
        payment.username = username
        payment.value = value
        payment.provider = provider
        payment.created_at = datetime.now(timezone.utc).isoformat()
        payment.status = 'ATIVA'
        payment.screens = screens
        payment.external_reference = external_reference
        payment.coupon_code = coupon_code
        db.session.add(payment)
        return self._row_to_dict(payment)

    @db_transaction
    def set_payment_referral_credit(self, txid, amount):
        """
        Regista quanto crédito de indicações esta cobrança pretende consumir.
        É apenas uma RESERVA — o débito no saldo do utilizador só ocorre quando o
        pagamento for confirmado.
        """
        payment = PixPayment.query.get(txid)
        if not payment:
            return False
        self._travar_saldo(payment.media_user_id)
        db.session.refresh(payment)
        if payment.status != 'ATIVA' or payment.deleted_at:
            return False
        payment.referral_credit_used = self._validar_reserva(payment.media_user_id, amount, txid)
        return True

    @db_transaction
    def mark_payment_as_proration(self, txid):
        """Marca uma cobrança como upgrade pro-rata (não estende o vencimento)."""
        payment = PixPayment.query.get(txid)
        if not payment or payment.status != 'ATIVA' or payment.deleted_at:
            return False
        payment.is_proration = True
        return True

    def get_pix_payment(self, txid, incluir_apagados=False):
        """A cobrança com este txid, ou None.

        `incluir_apagados` existe para quem precisa mesmo de lá chegar — a
        auditoria, uma reposição — e não para as consultas normais. Sem ele, um
        pagamento apagado por engano continuava a aparecer em todo o lado.
        """
        consulta = PixPayment.query.filter(PixPayment.txid == txid)
        if not incluir_apagados:
            consulta = consulta.filter(PixPayment.deleted_at.is_(None))
        return self._row_to_dict(consulta.first())

    @db_transaction
    def registrar_divergencia_pix(self, txid):
        # Uma confirmação com valor diferente não autoriza o benefício nem outro PIX.
        if PixPayment.query.filter(PixPayment.txid == txid, PixPayment.operation_id.isnot(None),
                PixPayment.status.in_(('ATIVA', 'CANCELADA', 'EXPIRADA', 'FALHOU')),
                PixPayment.deleted_at.is_(None)).update({PixPayment.status: PixPayment.status},
                                                      synchronize_session=False):
            if not pendencias.existe('pix_divergencia', txid):
                pendencias.registrar('pix_divergencia', txid)
                self._criar_notificacao(
                    _("O banco informou um PIX com valor ou moeda divergente. Confira a transação antes de liberar o acesso."),
                    'warning', '/financial')

    @db_transaction
    def registrar_revisao_pix(self, txid, estado):
        """Guarda uma confirmação legada sem conceder acesso uma segunda vez."""
        if estado not in ('FALHOU', 'PROCESSANDO', 'EXPIRADA', 'CANCELADA'):
            return False
        if not PixPayment.query.filter_by(txid=txid, status=estado, deleted_at=None).update(
                {PixPayment.status: PixPayment.status}, synchronize_session=False):
            return False
        if pendencias.existe('pix', txid) or pendencias.existe('pix_revisao', txid):
            return False
        pendencias.registrar('pix_revisao', txid)
        return True

    @db_transaction
    def confirmar_recebimento_pix(self, txid):
        """Uma única confirmação financeira, recuperável mesmo se o worker cair."""
        mudou = PixPayment.query.filter_by(txid=txid, status='ATIVA', deleted_at=None).update(
            {PixPayment.status: 'PROCESSANDO', PixPayment.pix_code: None}, synchronize_session=False)
        if not mudou:
            return False
        pendencias.concluir('pix_divergencia', txid)
        pagamento = db.session.get(PixPayment, txid, populate_existing=True)
        if pagamento.coupon_code:
            try:
                privado = self._cupom_privado(pagamento.coupon_code, pagamento.media_user_id, confirmando=True)
                if privado and PixPayment.query.filter(
                        PixPayment.status == 'PROCESSANDO', PixPayment.txid != txid,
                        PixPayment.deleted_at.is_(None), func.upper(PixPayment.coupon_code) == privado.code,
                        PixPayment.media_user_id == privado.owner_id).first():
                    raise ValueError("Cupom em processamento.")
            except ValueError:
                # O recebimento é real. Preserve-o para revisão sem conceder acesso.
                pendencias.registrar('pix_revisao', txid)
                logger.warning("Pix com cupom privado indisponível encaminhado para revisão.")
                return False
        pendencias.registrar('pix', txid)
        if pagamento.referral_credit_used:
            # Um retorno tardio não pode tomar o saldo reservado por outro PIX.
            try:
                self._validar_reserva(pagamento.media_user_id, pagamento.referral_credit_used, txid)
            except ValueError:
                pendencias.registrar('pix_sem_saldo', txid)
                logger.warning("Crédito indisponível em confirmação tardia de PIX.")
        return True

    @db_transaction
    def concluir_pagamento_pix(self, txid):
        """Confirma a cobrança e debita o crédito reservado exatamente uma vez."""
        return self._concluir_pix(txid)

    @db_transaction
    def salvar_renovacao_pix(self, txid, uid, alteracoes, reimportar=False, xp_basis=None):
        if not self._concluir_pix(txid, uid):
            raise ValueError("Pagamento já aplicado ou indisponível.")
        perfil = self._salvar_perfil(uid, alteracoes,
            xp_change={'source': 'pix', 'payment': txid, 'basis': xp_basis})
        pendencias.registrar('pix_indicacoes', txid)
        token = pendencias.registrar('pix_token', txid)
        token.result = self._resumo_do_token(perfil.get('payment_token'))
        if alteracoes.get('screen_limit') is not None:
            pendencias.registrar('telas', uid)
        if reimportar:
            self._agendar_seerr(perfil)

    @db_transaction
    def garantir_reserva_pix(self, txid, uid, valor):
        self._validar_reserva(uid, valor, txid)
        pendencias.concluir('pix_sem_saldo', txid)

    @db_transaction
    def aplicar_upgrade_gratuito(self, uid, limite, codigo):
        if codigo:
            self._validar_vaga_cupom(codigo, uid)
        if codigo and not self._registrar_cupom(codigo, uid):
            raise ValueError("Cupom indisponível.")
        self._salvar_perfil(uid, {'screen_limit': limite})
        pendencias.registrar('telas', uid)

    @db_transaction
    def concluir_upgrade_pix(self, txid, uid, limite):
        if not self._concluir_pix(txid, uid):
            return False
        self._salvar_perfil(uid, {'screen_limit': limite})
        pendencias.registrar('telas', uid)
        pendencias.registrar('pix_indicacoes', txid)
        return True

    def _concluir_pix(self, txid, uid=None):
        processando = PixPayment.query.filter_by(txid=txid, status='PROCESSANDO', deleted_at=None)
        if uid is not None:
            processando = processando.filter_by(media_user_id=uid)
        if not processando.update({PixPayment.status: 'CONCLUIDA'}, synchronize_session=False):
            return False
        pagamento = db.session.get(PixPayment, txid, populate_existing=True)
        uid = pagamento.media_user_id
        if pagamento.referral_credit_used:
            valor = self._validar_reserva(uid, pagamento.referral_credit_used, txid)
            saldo = UserProfile.referral_credit
            UserProfile.query.filter_by(media_user_id=uid).update(
                {saldo: func.round(saldo - valor, 2)}, synchronize_session=False)
        if pagamento.coupon_code:
            self._registrar_cupom(pagamento.coupon_code, uid, confirmando=True)
        pendencias.concluir('pix', txid)
        pendencias.concluir('pix_sem_saldo', txid)
        return True

    @db_transaction
    def update_pix_payment_status(self, txid, status):
        # Nunca reabrir uma confirmação, mesmo sob uma atualização concorrente.
        if status == 'REVERTIDO':
            mudou = PixPayment.query.filter(
                PixPayment.txid == txid, PixPayment.status != 'REVERTIDO'
            ).update({PixPayment.status: status, PixPayment.pix_code: None}, synchronize_session=False)
            if mudou:
                pendencias.concluir('pix', txid)
                pendencias.concluir('pix_sem_saldo', txid)
                pendencias.concluir('pix_revisao', txid)
                pendencias.concluir('pix_divergencia', txid)
                pendencias.concluir('pix_indicacoes', txid)
                pendencias.concluir('pix_token', txid)
            return bool(mudou)
        if status == 'PROCESSANDO':
            return self.confirmar_recebimento_pix(txid)
        if status not in ('CONCLUIDA', 'FALHOU', 'EXPIRADA', 'CANCELADA'):
            return False
        novo = 'PROCESSANDO' if status == 'CONCLUIDA' else status
        mudou = PixPayment.query.filter_by(txid=txid, status='ATIVA', deleted_at=None).filter(
            ~db.session.query(Task.id).filter_by(name='pix_divergencia', payload=txid).exists()
        ).update({PixPayment.status: novo, PixPayment.pix_code: None}, synchronize_session=False)
        if mudou and status == 'CONCLUIDA':
            return self._concluir_pix(txid)
        return bool(mudou)

    @db_transaction
    def salvar_renovacao_manual(self, uid, campos, *, txid, nome, valor, descricao, mensagem, link, xp_basis=None):
        # As operações internas apenas adicionam dados à sessão. O decorador
        # confirma perfil, recibo e sino juntos, inclusive em caso de reenvio.
        perfil = self._salvar_perfil(uid, campos,
            xp_change={'source': 'manual', 'payment': txid, 'basis': xp_basis})
        self.add_manual_payment(uid, nome, valor, descricao, datetime.now(timezone.utc).isoformat(), txid=txid)
        self._criar_notificacao(mensagem, 'success', link)
        return perfil

    def add_manual_payment(self, media_user_id, username, value, description, payment_date_str, *, txid=None):
        txid = txid or f"manual_{secrets.token_hex(12)}"
        payment = PixPayment(txid=txid, media_user_id=media_user_id, username=username, value=float(value), status='CONCLUIDA', provider='Manual', description=description, created_at=payment_date_str, screens=0, external_reference=None)
        db.session.add(payment)
        return self._row_to_dict(payment)

    def get_payments_by_user(self, media_user_id, *, offset=0, limit=None):
        query = (PixPayment.query.filter_by(media_user_id=media_user_id, status='CONCLUIDA', deleted_at=None)
                 .order_by(PixPayment.created_at.desc(), PixPayment.txid.desc()))
        if limit is not None:
            query = query.offset(offset).limit(limit)
        return [self._row_to_dict(p) for p in query.all()]

    @db_transaction
    def delete_pix_payment(self, txid):
        """Marca uma cobrança como apagada, sem a apagar.

        🛡️ **Era um DELETE sem volta, sobre a tabela onde estão os pagamentos
        recebidos.** Um clique enganado na página financeira e a transação
        desaparecia do relatório, do CSV e do histórico da pessoa — sem
        recuperação nenhuma tirando o backup da noite anterior, que traz de
        volta tudo o resto junto.

        Agora fica: sai de todas as leituras (que filtram `deleted_at IS NULL`)
        e continua na base de dados, com a data em que saiu. A auditoria guarda
        quem a mandou apagar.
        """
        return bool(PixPayment.query.filter(
            PixPayment.txid == txid, PixPayment.deleted_at.is_(None),
            PixPayment.status != 'PROCESSANDO',
        ).update({PixPayment.deleted_at: datetime.now(timezone.utc).replace(tzinfo=None)},
                 synchronize_session=False))

    @db_transaction
    def restaurar_pix_payment(self, txid):
        """Devolve às contas uma cobrança apagada por engano.

        É a outra metade da remoção suave: sem uma forma de voltar atrás, a
        coluna `deleted_at` era só um DELETE mais lento.
        """
        payment = PixPayment.query.get(txid)
        if not payment or payment.deleted_at is None:
            return False
        if payment.status == 'ATIVA' and payment.referral_credit_used:
            self._validar_reserva(payment.media_user_id, payment.referral_credit_used, txid)
        payment.deleted_at = None
        return True

    # --- MÉTODOS de Limpeza de Dados ---
    @db_transaction
    def delete_old_pending_payments(self, days_old):
        if not isinstance(days_old, int) or days_old <= 0: return 0
        cutoff_date_str = (datetime.now(timezone.utc) - timedelta(days=days_old)).isoformat()
        # Cobranças de gateways são necessárias para conciliar retornos tardios.
        num_deleted = PixPayment.query.filter(
            PixPayment.status == 'ATIVA', PixPayment.created_at < cutoff_date_str,
            or_(PixPayment.provider.is_(None), PixPayment.provider == 'Manual'),
        ).delete(synchronize_session=False)
        if num_deleted > 0: 
            logger.info(f"{num_deleted} cobranças PIX pendentes com mais de {days_old} dias foram apagadas.")
        return num_deleted

    @db_transaction
    def delete_old_short_links(self, days_old):
        if not isinstance(days_old, int) or days_old <= 0: return 0
        cutoff_date_utc = datetime.now(timezone.utc) - timedelta(days=days_old)
        num_deleted = ShortLink.query.filter(ShortLink.created_at < cutoff_date_utc).delete(synchronize_session=False)
        if num_deleted > 0:
            logger.info(f"{num_deleted} links curtos com mais de {days_old} dias foram apagados.")
        return num_deleted

    # --- MÉTODOS de Convites ---
    @db_transaction
    def add_invitation(self, code, details):
        invitation = Invitation(
            code=code, 
            libraries=json.dumps(details.get('libraries', [])), 
            screen_limit=details.get('screen_limit', 0), 
            allow_downloads=details.get('allow_downloads', False), 
            created_at=details.get('created_at'), 
            expires_at=details.get('expires_at'), 
            trial_duration_minutes=details.get('trial_duration_minutes', 0), 
            overseerr_access=details.get('overseerr_access', False), 
            max_uses=details.get('max_uses', 1), 
            use_count=details.get('use_count', 0), 
            claimed_by_users=json.dumps(details.get('claimed_by_users', [])),
            telegram_id=details.get('telegram_id'),
            origem_convite=details.get("origem_convite"),
            origem_autoatendimento=details.get('origem_autoatendimento'),
            whatsapp_numero=details.get('whatsapp_numero'),
            whatsapp_sessao_gowa=details.get('whatsapp_sessao_gowa'),
            discord_id=details.get('discord_id'),
            note=details.get('note'),
        )
        db.session.add(invitation)
        return self._row_to_dict(invitation)

    def get_invitation(self, code, incluir_apagados=False):
        """O convite, ou None.

        `incluir_apagados` existe para UM caso: decidir se um código
        personalizado pode voltar a ser usado. Um convite removido continua na
        tabela (é ele que guarda o "membro desde" de quem entrou por ele) e o
        `code` é a chave primária — sem olhar para as linhas apagadas, criar
        outro convite com o mesmo código passava na validação e rebentava com
        um IntegrityError.
        """
        invitation = Invitation.query.get(code)
        if not invitation:
            return None
        if invitation.deleted_at is not None and not incluir_apagados:
            return None
        return self._row_to_dict(invitation, process_json=True)

    def get_all_pending_invitations(self):
        invitations = Invitation.query.filter(
            Invitation.use_count < Invitation.max_uses,
            Invitation.deleted_at.is_(None),
        ).all()
        return [self._row_to_dict(invite, process_json=True) for invite in invitations]

    def get_all_invitations(self):
        invitations = (Invitation.query
                       .filter(Invitation.deleted_at.is_(None))
                       .order_by(Invitation.created_at.desc()).all())
        return [self._row_to_dict(invite, process_json=True) for invite in invitations]

    # ⚠️ **As datas dos convites são comparadas como TEXTO.** `created_at` e
    # `expires_at` são colunas de texto, e tudo o que o painel lá escreve vem de
    # `datetime.now(timezone.utc).isoformat()` — sempre UTC, sempre com o mesmo
    # `+00:00` no fim. Duas datas nesse formato ordenam-se lexicograficamente na
    # mesma ordem em que ordenam no tempo, e é por isso que isto funciona (é a
    # mesma comparação que `check_telegram_id_exists_in_invites` já fazia).
    #
    # O que pode escapar ao formato é uma data escrita à mão na base de dados ou
    # vinda de uma importação antiga. O pior que acontece é a linha cair na aba
    # errada: quem decide mesmo se um convite vale é `convite_expirado`, em
    # Python, que trata uma data ilegível como expirada.
    def _convite_esta_ativo(self):
        """A condição SQL de "ainda dá para usar"."""
        agora = datetime.now(timezone.utc).isoformat()
        return db.and_(
            Invitation.use_count < Invitation.max_uses,
            db.or_(Invitation.expires_at.is_(None), Invitation.expires_at > agora),
        )

    def contar_convites(self):
        """(ativos, total) — o que o polling do painel precisa de saber.

        ⚡ A página perguntava isto trazendo a TABELA INTEIRA de dez em dez
        segundos, com o histórico de resgates de cada convite, só para contar
        quantos ainda estavam abertos e avisar quando um tinha sido usado. Dois
        `COUNT(*)` respondem à mesma pergunta.
        """
        vivos = Invitation.query.filter(Invitation.deleted_at.is_(None))
        return (vivos.filter(self._convite_esta_ativo()).count(), vivos.count())

    # ⚠️ Pedir 100000 por página era pedir a tabela inteira por outro caminho —
    # exatamente o que a paginação existe para impedir.
    POR_PAGINA_MAXIMO = 100
    POR_PAGINA_PADRAO = 20

    @classmethod
    def normalizar_paginacao(cls, pagina, por_pagina):
        """(pagina, por_pagina) dentro do que é servido.

        Fica aqui, e não na rota, porque a resposta tem de ECOAR os valores
        efetivos: devolver os pedidos fazia a interface calcular o número de
        páginas sobre um tamanho que não foi o usado, e o botão "seguinte"
        levava a uma página vazia.
        """
        try:
            pagina = int(pagina) if pagina not in (None, '') else 1
            por_pagina = int(por_pagina) if por_pagina not in (None, '') else cls.POR_PAGINA_PADRAO
        except (TypeError, ValueError):
            raise ValueError("paginação inválida")

        # ⚠️ Um valor não positivo é um engano, não um pedido. `por_pagina=0`
        # cair em "uma linha por página" era pior do que voltar ao padrão: quem
        # escreve um zero quer o comportamento normal, não vinte vezes mais
        # pedidos.
        if pagina < 1:
            pagina = 1
        if por_pagina < 1:
            por_pagina = cls.POR_PAGINA_PADRAO

        return pagina, min(por_pagina, cls.POR_PAGINA_MAXIMO)

    def get_invitations_page(self, estado=None, pagina=1, por_pagina=20):
        """Uma página de convites, do mais recente para o mais antigo.

        `estado` é 'ativos', 'historico' ou None (todos). Devolve
        `(linhas, total)`, em que o total é o daquele estado — é o que a
        interface precisa para saber quantas páginas há.
        """
        pagina, por_pagina = self.normalizar_paginacao(pagina, por_pagina)

        consulta = Invitation.query.filter(Invitation.deleted_at.is_(None))
        if estado == 'ativos':
            consulta = consulta.filter(self._convite_esta_ativo())
        elif estado == 'historico':
            consulta = consulta.filter(db.not_(self._convite_esta_ativo()))

        total = consulta.count()
        linhas = (consulta.order_by(Invitation.created_at.desc())
                  .limit(por_pagina).offset((pagina - 1) * por_pagina).all())
        return [self._row_to_dict(l, process_json=True) for l in linhas], total

    def contacto_em_convite_ativo(self, canal, valor):
        """Já existe um convite por usar com este ID de `canal`?

        Um convite gasto ou expirado não bloqueia: ele já não vai vincular
        ninguém, e recusar por causa dele impedia o administrador de gerar um
        convite novo para a mesma pessoa.
        """
        colunas = {
            'telegram': Invitation.telegram_id,
            'discord': Invitation.discord_id,
        }
        coluna = colunas.get(canal)
        if coluna is None or not valor:
            return False

        agora = datetime.now(timezone.utc).isoformat()
        return Invitation.query.filter(
            coluna == str(valor).strip(),
            Invitation.use_count < Invitation.max_uses,
            Invitation.deleted_at.is_(None),
        ).filter(
            (Invitation.expires_at.is_(None)) | (Invitation.expires_at > agora)
        ).first() is not None

    def check_telegram_id_exists_in_invites(self, telegram_id):
        """O nome antigo, mantido para não partir quem o chame."""
        return self.contacto_em_convite_ativo('telegram', telegram_id)

    @db_transaction
    def increment_invitation_use(self, code, username, media_user_id=None):
        """
        Incremento SEM verificação de limite. O resgate usa
        `reserve_invitation_use`, que valida as vagas de forma atómica; este
        método fica para os casos em que o uso já foi decidido noutro sítio.
        """
        invitation = Invitation.query.get(code)
        if invitation:
            invitation.use_count += 1
            invitation.claimed_at = datetime.now(timezone.utc).isoformat()
            claimed_users = json.loads(invitation.claimed_by_users or '[]')
            if username not in claimed_users: 
                claimed_users.append(username)
            invitation.claimed_by_users = json.dumps(claimed_users)

            if media_user_id is not None:
                claimed_ids = json.loads(invitation.claimed_by_ids or '[]')
                if str(media_user_id) not in claimed_ids:
                    claimed_ids.append(str(media_user_id))
                    invitation.claimed_by_ids = json.dumps(claimed_ids)
            return True
        return False
            
    @db_transaction
    def reserve_invitation_use(self, code, username, media_user_id=None):
        """
        Reserva ATOMICAMENTE uma utilização do convite. Devolve False se já não
        houver vagas (ou o convite não existir), sem alterar nada.

        🐛 CORREÇÃO DE CONCORRÊNCIA: o resgate validava o convite com
        `get_invitation_by_code` (leitura) e só contabilizava o uso lá no fim,
        com `increment_invitation_use`. Entre as duas coisas há dezenas de
        chamadas de rede à API do Plex (enviar o convite, aceitá-lo, aplicar
        preferências) e o servidor corre com um worker gevent: cada espera de
        rede é um ponto de troca entre greenlets. Dois resgates simultâneos do
        MESMO código liam ambos `use_count = 0 < max_uses = 1`, ambos passavam
        na validação e ambos recebiam acesso — o `use_count` acabava em 2. Um
        link de uso único partilhado num grupo entrava por duas pessoas.

        A condição `use_count < max_uses` vive agora DENTRO do UPDATE, pelo que
        é a própria base de dados a decidir quem fica com a vaga. Só quem
        receber True prossegue; em caso de falha a seguir, `release_invitation_use`
        devolve a vaga.
        """
        atualizadas = db.session.query(Invitation).filter(
            Invitation.code == code,
            Invitation.use_count < Invitation.max_uses,
            Invitation.deleted_at.is_(None),
            (Invitation.expires_at.is_(None)) | (Invitation.expires_at == '') |
            (func.julianday(Invitation.expires_at) > func.julianday('now')),
        ).update(
            {
                Invitation.use_count: Invitation.use_count + 1,
                Invitation.claimed_at: datetime.now(timezone.utc).isoformat(),
            },
            synchronize_session=False,
        )
        if not atualizadas:
            return False

        # `populate_existing` força a releitura da linha: o UPDATE acima passou
        # ao lado da sessão (synchronize_session=False) e o objeto em cache
        # ainda traria o `use_count` antigo.
        invitation = db.session.query(Invitation).populate_existing().filter(
            Invitation.code == code
        ).first()
        if invitation is not None:
            claimed_users = json.loads(invitation.claimed_by_users or '[]')
            if username and username not in claimed_users:
                claimed_users.append(username)
                invitation.claimed_by_users = json.dumps(claimed_users)

            # O ID é a identidade estável: o username do Plex pode ser mudado
            # pelo próprio utilizador e deixaria de servir para reconhecê-lo.
            if media_user_id is not None:
                claimed_ids = json.loads(invitation.claimed_by_ids or '[]')
                if str(media_user_id) not in claimed_ids:
                    claimed_ids.append(str(media_user_id))
                    invitation.claimed_by_ids = json.dumps(claimed_ids)
        return True

    @db_transaction
    def registar_identidade_no_convite(self, code, username, media_user_id):
        """Acrescenta ao convite o ID de quem o resgatou, SEM mexer nas vagas.

        🐛 Onde as contas são LOCAIS, a vaga tem de ser reservada antes de a
        conta existir — e por isso sem ID. O backend do Jellyfin corrigia isso
        a seguir com um `release` seguido de um `reserve`, o que abre uma
        janela em que a vaga fica LIVRE: com o worker gevent, outro resgate
        podia ficar com ela, e o `reserve` seguinte devolvia False — que ninguém
        verificava. A conta ficava criada e o ID nunca entrava no convite, e sem
        ele nem a verificação de resgate duplicado nem a de abuso de período de
        teste voltavam a reconhecer aquela pessoa.

        Acrescentar o ID não é uma operação sobre vagas: não precisa de as
        libertar para lhes tocar.
        """
        invitation = Invitation.query.get(code)
        if not invitation:
            return False

        if username:
            claimed_users = json.loads(invitation.claimed_by_users or '[]')
            if username not in claimed_users:
                claimed_users.append(username)
                invitation.claimed_by_users = json.dumps(claimed_users)

        if media_user_id is not None:
            claimed_ids = json.loads(invitation.claimed_by_ids or '[]')
            if str(media_user_id) not in claimed_ids:
                claimed_ids.append(str(media_user_id))
                invitation.claimed_by_ids = json.dumps(claimed_ids)
        return True

    @db_transaction
    def release_invitation_use(self, code, username, media_user_id=None):
        """
        Devolve a vaga reservada por `reserve_invitation_use`.

        Chamado quando o resgate falha depois da reserva (o Plex recusa o
        convite, o utilizador já é amigo, o aceite não chega a tempo). Sem isto,
        uma tentativa falhada queimava permanentemente uma utilização do convite.
        """
        invitation = Invitation.query.get(code)
        if not invitation:
            return False

        if invitation.use_count > 0:
            invitation.use_count -= 1

        claimed_users = json.loads(invitation.claimed_by_users or '[]')
        if username in claimed_users:
            claimed_users.remove(username)
            invitation.claimed_by_users = json.dumps(claimed_users)

        if media_user_id is not None:
            claimed_ids = json.loads(invitation.claimed_by_ids or '[]')
            if str(media_user_id) in claimed_ids:
                claimed_ids.remove(str(media_user_id))
                invitation.claimed_by_ids = json.dumps(claimed_ids)
        return True

    # Quando um convite reativado já tinha expirado, ganha outra vez a MESMA
    # janela que teve à partida. Só quando essa janela não é legível (uma data
    # corrompida, um convite importado sem `created_at`) é preciso escolher um
    # número, e uma semana é o menor prazo que serve para o que a reativação é:
    # dar outra oportunidade a um convite concreto, não abrir um permanente.
    JANELA_DE_REATIVACAO_EM_FALTA = timedelta(days=7)

    @db_transaction
    def reset_invitation_usage(self, code):
        """Zera o contador de usos e, se já tiver expirado, dá-lhe validade nova.

        🐛 A validade não era estendida — era APAGADA. `expires_at = None`
        quer dizer "não expira", por isso um convite promocional de 24 horas
        reativado por engano passava a valer para sempre, e a mensagem dizia
        "validade estendida" a quem tinha acabado de remover a validade. Agora
        recebe outra vez a janela que teve à partida, contada de agora.
        """
        invitation = Invitation.query.get(code)
        if not invitation:
            return False

        invitation.use_count = 0

        if invitation.expires_at:
            agora = datetime.now(timezone.utc)
            try:
                expirava_em = datetime.fromisoformat(invitation.expires_at)
                ja_expirou = expirava_em < agora
            except (ValueError, TypeError):
                # A data não é legível: o convite é tratado como expirado, que é
                # o lado seguro do erro (a mesma decisão de `get_invitation_by_code`).
                expirava_em, ja_expirou = None, True

            if ja_expirou:
                invitation.expires_at = (agora + self._janela_original(invitation, expirava_em)).isoformat()

        logger.info(f"Convite '{mask_code(code)}' reativado manualmente (contagem resetada).")
        return True

    def _janela_original(self, invitation, expirava_em):
        """Quanto tempo o convite valeu da primeira vez."""
        if expirava_em is None or not invitation.created_at:
            return self.JANELA_DE_REATIVACAO_EM_FALTA
        try:
            janela = expirava_em - datetime.fromisoformat(invitation.created_at)
        except (ValueError, TypeError):
            return self.JANELA_DE_REATIVACAO_EM_FALTA
        # Uma janela nula ou negativa vem de datas trocadas e não diz nada.
        return janela if janela > timedelta(0) else self.JANELA_DE_REATIVACAO_EM_FALTA
    
    @db_transaction
    def delete_invitation(self, code):
        """Tira o convite da vista. A linha FICA.

        🛡️ Apagá-la de verdade apagava o "membro desde" de toda a gente que
        entrou por este código: `get_user_claim_date` procura o username dentro
        de `claimed_by_users` e não há outra fonte para essa data. O botão que
        existe para arrumar a lista de convites gastos destruía em silêncio o
        histórico de entrada de cada pessoa que os tinha resgatado.

        O link deixa de funcionar na mesma: todas as leituras filtram
        `deleted_at IS NULL`.
        """
        invitation = Invitation.query.get(code)
        if not invitation or invitation.deleted_at is not None:
            return False
        invitation.deleted_at = datetime.now(timezone.utc)
        return True

    @db_transaction
    def libertar_codigo_apagado(self, code):
        """Apaga DE VERDADE um convite removido, para o código poder ser reusado.

        Só se chama quando não há nada a perder — um convite que ninguém chegou
        a resgatar não guarda o "membro desde" de pessoa nenhuma, e a única
        razão para a linha ficar era essa. Quem decide é `create_invitation`.
        """
        invitation = Invitation.query.get(code)
        if not invitation or invitation.deleted_at is None:
            return False
        db.session.delete(invitation)
        return True

    @db_transaction
    def limpar_convites_antigos(self, dias):
        """Apaga os convites gastos ou expirados há mais de `dias` que NINGUÉM resgatou.

        ⚠️ Um convite que foi resgatado nunca é apagado aqui, tenha a idade que
        tiver: é ele que responde ao "membro desde" de quem entrou por ele. O
        que sai são os outros — um código que expirou sem ninguém lhe tocar é
        lixo, como uma cobrança PIX que ninguém pagou, e guardá-lo para sempre
        só fazia a tabela crescer sem que nada a fosse ler.
        """
        if not isinstance(dias, int) or dias <= 0:
            return 0

        limite = (datetime.now(timezone.utc) - timedelta(days=dias)).isoformat()
        agora = datetime.now(timezone.utc).isoformat()

        apagados = Invitation.query.filter(
            Invitation.created_at < limite,
            # A revogação de um teste continua a impedir a reemissão pelo bot.
            (Invitation.origem_autoatendimento.is_(None)) | (Invitation.deleted_at.is_(None)),
            # Ninguém entrou por ele. As duas colunas porque os convites
            # anteriores ao `claimed_by_ids` só têm a primeira preenchida.
            Invitation.use_count == 0,
            (Invitation.claimed_by_users.is_(None)) | (Invitation.claimed_by_users.in_(('', '[]'))),
            # E já não serve para nada: foi removido, ou a validade passou.
            (Invitation.deleted_at.isnot(None)) | (Invitation.expires_at < agora),
        ).delete(synchronize_session=False)

        if apagados:
            logger.info(f"{apagados} convites sem uso e com mais de {dias} dias foram apagados.")
        return apagados

    def get_user_claim_date(self, media_user_id):
        """Desde quando é que esta pessoa está aqui — o "membro desde".

        ⚠️ Esta é a leitura que NÃO filtra `deleted_at`, e é a razão de a
        remoção suave existir nesta tabela. O convite pode ter sido removido há
        muito tempo; a data em que a pessoa entrou por ele não muda por isso.
        """
        profile = UserProfile.query.get(media_user_id)
        if not profile: return None
        invitation = Invitation.query.filter(Invitation.claimed_by_users.contains(profile.username)).order_by(Invitation.claimed_at.desc()).first()
        return invitation.claimed_at if invitation else None

    # --- MÉTODOS de Utilizadores Bloqueados ---
    def get_blocked_user(self, media_user_id):
        return self._row_to_dict(BlockedUser.query.get(media_user_id))

    def get_blocked_users_list(self):
        return [self._row_to_dict(u) for u in BlockedUser.query.all()]

    def count_blocked_users(self):
        """
        Conta os bloqueados sem os materializar.

        O resumo do dashboard só quer o número, mas usava o
        'get_blocked_users_list()' — que carrega cada linha e a converte em
        dicionário — e essa contagem é refeita a cada 5 segundos pela tarefa de
        tempo real, para todos os painéis abertos.
        """
        return db.session.query(BlockedUser).count()

    def get_blocked_users_dict(self):
        return {u.media_user_id: self._row_to_dict(u) for u in BlockedUser.query.all()}

    def add_blocked_user(self, media_user_id, username, reason='manual'):
        """Adiciona ou atualiza um utilizador bloqueado. Protegido contra colisões de threads.

        ⚠️ **O perfil local tem de existir primeiro.** Um bloqueio é ESTADO de
        alguém, e desde que as chaves estrangeiras passaram a ser impostas
        (`e1c7a4f92db6`) não há como gravar um sobre um perfil que não existe.
        Isso acontece de verdade: o administrador pode bloquear, na página de
        utilizadores, alguém que está no servidor de média mas nunca entrou no
        painel — antes disto a conta era suspensa no servidor e o registo do
        bloqueio desaparecia pelo `except IntegrityError` abaixo, devolvendo
        `None` sem uma linha de log. A conta ficava bloqueada e o painel não
        sabia porquê nem desde quando.
        """
        try:
            self._garantir_perfil_para_bloqueio(media_user_id, username)

            user = BlockedUser.query.get(media_user_id)
            if not user:
                user = BlockedUser(media_user_id=media_user_id, username=username)

            user.blocked_at = datetime.now(timezone.utc).isoformat()
            user.block_reason = reason
            db.session.add(user)
            self._suspender_importacao(media_user_id)
            db.session.commit()
            
            logger.info(f"Utilizador '{username}' (ID: {media_user_id}) adicionado/atualizado na lista de bloqueados.")
            return self._row_to_dict(user)
            
        except IntegrityError:
            db.session.rollback()
            user = BlockedUser.query.get(media_user_id)
            if user:
                user.blocked_at = datetime.now(timezone.utc).isoformat()
                user.block_reason = reason
                self._suspender_importacao(media_user_id)
                db.session.commit()
                return self._row_to_dict(user)
                
            return None
            
        except Exception as e:
            db.session.rollback()
            logger.error(f"Erro inesperado em add_blocked_user: {e}", exc_info=True)
            raise

    def _garantir_perfil_para_bloqueio(self, media_user_id, username):
        """Cria o perfil mínimo de quem vai ser bloqueado, se ainda não houver.

        Mínimo é mesmo mínimo: o identificador e o nome. Tudo o resto —
        vencimento, plano, bibliotecas — é escolha de quem administra e não se
        inventa aqui. Um perfil que já exista não é tocado.
        """
        if UserProfile.query.get(media_user_id):
            return

        if not username:
            # Sem nome não há perfil (a coluna é NOT NULL) e o bloqueio local
            # não se consegue gravar. Dizê-lo é melhor do que o IntegrityError.
            raise ValueError(
                f"Não se regista um bloqueio sem nome de utilizador "
                f"(media_user_id={media_user_id})."
            )

        db.session.add(UserProfile(
            media_user_id=media_user_id,
            username=username,
            media_server_type=tipo_de_servidor_configurado(),
        ))
        db.session.flush()
        logger.info(
            f"Perfil local criado para '{username}' (ID: {media_user_id}) por não "
            "existir no momento do bloqueio."
        )

    @db_transaction
    def remove_blocked_user(self, media_user_id):
        user = BlockedUser.query.get(media_user_id)
        if user:
            db.session.delete(user)
            if pendencias.concluir('seerr_suspenso', media_user_id):
                pendencias.concluir('seerr_remover', media_user_id)
                perfil = self.get_user_profile(media_user_id)
                if perfil and perfil.get('status') == 'active':
                    self._agendar_seerr(perfil)
            return True
        return False
            
    def _row_to_dict(self, row, process_json=False):
        """
        Converte uma linha do SQLAlchemy para um dicionário Python nativo.
        Implementa proteção contra erros de tipo de JSON.
        """
        if not row: return None
        # O código pagável e as chaves internas não fazem parte de relatórios nem históricos.
        ocultos = {'pix_code', 'request_key', 'operation_id'} if isinstance(row, PixPayment) else set()
        d = {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in ocultos}
        
        if process_json:
            # 🚀 OTIMIZAÇÃO: Proteção Type-Safe. Previne que json.loads quebre se a DB (ex: Postgres) já devolver um List
            if d.get('libraries') and isinstance(d['libraries'], str): 
                try:
                    d['libraries'] = json.loads(d['libraries'])
                except json.JSONDecodeError:
                    d['libraries'] = []
            elif not d.get('libraries'):
                d['libraries'] = []
                
            if d.get('claimed_by_users') and isinstance(d['claimed_by_users'], str):
                try:
                    d['claimed_by_users'] = json.loads(d['claimed_by_users'])
                except json.JSONDecodeError:
                    d['claimed_by_users'] = []
            elif not d.get('claimed_by_users'):
                d['claimed_by_users'] = []

            if d.get('claimed_by_ids') and isinstance(d['claimed_by_ids'], str):
                try:
                    d['claimed_by_ids'] = json.loads(d['claimed_by_ids'])
                except json.JSONDecodeError:
                    d['claimed_by_ids'] = []
            elif 'claimed_by_ids' in d and not d.get('claimed_by_ids'):
                d['claimed_by_ids'] = []
                
        return d
