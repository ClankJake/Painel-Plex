"""Emissão de convites de teste pelos atendimentos privados do painel."""
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import false, update

from .. import extensions
from ..models import ExclusaoDePerfil, Invitation
from .data_manager import db_transaction
from .media_server.invitations import convite_expirado, teste_anterior_a_exclusao

MAX_POR_CONTATO_24H = 3
MAX_TOTAL_POR_HORA = 30


def bibliotecas(config, prefixo):
    return [nome.strip() for nome in config.get(prefixo + '_LIBRARIES', '').splitlines() if nome.strip()]


def validar_oferta(config, prefixo):
    if not isinstance(config.get(prefixo + '_LIBRARIES'), str) or not bibliotecas(config, prefixo):
        return 'Escolha pelo menos uma biblioteca para o teste.'
    for campo, rotulo, minimo, maximo in [
        ('DURATION', 'Duração do teste (min)', 1, 43200),
        ('VALIDITY', 'Validade do convite (min)', 0, 10080),
        ('SCREENS', 'Telas simultâneas', 0, 6),
    ]:
        valor = config.get(f'{prefixo}_{campo}')
        if type(valor) is not int or not minimo <= valor <= maximo:
            return f'{rotulo}: informe um número inteiro de {minimo} a {maximo}.'


def condicoes(config, prefixo):
    return dict(duracao=config[prefixo + '_DURATION'], telas=config[prefixo + '_SCREENS'] or 'ilimitadas',
                bibliotecas=', '.join(bibliotecas(config, prefixo)), validade=config[prefixo + '_VALIDITY'] or 'sem expiração')


def _resgate_liberado(convite):
    # Usar o ID do resgate evita liberar um teste só porque a pessoa editou
    # o contato no perfil. Convites antigos podem conter apenas o username.
    try:
        identidades = json.loads(convite.claimed_by_ids or '[]')
        coluna = ExclusaoDePerfil.media_user_id
        if not identidades:
            identidades = json.loads(convite.claimed_by_users or '[]')
            coluna = ExclusaoDePerfil.username
    except (ValueError, TypeError):
        return False
    if not isinstance(identidades, list):
        return False
    pessoas = {str(valor) for valor in identidades if valor}
    if len(pessoas) < convite.use_count:
        return False
    exclusoes = ExclusaoDePerfil.query.filter(coluna.in_(pessoas)).all()
    liberados = {getattr(e, coluna.key) for e in exclusoes
                 if teste_anterior_a_exclusao(convite.claimed_at, e)}
    return pessoas.issubset(liberados)


def _consultar(origem, telegram_id, tem_conta):
    proprios = Invitation.query.filter_by(origem_autoatendimento=origem)
    historico = Invitation.query.filter_by(telegram_id=telegram_id) if telegram_id else proprios
    usados = historico.filter(Invitation.use_count > 0, Invitation.trial_duration_minutes > 0)
    if any(not _resgate_liberado(convite) for convite in usados):
        return 'utilizado', None
    if tem_conta():
        return 'existente', None
    anterior = proprios.order_by(Invitation.created_at.desc()).first()
    if anterior and not anterior.use_count:
        if anterior.deleted_at:
            return 'revogado', None
        if not convite_expirado(anterior.expires_at):
            return 'reutilizado', anterior.code

    agora = datetime.now(timezone.utc)
    dia = (agora - timedelta(days=1)).isoformat()
    hora = (agora - timedelta(hours=1)).isoformat()
    if proprios.filter(Invitation.created_at >= dia).count() >= MAX_POR_CONTATO_24H:
        return 'limite', None
    recentes = Invitation.query.filter(Invitation.origem_autoatendimento.isnot(None), Invitation.created_at >= hora)
    if recentes.count() >= MAX_TOTAL_POR_HORA:
        return 'limite', None


@db_transaction
def _completar_convite_antigo(code, origem, numero, sessao_gowa):
    # O hash antigo só pode ser associado ao telefone quando o próprio contato volta.
    Invitation.query.filter_by(code=code, origem_autoatendimento=origem, whatsapp_numero=None,
                               use_count=0, deleted_at=None).update(
        {Invitation.whatsapp_numero: numero, Invitation.whatsapp_sessao_gowa: sessao_gowa})


def emitir(config, prefixo, origem, tem_conta, telegram_id=None, *, whatsapp_numero=None, sessao_gowa=None):
    estado = _consultar(origem, telegram_id, tem_conta)
    if estado:
        if whatsapp_numero and estado[0] == 'reutilizado':
            _completar_convite_antigo(estado[1], origem, whatsapp_numero, sessao_gowa)
        return estado
    # A consulta de rede fica fora da transação de escrita.
    disponiveis = {lib['title'].casefold(): lib['title']
                   for lib in extensions.media_server.get_libraries() or [] if lib.get('title')}
    libs = [disponiveis.get(nome.casefold()) for nome in bibliotecas(config, prefixo)]
    if not libs or not all(libs):
        return 'bibliotecas', None
    return _emitir_se_disponivel(config, prefixo, origem, tem_conta, telegram_id, libs, whatsapp_numero, sessao_gowa)


@db_transaction
def _emitir_se_disponivel(config, prefixo, origem, tem_conta, telegram_id, libs, whatsapp_numero, sessao_gowa):
    # No SQLite, iniciar a escrita antes de reler as cotas serializa os workers.
    # O UPDATE vazio adquire a trava inclusive quando ainda não existe convite.
    sessao = extensions.db.session
    sessao.execute(update(Invitation).where(false()).values(use_count=Invitation.use_count))
    sessao.expire_all()
    estado = _consultar(origem, telegram_id, tem_conta)
    if estado:
        return estado
    resultado = extensions.media_server.create_invitation(
        library_titles=libs, screens=config[prefixo + '_SCREENS'], allow_downloads=False,
        expires_in_minutes=config[prefixo + '_VALIDITY'], trial_duration_minutes=config[prefixo + '_DURATION'],
        max_uses=1, origem_convite='autoatendimento', telegram_id=telegram_id, origem_autoatendimento=origem,
        whatsapp_numero=whatsapp_numero, whatsapp_sessao_gowa=sessao_gowa,
        note='Autoatendimento no Telegram' if telegram_id else 'Autoatendimento no WhatsApp')
    if resultado.get('success'):
        return 'convite', resultado['code']
    return 'falha', None
