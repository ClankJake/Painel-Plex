"""Conferência final persistente. A fila só avança junto com o extrato."""
import logging
from datetime import timedelta, timezone

from sqlalchemy import func, insert, literal, select, update
from sqlalchemy.orm import Session

from ... import extensions
from ...models import XPAccount, XPClosingSync as Pending, XPEvent, XPResult, XPSeason, UserProfile
from . import UNIT, notices, seasons


def begin(s, season, end, c):
    from ..tautulli.stats_handler import normalize_level_table
    from .ledger import account

    if not c.get('XP_STORE_CARRY', True):
        from .ledger import close_store_season
        close_store_season(s, season.id)
    # Protege também saldos importados sem conta após a migração.
    for p in s.scalars(select(UserProfile).outerjoin(XPAccount).where(
            XPAccount.media_user_id.is_(None), (UserProfile.xp > 0) | (UserProfile.lifetime_xp > 0))):
        account(s, p, seasons.agora_utc())

    season.final_sync_at = end + timedelta(hours=c.get('XP_SEASON_CLOSING_GRACE_HOURS', 24))
    season.closing_levels = normalize_level_table(c.get('XP_SEASON_LEVEL_TABLE') or c.get('XP_LEVEL_TABLE'))
    season.participants = s.scalar(select(func.count()).select_from(UserProfile).outerjoin(XPAccount)
                                   .where((UserProfile.xp > 0) | (XPAccount.remainder > 0)))
    season.active, season.status, season.end_date = None, 'closing', end
    # Mesmo um perfil sem saldo pode ter reproduzido algo no último dia.
    s.execute(insert(Pending.__table__).from_select(
        ['season_id', 'media_user_id', 'next_attempt', 'attempts'],
        select(literal(season.id), UserProfile.media_user_id, literal(season.final_sync_at), literal(0))))
    s.execute(update(UserProfile).where(UserProfile.xp != 0).values(xp=0))
    s.execute(update(XPAccount).where(XPAccount.remainder != 0).values(remainder=0))
    s.flush()


def due(s, uid, now):
    return s.execute(select(XPSeason.id, XPSeason.start_date, XPSeason.end_date)
                     .join(Pending).where(Pending.media_user_id == uid, XPSeason.status == 'closing',
                                          XPSeason.final_sync_at <= now)).all()


def confirm(s, uid, checks, active_since, *, unknown_start=False):
    # Só uma leitura iniciada depois da tolerância pode quitar a pendência.
    for sid, _, end in checks:
        row = s.get(Pending, (sid, uid))
        if row is None or s.get(XPSeason, sid).status != 'closing':
            continue
        # A temporada é [início, fim). Mesmo sem identificar a conta, o
        # menor início conhecido delimita quais fechamentos podem ser afetados.
        end_utc = end.replace(tzinfo=timezone.utc).timestamp()
        if unknown_start or (active_since is not None and active_since < end_utc):
            row.failure = 'active'
            row.next_attempt = seasons.agora_utc() + timedelta(minutes=15)
        else:
            s.delete(row)


def finalize(sid, c, *, force=False, expected=None):
    """O lock do banco cobre a verificação, o pódio e a fila de avisos."""
    from ..tautulli.stats_handler import get_level_info
    from .ledger import transaction

    with transaction() as s:
        season = s.get(XPSeason, sid)
        now = seasons.agora_utc()
        if not season or season.status != 'closing':
            return False
        count = s.scalar(select(func.count()).select_from(Pending).where(Pending.season_id == sid))
        if force:
            if expected != count:
                raise ValueError('Pendências alteradas')
            season.forced_pending = count
        elif count or now < season.final_sync_at:
            return False

        totals = select(XPEvent.media_user_id, func.sum(XPEvent.season_units).label('units')).where(
            XPEvent.season_id == sid).group_by(XPEvent.media_user_id).subquery()
        rows = s.execute(select(UserProfile, totals.c.units).join(
            totals, totals.c.media_user_id == UserProfile.media_user_id).where(totals.c.units > 0, seasons.public())
            .order_by(totals.c.units.desc(), UserProfile.media_user_id).execution_options(yield_per=250))
        season.participants = 0
        for rank, (profile, units) in enumerate(rows, 1):
            level = get_level_info(units // UNIT, season.closing_levels)
            s.add(XPResult(season_id=sid, media_user_id=profile.media_user_id, units=units,
                           position=rank, level=level, rewards=[]))
            notices.queue(s, c, profile, 'END', season, final_level=level)
            notices.queue(s, c, profile, 'RANK', season, final_level=level, ranking_position=rank)
            season.participants = rank
            if rank % 250 == 0:
                s.flush()
        season.status, season.closed_at, season.rewards_processed = 'closed', now, True
    extensions.db.session.expire_all()
    return True


def process(c, sync, limit=20):
    """Reserva cada usuário por 15 minutos. Uma falha ou reinício permite nova tentativa."""
    from .ledger import transaction

    if not c.get('XP_ENABLED', True):
        return
    now = seasons.agora_utc()
    with Session(extensions.db.engine) as read:
        ids = read.scalars(select(XPSeason.id).where(XPSeason.status == 'closing',
                                                      XPSeason.final_sync_at <= now)).all()
    if not ids:
        return
    for _ in range(limit):
        with transaction() as s:
            now = seasons.agora_utc()
            row = s.execute(select(Pending, UserProfile.username).join(UserProfile).join(
                XPSeason, Pending.season_id == XPSeason.id).where(
                    Pending.season_id.in_(ids), XPSeason.status == 'closing', Pending.next_attempt <= now)
                .order_by(Pending.next_attempt, Pending.media_user_id).limit(1)).first()
            if not row:
                break
            job, name = row
            uid = job.media_user_id
            # Uma consulta pode cobrir várias viradas perdidas.
            retry = now + timedelta(minutes=15)
            s.execute(update(Pending).where(Pending.season_id.in_(ids), Pending.media_user_id == uid,
                                            Pending.next_attempt <= now).values(
                next_attempt=retry, attempts=Pending.attempts + 1, failure=None))
        # A requisição externa ocorre SEM transação de escrita.
        try:
            sync(uid, name)
        except Exception as exc:
            # Não registrar a URL ou o corpo da resposta da fonte.
            logging.getLogger(__name__).warning('Falha na conferência final de XP (%s).', type(exc).__name__)
        with transaction() as s:
            # Em caso de sucesso o próprio ledger já removeu as linhas.
            s.execute(update(Pending).where(Pending.season_id.in_(ids), Pending.media_user_id == uid,
                                            Pending.next_attempt == retry, Pending.failure.is_(None))
                      .values(failure='sync'))
    for sid in ids:
        finalize(sid, c)
