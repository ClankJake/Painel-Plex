"""Projeção pessoal. O HTTP nunca varre reproduções nem sincroniza provedores."""
import json
from datetime import datetime, timedelta
from math import isfinite
from decimal import Decimal

from flask_babel import format_datetime, format_decimal, gettext as _, ngettext
from sqlalchemy import func, select

from ...extensions import db
from ...models import (AchievementBlock, AchievementState, UnlockedAchievement as Medal, UserProfile,
                       XPEvent, XPSeason, agora_utc, Task)
from ..tautulli.stats_handler import normalize_level_table, get_level_info
from ..xp import UNIT, ledger, seasons
from ..xp.history import digest
from .definitions import definitions, description, number, server_key, tier_name, TIERS, windows
from .progress import snapshot, _scoped, _overlaps
from .notifications import limit_reason
from .rarity import report


def date_text(at):
    return format_datetime(seasons.local(at), 'short', rebase=False) if at else '—'


def xp_text(units):
    return format_decimal(Decimal(units or 0)/UNIT, format='#,##0.##########')


def safe(value):
    return max(0, value) if type(value) in (int, float) and isfinite(value) else 0


def quantity(key, value):
    n = int(value)
    return {
        'movie_marathon': ngettext('%(n)d filme', '%(n)d filmes', n, n=n),
        'series_binger': ngettext('%(n)d episódio', '%(n)d episódios', n, n=n),
        'night_owl': ngettext('%(n)d sessão', '%(n)d sessões', n, n=n),
        'director_fan': ngettext('%(n)d filme', '%(n)d filmes', n, n=n),
        'time_traveler': ngettext('%(n)d década', '%(n)d décadas', n, n=n),
        'permanent': ngettext('%(n)d nível', '%(n)d níveis', n, n=n),
        'pioneer': ngettext('%(n)d conteúdo', '%(n)d conteúdos', n, n=n),
    }[key]


def goal_text(key, target, hours):
    if key == 'weekend_warrior':
        return f'{round(target*100)}% · {hours} h'
    return quantity(key, target)


def progress_text(key, value, goal, hours, seconds):
    if key == 'weekend_warrior':
        current = format_decimal(value*100, format='0.##')
        left = max(0, hours*3600-seconds)
        gap = format_decimal(max(0, goal-value)*100, format='0.##')
        remaining = _('%(gap)s p.p. e %(minutes)d min restantes', gap=gap, minutes=(left+59)//60)
        return (f'{current}% / {round(goal*100)}% · {seconds//3600} h {seconds//60%60:02d} min / {hours} h',
                min(value/goal, seconds/(hours*3600)), remaining)
    return (_('%(current)d de %(target)s', current=value, target=quantity(key, goal)), value/goal,
            _('Restante · %(value)s', value=quantity(key, max(0, goal-value))))


def details(medal, event, catalog):
    """Projeta uma ocorrência sem recomputar a meta ou o prêmio de outra época."""
    key, separator, tier = medal.achievement_id.rpartition('_')
    d = catalog.get(key)
    if not d or tier not in TIERS:
        return []
    lines = []
    rule = medal.criteria or {}
    if rule.get('goal') is not None:
        lines.append(_('Meta na época') + ' · ' + goal_text(key, rule['goal'], rule.get('minimum_hours')))
        if rule.get('value') is not None:
            value = rule['value']
            result = (format_decimal(value*100, format='0.##')+'% · '+str(rule.get('weekend_seconds', 0)//60)+' min'
                      if key == 'weekend_warrior' else quantity(key, value))
            lines.append(_('Resultado alcançado') + ' · ' + result)
        if rule.get('start'):
            start, end = (date_text(datetime.fromisoformat(rule[k].removesuffix('Z'))) if rule.get(k) else '…'
                          for k in ('start','end'))
            lines.append(_('Período') + ' · ' + start + ' – ' + end)
    else:
        lines.append(_('Critérios originais indisponíveis.'))
    lines.append(_('Meta atual')+' · '+goal_text(key, d['levels'][tier], d.get('hours', {}).get(tier)))
    if event is not None:
        paid = event.total_units
        extra = event.details or {}
        limited = extra.get('limited_units')
        if limited is not None:
            lines.append(_('Prêmio previsto') + ' · ' + xp_text(paid+limited)+' XP')
        lines.append(_('XP recebido') + ' · ' + xp_text(paid)+' XP')
        if limited:
            lines.append(_('XP limitado') + ' · ' + xp_text(limited)+' XP')
            lines.append(limit_reason(extra.get('limits')))
        elif limited == 0 and not paid:
            lines.append(_('Prêmio configurado em zero.'))
    elif medal.origin == 'manual':
        lines.append(_('Concessão manual sem recompensa.'))
    elif key == 'permanent':
        lines.append(_('Medalha de nível sem recompensa.'))
    elif rule.get('reward_state') == 'disabled':
        lines.append(_('Recompensa desativada no desbloqueio.'))
    elif rule.get('reward_state') == 'unpaid':
        lines.append(_('Recálculo sem crédito de XP.'))
    else:
        lines.append(_('Sem registro de recompensa.'))
    return lines


def event_join():
    return ((XPEvent.media_user_id == Medal.media_user_id) & (XPEvent.event_id == Medal.xp_event_id)
            & (XPEvent.event_type == 'achievement'))


def summary(uid, config):
    catalog = definitions(config)
    owner = db.session.get(UserProfile, uid)
    state = db.session.get(AchievementState, uid)
    if (state and state.server_key and state.server_key != server_key(config)) or (
            owner and owner.media_server_type and owner.media_server_type.lower() !=
            config.get('MEDIA_SERVER_TYPE', 'plex').lower()):
        return None
    now = agora_utc()
    cycle = db.session.scalar(select(XPSeason).where(XPSeason.active == 1, XPSeason.status == 'active'))
    periods = windows(config, now, [cycle] if cycle else [])
    # Uma consulta por conjunto, mesmo com várias temporadas e recorrências.
    active = Medal.revoked_at.is_(None)
    rows = db.session.execute(select(Medal.achievement_id, func.max(Medal.unlocked_at).filter(active),
        func.sum(XPEvent.total_units), func.count(Medal.id).filter(active)).outerjoin(
            XPEvent, event_join()).where(Medal.media_user_id == uid).group_by(Medal.achievement_id)).all()
    earned = {key: (date, units or 0) for key, date, units, n in rows if n}
    occurrences = {key: n for key, date, units, n in rows}
    revoked = {key: units or 0 for key, date, units, n in rows if not n}
    blocked = set(db.session.scalars(select(AchievementBlock.achievement_id).where(AchievementBlock.media_user_id == uid)))
    # Carrega somente a última válida e os escopos candidatos do período atual.
    latest = select(Medal.id, func.row_number().over(partition_by=Medal.achievement_id,
        order_by=(active.desc(), Medal.unlocked_at.desc(), Medal.id.desc())).label('n')).where(
        Medal.media_user_id == uid).subquery()
    rules = {}
    scopes = {'once'}
    for key, d in catalog.items():
        rule = snapshot(key, d, periods.get(d['period'], (None, None)), config, seasons.zone())
        if d['period'] == 'season' and cycle:
            rule['season_id'] = cycle.id
        rules[key] = rule
        scopes.add(_scoped(rule, d))
    history, by_scope = {}, {}
    lookup = select(Medal, XPEvent, latest.c.n).join(latest, latest.c.id == Medal.id).outerjoin(
        XPEvent, event_join()).where((latest.c.n == 1) | Medal.scope.in_(scopes))
    for medal, event, n in db.session.execute(lookup):
        if n == 1:
            history[medal.achievement_id] = (medal, event)
        by_scope[medal.achievement_id, medal.scope] = (medal, event)
    total_units = db.session.scalar(select(func.sum(XPEvent.total_units)).where(
        XPEvent.media_user_id == uid, XPEvent.event_type == 'achievement'))
    rare = report(config)
    minimum = number(config, 'RARITY_MIN_USERS', 5)
    sample = max((m['eligible'] for m in rare['medals'].values()), default=0)
    insufficient = rare['enabled'] and bool(rare['medals']) and sample < minimum
    auto = db.session.scalar(select(Task).where(Task.name == 'achievement_auto',
        Task.payload == server_key(config), Task.status.in_(('completed', 'failed')))
        .order_by(Task.created_at.desc(), Task.id.desc()).limit(1))
    outcome = json.loads(auto.result or '{}') if auto else {}
    failed = bool(auto and auto.status == 'failed' and (
        outcome.get('offline') or digest(uid) in outcome.get('failures', [])
        or digest(uid) in outcome.get('postponed', [])))
    grants = owner and ledger.achievement_rewards_allowed(owner, config)
    show = config.get('ACHIEVEMENT_SHOW_PROGRESS', True)
    cards = []
    counts = dict.fromkeys(TIERS, 0)
    total = eligible = locked = temporary = 0
    recent = None
    for key, d in catalog.items():
        period = d['period']
        # Elegibilidade depende das regras. A última sincronização só afeta
        # a atualidade da projeção, nunca o tamanho da coleção.
        applicable = (config.get('XP_ENABLED', True) if key == 'permanent' else period in periods)
        unavailable = not applicable
        data = (state.progress if state else {}).get(key, {})
        value = safe(data.get('value'))
        seconds = int(safe(data.get('weekend_seconds')))
        if key == 'permanent':
            value = get_level_info(owner.lifetime_xp if owner else 0,
                                   normalize_level_table(config.get('XP_LEVEL_TABLE')))['level_number']
        elif (d['recurring'] and data.get('period') == period and period in periods
              and data.get('start') != rules[key]['start']):
            # O ciclo pode ter virado antes do próximo lote do agendador.
            value = seconds = 0
        elif data and (data.get('period') != period or (period == 'season' and
                       (not cycle or data.get('season_id') != cycle.id))):
            unavailable = True
        elif data.get('end') and datetime.fromisoformat(data['end'].rstrip('Z')) <= now:
            unavailable = True
        stale = applicable and key != 'permanent' and (failed or unavailable)
        show_last = stale and bool(data) and not unavailable
        unavailable |= stale
        rule = rules[key]
        scope = _scoped(rule, d)
        recurring = d['recurring']
        medals = []
        last = None
        for tier, goal in d['levels'].items():
            code = key+'_'+tier
            at, units = earned.get(code, (None, 0))
            historical = code in earned
            latest_pair = history.get(code)
            current_pair = by_scope.get((code, scope)) if recurring else latest_pair
            if recurring and not current_pair and rule.get('start') and latest_pair and _overlaps(latest_pair[0], rule):
                current_pair = latest_pair
            won = bool(current_pair and not current_pair[0].revoked_at)
            suspended = bool(current_pair and current_pair[0].revoked_at)
            excluded = code in blocked or suspended
            total += 1
            counts[tier] += historical
            eligible += historical or (applicable and not excluded)
            if not historical and applicable and not excluded:
                if stale:
                    temporary += 1
                else:
                    locked += 1
            hours = d.get('hours', {}).get(tier)
            reward = number(config, 'XP_'+tier.upper(), dict(bronze=25, silver=75, gold=150)[tier],
                            low=0) if grants and key != 'permanent' and not excluded else 0
            pair = current_pair or latest_pair
            saved = (pair[0].criteria or {}) if pair else {}
            original = saved.get('goal')
            medals.append(dict(code=code, tier=tier, name=tier_name(tier), won=won,
                historical=historical, times=occurrences.get(code, 0),
                at=date_text(pair[0].unlocked_at if pair else None),
                original=original, original_text=goal_text(key, original, saved.get('minimum_hours'))
                if original is not None else None,
                details=details(*pair, catalog) if pair else [],
                revoked=suspended, blocked=code in blocked, reward=reward,
                rarity=rare['medals'].get(code), hours=hours,
                target=goal_text(key, goal, hours), goal=goal,
                description=description(key, dict(rule, goal=goal, minimum_hours=hours))))
            if at and (not last or at > last):
                last = at
            if at and (not recent or at > recent['date'] or (at == recent['date'] and key == recent['key'])):
                recent = dict(title=d['title'], medal=tier_name(tier), date=at, at=date_text(at), key=key)
        won = [m for m in medals if m['won']]
        best = next((m for m in reversed(medals) if m['historical']), None)
        if not best and not config.get('ACHIEVEMENT_SHOW_LOCKED', True):
            continue
        target = next((m for m in medals if not m['won'] and not m['revoked'] and not m['blocked']), None)
        current = won[-1] if won else None
        focus = target or current or medals[0]
        complete = len(won) == len(medals)
        unavailable |= not target and not complete
        label, ratio, remaining = progress_text(key, value, focus['goal'], focus['hours'], seconds)
        percent = min(100, int(ratio*100))
        best_rank = TIERS.index(best['tier'])+1 if best else 0
        current_rank = TIERS.index(current['tier'])+1 if current else 0
        activity = bool(value or seconds)
        in_progress = not unavailable and bool(target) and activity
        finished = all(m['historical'] for m in medals)
        earlier = recurring and bool(best) and best_rank > current_rank
        grade = (best or focus)['rarity']
        status = ('complete' if complete else 'unavailable' if unavailable else 'earned' if won
                  else 'progress' if activity else 'locked')
        cards.append(dict(key=key, title=d['title'], status=status, medals=medals,
            best_rank=best_rank, current_rank=current_rank, historical_completed=finished,
            current_completed=complete, available=not unavailable, in_progress=in_progress,
            previous_cycle=earlier, current_progress=percent, locked=status == 'locked',
            current=current, best=best, last=date_text(last), target=target,
            occurrences=sum(m['times'] for m in medals),
            has_history=any(m['details'] for m in medals),
            kind=(_('Sazonal') if period == 'season' else _('Recorrente') if recurring
                  else _('Permanente') if period == 'permanent' else _('Periódica')),
            renewal=date_text(periods[period][1]) if recurring and period in periods and periods[period][1] else None,
            focus=focus, rarity=grade, progress=label, remaining=remaining,
            percent=percent, visible=show and (not unavailable or show_last), paid=xp_text(sum(earned.get(m['code'], (None, revoked.get(m['code'], 0)))[1]
            for m in medals)), recent=last.isoformat() if last else '', rank=best_rank,
            fresh=bool(last and last >= now-timedelta(days=7)), recurring=d['recurring']))
    count = sum(counts.values())
    return dict(cards=cards, temporary=temporary,
                disabled=len(definitions(config, include_disabled=True).keys() - catalog.keys()),
                occurrences=sum(c['occurrences'] for c in cards), total=total, eligible=eligible, count=count, locked=locked, counts=counts,
                percent=int(100*count/eligible) if eligible else 0, recent=recent, show=show,
                xp=xp_text(total_units), rare=rare['enabled'] and not insufficient, synced=date_text(state.through if state and state.source != 'manual' else None),
                prefs=(owner.achievement_preferences or {}) if owner else None, failed=failed,
                has_unavailable=any(not c['available'] for c in cards),
                rarity_minimum=minimum, insufficient=insufficient, sample=sample,
                refresh_seconds=min([max(1, int((bounds[1]-now).total_seconds())+1)
                                     for bounds in periods.values() if bounds[1]], default=86400))
