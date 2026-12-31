"""Dados da assinatura exibidos nos canais de autoatendimento."""
from datetime import datetime, timezone

from .. import extensions
from .xp.screens import effective_limit
from ..utils.periodo_de_teste import estado_do_teste, fim_do_teste


def dados_da_conta(perfil):
    from .data_manager import get_app_timezone
    situacao = 'Ativa' if perfil.status == 'active' else 'Inativa'
    teste_atual = estado_do_teste(perfil)
    if teste_atual:
        situacao = 'Em teste' if teste_atual == 'a_decorrer' else 'Teste encerrado'
    if extensions.data_manager.get_blocked_user(perfil.media_user_id):
        situacao = 'Bloqueada'
    vencimento = None
    if teste_atual:
        vencimento = fim_do_teste(perfil).astimezone(get_app_timezone()).strftime('%d/%m/%Y às %H:%M')
    elif perfil.expiration_date:
        try:
            vencimento = vencimento_local(perfil.expiration_date).strftime('%d/%m/%Y')
        except ValueError:
            vencimento = None
    return dict(nome=perfil.username, situacao=situacao, vencimento=vencimento or 'Não definido',
                telas=effective_limit(perfil.media_user_id, perfil.screen_limit) or 'Sem limite')


def vencimento_local(valor):
    from .data_manager import get_app_timezone
    fim = datetime.fromisoformat(valor)
    if fim.tzinfo is None:
        fim = fim.replace(tzinfo=timezone.utc)
    return fim.astimezone(get_app_timezone())


def dias_ate_vencimento(valor, agora=None):
    from .data_manager import get_app_timezone
    fuso = get_app_timezone()
    hoje = (agora or datetime.now(fuso)).astimezone(fuso).date()
    return (vencimento_local(valor).date() - hoje).days


def estado_do_vencimento(fim, agora, config):
    """Mesma janela de aviso na página da conta e no Telegram."""
    if fim <= agora:
        return 'expired', None
    dias = (fim.date() - agora.date()).days
    return ('expiring' if dias <= int(config.get('DAYS_TO_NOTIFY_EXPIRATION', 7)) else 'active'), dias


def dias_para_aviso(valor, antecedencia, agora=None):
    """A antecedência inclui o primeiro dia configurado e o dia do vencimento."""
    if not valor or not antecedencia or antecedencia <= 0:
        return None
    try:
        agora = agora or datetime.now(timezone.utc)
        fim = vencimento_local(valor)
        if fim <= agora:
            return None
        dias = (fim.date() - agora.astimezone(fim.tzinfo).date()).days
        return dias if 0 <= dias <= antecedencia else None
    except (ValueError, TypeError):
        return None


def assinantes_para_aviso(dados, antecedencia):
    if not antecedencia or antecedencia <= 0:
        return []
    agora = datetime.now(timezone.utc)
    return [uid for uid, perfil in dados.get_all_user_expirations().items()
            if dias_para_aviso(perfil.get('expiration_date'), antecedencia, agora) is not None]


def _tempo_restante(segundos):
    from math import ceil
    minutos = max(0, ceil(segundos / 60))
    dias, horas = divmod(minutos // 60, 24)
    partes = []
    for quantidade, unidade in [(dias, 'dia'), (horas, 'hora'), (minutos % 60, 'minuto')]:
        if quantidade:
            partes.append(f"{quantidade} {unidade}{'s' if quantidade != 1 else ''}")
    return ' e '.join(partes[:2]) or '0 minutos'


def dados_da_confirmacao(perfil, config):
    from .data_manager import get_app_timezone
    fuso = get_app_timezone()
    agora = datetime.now(fuso)
    teste = estado_do_teste(perfil)
    fim = fim_do_teste(perfil) if teste else None
    if perfil.expiration_date:
        try:
            fim = datetime.fromisoformat(perfil.expiration_date)
            if not fim.tzinfo:
                fim = fim.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    fim = fim.astimezone(fuso) if fim else None
    if extensions.data_manager.get_blocked_user(perfil.media_user_id) or perfil.status != 'active':
        indicador, situacao = '⛔', 'Suspensa'
    elif teste:
        indicador, situacao = ('🔵', 'Em teste') if teste == 'a_decorrer' else ('🔴', 'Expirada')
    elif fim:
        indicador, situacao = {
            'active': ('🟢', 'Ativa'), 'expired': ('🔴', 'Expirada'),
            'expiring': ('🟡', 'Próxima do vencimento'),
        }[estado_do_vencimento(fim, agora, config)[0]]
    elif perfil.expiration_date:
        indicador, situacao = '', ''
    else:
        indicador, situacao = '🟢', 'Permanente'
    return dict(indicador=indicador, situacao=situacao, telas=effective_limit(perfil.media_user_id, perfil.screen_limit) or 'Sem limite',
                vencimento=fim.strftime('%d/%m/%Y às %H:%M') if fim else '',
                tempo_restante=_tempo_restante((fim - agora).total_seconds()) if fim else '')
