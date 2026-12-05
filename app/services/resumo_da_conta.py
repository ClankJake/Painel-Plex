"""Dados da assinatura exibidos nos canais de autoatendimento."""
from datetime import datetime, timezone

from tzlocal import get_localzone

from .. import extensions
from ..utils.periodo_de_teste import estado_do_teste, fim_do_teste


def dados_da_conta(perfil):
    situacao = 'Ativa' if perfil.status == 'active' else 'Inativa'
    teste_atual = estado_do_teste(perfil)
    if teste_atual:
        situacao = 'Em teste' if teste_atual == 'a_decorrer' else 'Teste encerrado'
    if extensions.data_manager.get_blocked_user(perfil.media_user_id):
        situacao = 'Bloqueada'
    vencimento = None
    if teste_atual:
        vencimento = fim_do_teste(perfil).astimezone(get_localzone()).strftime('%d/%m/%Y às %H:%M')
    elif perfil.expiration_date:
        try:
            fim = datetime.fromisoformat(perfil.expiration_date)
            if not fim.tzinfo:
                fim = fim.replace(tzinfo=timezone.utc)
            vencimento = fim.astimezone(get_localzone()).strftime('%d/%m/%Y')
        except ValueError:
            vencimento = None
    return dict(nome=perfil.username, situacao=situacao, vencimento=vencimento or 'Não definido',
                telas=perfil.screen_limit or 'Sem limite')
