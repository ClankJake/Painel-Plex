# app/blueprints/api/system.py

import json
import logging
import os
import signal
import threading
import pytz
from collections import deque
from datetime import datetime

from flask import Blueprint, jsonify, request, current_app, session, url_for
from flask_login import login_user, current_user
from plexapi.myplex import MyPlexAccount
from flask_babel import gettext as _
from apscheduler.triggers.cron import CronTrigger
from tzlocal import get_localzone_name

from ...extensions import media_server, stats_manager, efi_manager, mercado_pago_manager, gates2b_manager, overseerr_manager, scheduler, data_manager, limiter, stream_manager , notifier_manager, push_manager
# 🐛 CORREÇÃO: 'backup_manager' NÃO pode ser importado por valor aqui. Ao contrário
# dos outros gestores, ele é instanciado mais tarde no create_app() (depois deste
# módulo já ter sido importado), por isso um "from ...extensions import backup_manager"
# congelava o valor None para sempre e todas as rotas de backup rebentavam com
# "'NoneType' object has no attribute ...". Importamos o MÓDULO e acedemos ao
# atributo em tempo de execução, quando já está preenchido.
from ... import extensions as _ext
from ...config import BOLETIM_PADRAO, desativar_autoatendimento_sem_agente, load_or_create_config, save_app_config, is_configured
from ...logging_config import LOG_LEVELS, apply_log_level
from ...services.boletim_log import LogBoletim, motivo
from ...models import User
from ..auth import admin_required, login_required
from ...services import audit, settings_validation, pendencias
from ...locks import trava_por_chave
from .decorators import chave_de_api_necessaria

logger = logging.getLogger(__name__)
system_api_bp = Blueprint('system_api', __name__)

# --- HELPERS ---
def _get_safe_timezone():
    """Tenta obter o timezone de forma segura, respeitando variáveis do Docker."""
    tz_env = os.environ.get('TZ')
    if tz_env:
        try: 
            return pytz.timezone(tz_env).zone
        except pytz.UnknownTimeZoneError: 
            pass
    try: 
        return get_localzone_name()
    except Exception: 
        return 'UTC'

# ==========================================
# ROTAS DE MONITORIZAÇÃO E LOGS
# ==========================================

@system_api_bp.route('/logs')
@login_required
@admin_required
@limiter.exempt # Isenta a rota de logs do rate limit para permitir atualizações em tempo real
def get_logs():
    try:
        log_file = current_app.config.get('LOG_FILE', 'app.log')
        # 🚀 OTIMIZAÇÃO: Usa deque(maxlen=500) para ler apenas o fim do ficheiro.
        # Evita picos gigantescos de RAM caso o ficheiro de log cresça muito!
        # O errors='replace' impede crashs na leitura se houver caracteres estranhos no log.
        with open(log_file, 'r', encoding='utf-8', errors='replace') as f:
            lines = deque(f, maxlen=500)
            return jsonify({"success": True, "logs": "".join(lines)})
    except FileNotFoundError:
        return jsonify({"success": True, "logs": _("O arquivo de log ainda não foi criado.")})
    except Exception as e:
        logger.error(f"Erro ao ler o ficheiro de log: {e}")
        return jsonify({"success": False, "message": _("Não foi possível ler o arquivo de log.")}), 500

@system_api_bp.route('/logs/clear', methods=['POST'])
@login_required
@admin_required
def clear_logs():
    try:
        log_file = current_app.config.get('LOG_FILE', 'app.log')
        with open(log_file, 'w') as f:
            pass # Trunca o ficheiro para 0 bytes
        logger.info(f"O ficheiro de log '{log_file}' foi limpo pelo utilizador '{current_user.username}'.")
        # 🛡️ Limpar o log é a ação que apagava o rasto de todas as outras. Fica
        # registado na auditoria, que é uma tabela e não este ficheiro.
        audit.registar('log.limpar', alvo_tipo='ficheiro', alvo_id=log_file)
        return jsonify({"success": True, "message": _("Arquivo de log limpo com sucesso.")})
    except Exception as e:
        logger.error(f"Erro ao limpar o ficheiro de log: {e}")
        return jsonify({"success": False, "message": _("Não foi possível limpar o arquivo de log.")}), 500

@system_api_bp.route('/dashboard-summary')
@login_required
@admin_required
@limiter.exempt 
def get_dashboard_summary():
    try:
        # Só o NÚMERO de streams interessa a este resumo. Pedir aqui o
        # 'get_active_sessions()' completo trazia a lista de sessões inteira —
        # avatares, capas e detalhes de transcode — para no fim ficar apenas com
        # o contador. A lista detalhada é servida pelo /active-streams, que o
        # frontend carrega em separado.
        active_streams = stream_manager.get_active_stream_count()

        all_users = media_server.get_all_users()
        total_users = len(all_users) if all_users else 0
        blocked_users = data_manager.count_blocked_users()
        active_users = total_users - blocked_users

        now = datetime.now()
        financial_summary = data_manager.get_financial_summary(now.year, now.month, renewal_days=7)

        summary_data = {
            "active_streams": active_streams,
            "total_users": total_users,
            "active_users": active_users,
            "blocked_users": blocked_users,
            "monthly_revenue": financial_summary.get('total_revenue', 0),
            "upcoming_renewals": len(financial_summary.get('upcoming_expirations', [])),
            "daily_revenue": financial_summary.get('daily_revenue', {})
        }

        return jsonify({"success": True, "summary": summary_data})
    except Exception as e:
        logger.error(f"Erro ao obter o resumo do dashboard: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Falha ao obter dados do dashboard."}), 500

@system_api_bp.route('/active-streams')
@login_required
@admin_required
@limiter.exempt
def get_active_streams():
    """Retorna detalhes das sessões ativas."""
    try:
        sessions_data = stream_manager.get_now_playing()
        return jsonify(sessions_data)
    except Exception as e:
        logger.error(f"Erro ao obter streams ativos: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Falha ao obter streams ativos."}), 500

@system_api_bp.route('/system-health')
@login_required
@admin_required
@limiter.exempt 
def get_system_health():
    """Verifica e retorna o estado de todos os serviços integrados."""
    # ⚠️ A chave chamava-se 'plex' e o painel mostrava "Servidor Plex" por cima do
    # estado de um Jellyfin. O rótulo vem agora do próprio servidor
    # (`media_server.short_name`, no template) e a chave deixou de o presumir.
    services = {"media_server": media_server}

    # O Tautulli só fala com o Plex: num painel cujas estatísticas saem do
    # próprio servidor de média não é um serviço "desativado", é um serviço que
    # não existe — e um cartão apagado no estado do sistema é uma pergunta que o
    # administrador não tem como fechar.
    if getattr(getattr(media_server, 'capabilities', None), 'estatisticas_externas', False):
        services["tautulli"] = stats_manager

    services.update(efi=efi_manager, mercado_pago=mercado_pago_manager, gates2b=gates2b_manager)
    health_status = {}
    for name, service in services.items():
        try:
            health_status[name] = service.check_status()
        except Exception:
            # Uma falha no diagnóstico não confirma que o serviço está fora do ar.
            logger.exception("Falha ao verificar a integração %s", name)
            health_status[name] = {
                "status": "UNKNOWN",
                "message": _("A verificação falhou. Tente atualizar novamente.")
            }

    running = scheduler.running
    health_status["scheduler"] = {
        "status": "RUNNING" if running else "STOPPED",
        "message": _("Agendador em execução.") if running else _("Agendador parado.")
    }
    return jsonify({"success": True, "health": health_status})

@system_api_bp.route('/audit-logs')
@login_required
@admin_required
def get_audit_logs():
    """A trilha de auditoria: quem mudou o quê, quando e de onde.

    🛡️ **Só leitura, e de propósito.** Não há rota para apagar nem para limpar
    — ao contrário do `app.log`, que tem um botão nas Configurações. Uma trilha
    que a pessoa auditada pode apagar não responde à única pergunta para que
    existe. Quem precisar de a truncar tem a base de dados.
    """
    try:
        desvio = max(0, request.args.get('offset', 0, type=int) or 0)
        limite = request.args.get('limit', 50, type=int) or 50
        entradas, total = audit.listar(
            limite=limite,
            desvio=desvio,
            acao=request.args.get('action', type=str),
        )
        return jsonify({
            "success": True,
            "logs": entradas,
            "total": total,
            # `ha_mais` vai calculado do servidor: a interface não tem como
            # saber se a página veio curta por ser a última ou por o limite
            # ter sido aparado.
            "ha_mais": (desvio + len(entradas)) < total,
            "acoes": audit.acoes_registadas(),
        })
    except Exception as e:
        logger.error(f"Erro ao obter a trilha de auditoria: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Falha ao obter a auditoria.")}), 500


@system_api_bp.route('/termination-logs')
@login_required
@admin_required
@limiter.exempt
def get_termination_logs():
    """Endpoint para obter os logs de términos de sessões."""
    try:
        page, size = data_manager.normalizar_paginacao(request.args.get('pagina'), request.args.get('por_pagina'))
    except ValueError:
        return jsonify(success=False, message=_("Paginação inválida.")), 400
    try:
        result = data_manager.termination_page(
            page, size, request.args.get('q', '').strip(), request.args.get('motivo', '').strip()
        )
        for log in result['logs']:
            if isinstance(log.get('timestamp'), datetime):
                log['timestamp'] = log['timestamp'].strftime('%Y-%m-%dT%H:%M:%S')
        return jsonify(success=True, **result)
    except Exception as e:
        logger.error(f"Erro ao obter logs de término: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Falha ao obter logs."}), 500

@system_api_bp.route('/termination-logs/<int:log_id>', methods=['DELETE'])
@login_required
@admin_required
def delete_termination_log(log_id):
    """Endpoint para apagar um log de término específico."""
    try:
        if data_manager.delete_stream_termination_log(log_id):
            return jsonify({"success": True, "message": _(
                "Registro removido da auditoria.")})
        else:
            return jsonify({"success": False, "message": _("Log não encontrado.")}), 404
    except Exception as e:
        logger.error(f"Erro ao apagar o log de término {log_id}: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Falha ao apagar o log."}), 500

@system_api_bp.route('/termination-logs/clear-all', methods=['POST'])
@login_required
@admin_required
def clear_all_termination_logs():
    """Endpoint para limpar todos os logs de término."""
    try:
        deleted_count = data_manager.clear_all_stream_termination_logs()
        return jsonify({"success": True, "message": _("Registros removidos da visualização: %(count)d.", count=deleted_count)})
    except Exception as e:
        logger.error(f"Erro ao limpar todos os logs de término: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Falha ao limpar os logs."}), 500

# ==========================================
# CONFIGURAÇÕES DA APLICAÇÃO (SETTINGS)
# ==========================================

_settings_lock = threading.Lock()


@system_api_bp.route('/settings', methods=['GET', 'POST'])
@login_required
@admin_required
def api_settings():
    # Uma gravação automática e uma manual podem chegar ao mesmo tempo.
    with _settings_lock, trava_por_chave('config', 'tarefas'):
        return _handle_settings()


@system_api_bp.route('/settings/boletim.jpg')
@login_required
@admin_required
@limiter.limit('5 per minute', override_defaults=False)
def previa_boletim():
    from ...services.boletim import gerar_boletim

    log = LogBoletim('prévia')
    log.info("Gerando a prévia sem enviar mensagens.")
    agora = datetime.now(pytz.timezone(_get_safe_timezone()))
    try:
        boletim = gerar_boletim(_ext.stats_manager, load_or_create_config(), agora, log=log)
    except Exception as erro:
        log.error("Falha ao gerar a prévia (%s).", motivo(erro))
        return _('Falha ao gerar a prévia. Consulte os logs do sistema.'), 500
    if not boletim:
        return _('Nenhum título disponível para o boletim dos últimos sete dias.'), 404
    return current_app.response_class(boletim[0], mimetype='image/jpeg', headers={'Cache-Control': 'no-store'})


@system_api_bp.get('/settings/boletim/bibliotecas')
@login_required
@admin_required
@limiter.limit('10 per minute', override_defaults=False)
def bibliotecas_boletim():
    from ...services.boletim import bibliotecas_disponiveis

    try:
        opcoes = bibliotecas_disponiveis(load_or_create_config())
    except Exception as erro:
        LogBoletim('bibliotecas').warning("Falha ao listar bibliotecas (%s).", motivo(erro))
        opcoes = {}
    if not opcoes:
        return jsonify(success=False, message=_('Nenhuma biblioteca disponível.')), 503
    return jsonify(success=True, bibliotecas=[
        dict(id=token, nome=f'{nome} ({chave})') for token, (chave, nome) in opcoes.items()
    ])


@system_api_bp.route('/settings/boletim/grupos')
@login_required
@admin_required
@limiter.limit('10 per minute', override_defaults=False)
def grupos_boletim():
    from ...services import boletim_whatsapp

    config = load_or_create_config()
    if not boletim_whatsapp.disponivel(config):
        return jsonify(success=False, message=_('Ative e configure o WhatsApp em Notificações.')), 400
    try:
        grupos = boletim_whatsapp.listar_grupos(config)
    except Exception as erro:
        LogBoletim('grupos').warning("Falha ao listar grupos do WhatsApp (%s).", motivo(erro))
        return jsonify(success=False, message=_(
            'Não foi possível listar os grupos. Confira a conexão do WhatsApp ou informe os IDs manualmente.')), 502
    return jsonify(success=True, grupos=grupos), 200, {'Cache-Control': 'no-store'}


@system_api_bp.route('/settings/boletim/teste', methods=['POST'])
@login_required
@admin_required
@limiter.limit('3 per minute', override_defaults=False)
def teste_boletim():
    from ...services import boletim_whatsapp
    from ...services.boletim import gerar_boletim
    from ...services.boletim_envio import enviar_teste

    log = LogBoletim('teste')
    config = load_or_create_config()
    if not boletim_whatsapp.disponivel(config):
        log.warning("Teste cancelado. Confira a configuração do WhatsApp em Notificações.")
        return jsonify(success=False, message=_('Ative e configure o WhatsApp em Notificações.')), 400
    dados = request.get_json(silent=True)
    numero = boletim_whatsapp.telefone(dados.get('telefone'), config) if isinstance(dados, dict) else None
    if not numero:
        log.warning("Teste cancelado. Número de WhatsApp inválido.")
        return jsonify(success=False, message=_('Informe um número de WhatsApp válido com DDD.')), 400
    log.info("Iniciando o teste individual de WhatsApp.")
    agora = datetime.now(pytz.timezone(_get_safe_timezone()))
    try:
        boletim = gerar_boletim(_ext.stats_manager, config, agora, log=log)
    except Exception as erro:
        log.error("Falha ao gerar o boletim de teste (%s).", motivo(erro))
        return jsonify(success=False, message=_('Falha ao gerar o teste. Consulte os logs do sistema.')), 500
    if not boletim:
        return jsonify(success=False, message=_('Nenhum título disponível para o boletim dos últimos sete dias.')), 404
    try:
        enviar_teste(_ext.notifier_manager, config, numero, *boletim)
    except Exception as erro:
        log.error("Envio de teste pelo WhatsApp sem confirmação (%s).", motivo(erro))
        return jsonify(success=False, message=_('Falha ao enviar o teste. Confira o número e o provedor.')), 502
    log.info("Teste aceito pelo provedor de WhatsApp em %.1f s.", log.duracao())
    return jsonify(success=True, message=_('Boletim de teste enviado somente ao número informado.'))


def reaplicar_horarios():
    with _settings_lock, trava_por_chave('config', 'tarefas'):
        config = load_or_create_config()
        return _aplicar_horarios(config, config)


def _aplicar_horarios(config, anterior):
    from ...scheduler import agendar_boletim, backup_job, cleanup_image_cache_job
    pendentes = set(pendencias.pendentes('horario'))
    falhas = []
    for job, chave, opcional, func in (
        ('expiration_notification_job', 'EXPIRATION_NOTIFICATION_TIME', None, None),
        ('removal_job', 'BLOCK_REMOVAL_TIME', None, None),
        ('cleanup_job', 'CLEANUP_TIME', None, None),
        ('stream_check_job', 'STREAM_CHECK_INTERVAL_SECONDS', None, None),
        ('sync_xp_job', 'XP_SYNC_HOURS', None, None),
        ('backup_job', 'BACKUP_TIME', 'BACKUP_ENABLED', backup_job),
        ('weekly_digest_job', 'WEEKLY_TIME', 'WEEKLY_ENABLED', None),
        ('cleanup_image_cache_job', 'IMAGE_CACHE_CLEANUP_TIME', 'IMAGE_CACHE_CLEANUP_ENABLED', cleanup_image_cache_job),
    ):
        if job not in pendentes and config.get(chave) == anterior.get(chave) and (
                not opcional or config.get(opcional) == anterior.get(opcional)):
            continue
        try:
            if job == 'weekly_digest_job':
                agendar_boletim(scheduler, config, _get_safe_timezone())
            elif opcional and not config.get(opcional):
                if scheduler.get_job(job):
                    scheduler.remove_job(job)
            elif job == 'sync_xp_job':
                from ...scheduler import xp_trigger
                scheduler.reschedule_job(job, trigger=xp_trigger(config, _get_safe_timezone()))
            elif job == 'stream_check_job':
                scheduler.reschedule_job(job, trigger='interval', seconds=int(config[chave]))
            else:
                hora, minuto = map(int, config[chave].split(':')[:2])
                trigger = CronTrigger(hour=hora, minute=minuto, timezone=_get_safe_timezone())
                if opcional:
                    scheduler.add_job(id=job, func=func, replace_existing=True,
                                      misfire_grace_time=3600, trigger=trigger)
                else:
                    scheduler.reschedule_job(job, trigger=trigger)
        except Exception:
            logger.exception("Falha ao reagendar %s.", job)
            falhas.append(job)
            pendencias.registrar('horario', job)
        else:
            if job in pendentes:
                pendencias.concluir('horario', job)
    if falhas or pendentes:
        _ext.db.session.commit()
    return falhas


def _handle_settings():
    if request.method == 'POST':
        old_config = load_or_create_config()
        config_to_update = old_config.copy()
        new_data = request.get_json(silent=True)
        if not isinstance(new_data, dict):
            return jsonify(success=False, message=_("Dados de configuração inválidos.")), 400
        error = settings_validation.validate_schedule_and_prices(new_data)
        if error:
            return jsonify(success=False, message=error), 400
        if 'LOG_LEVEL' in new_data and new_data['LOG_LEVEL'] not in tuple(LOG_LEVELS):
            return jsonify(success=False, message=_("Nível de log inválido.")), 400
        
        from ...xp_settings import validate
        try:
            xp_changes = validate(new_data, old_config)
        except (ValueError, TypeError, OverflowError):
            return jsonify(success=False, message=_('Confira os níveis, períodos e valores de XP.')), 400
        if any(k in xp_changes and xp_changes[k] != old_config.get(k)
               for k in ('XP_LIBRARIES', 'XP_SKIP_LIBRARIES', 'XP_PROTECT', 'XP_SOURCE')):
            from ...services.xp.libraries import available, filters, permitted
            proposed = old_config | xp_changes
            if any(filters(proposed)):
                try:
                    catalog = available()
                except Exception:
                    catalog = []
                if not catalog:
                    return jsonify(success=False, message=_('Falha ao validar as bibliotecas.')), 503
                if all(permitted(row, proposed) for row in catalog):
                    return jsonify(success=False, message=_('Nenhuma biblioteca pode pontuar com esses filtros.')), 400
        from ...services.achievements.settings import validate as validate_achievements
        try:
            achievement_changes = validate_achievements(new_data, old_config)
        except ValueError as exc:
            return jsonify(success=False, message=str(exc)), 400
        config_to_update.update(achievement_changes)
        config_to_update.update(xp_changes)
        if xp_changes:
            from time import time
            from ...services.xp.mission_rules import record
            record(old_config, config_to_update, int(time()))
        fields_to_update = [
            *BOLETIM_PADRAO,
            'APP_TITLE', 'LOG_LEVEL', 'DAYS_TO_REMOVE_BLOCKED_USER',
            'EXPIRATION_NOTIFICATION_TIME', 'BLOCK_REMOVAL_TIME', 'WEBHOOK_URL', 'WEBHOOK_ENABLED',
            'WEBHOOK_AUTHORIZATION_HEADER', 'WEBHOOK_EXPIRATION_MESSAGE_TEMPLATE', 'WEBHOOK_RENEWAL_MESSAGE_TEMPLATE', 'WEBHOOK_REACTIVATION_MESSAGE_TEMPLATE',
            'AUTO_BOT_ENABLED', 'AUTO_BOT_SUPPORT', 'AUTO_BOT_TRIAL', 'AUTO_BOT_MESSAGES',
            'AUTO_BOT_LIBRARIES', 'AUTO_BOT_DURATION', 'AUTO_BOT_VALIDITY', 'AUTO_BOT_SCREENS',
            'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID', 'TELEGRAM_ENABLED', 'TELEGRAM_EXPIRATION_MESSAGE_TEMPLATE',
            'TELEGRAM_RENEWAL_MESSAGE_TEMPLATE', 'TELEGRAM_REACTIVATION_MESSAGE_TEMPLATE', 'DAYS_TO_NOTIFY_EXPIRATION', 'APP_BASE_URL',
            'TAUTULLI_URL', 'TAUTULLI_API_KEY',
            # 🐛 Estes dois estavam na página de Conexões, editáveis, e não
            # estavam aqui: gravar descartava-os em silêncio e o
            # `jellyfin_changed` lá abaixo nunca podia ser verdade. Os do Plex
            # não aparecem nesta lista porque têm tratamento próprio (chegam
            # em minúsculas, do assistente); os do Jellyfin não tinham nenhum.
            'JELLYFIN_URL', 'JELLYFIN_API_KEY',
            'EFI_CLIENT_ID', 'EFI_CLIENT_SECRET', 'EFI_CERTIFICATE', 'EFI_SANDBOX', 'EFI_PIX_KEY',
            'EFI_USE_MTLS', 'EFI_WEBHOOK_HMAC_SECRET',
            'MERCADOPAGO_ACCESS_TOKEN', 'MERCADOPAGO_WEBHOOK_SECRET', 'MERCADOPAGO_MIN_AMOUNT',
            'RENEWAL_PRICE', 'EFI_ENABLED', 'MERCADOPAGO_ENABLED',
            'GATES2B_ENABLED', 'GATES2B_AUTH_TOKEN', 'GATES2B_MIN_AMOUNT',
            'TELEGRAM_TRIAL_END_MESSAGE_TEMPLATE', 'WEBHOOK_TRIAL_END_MESSAGE_TEMPLATE',
            'TELEGRAM_TRIAL_EXTENDED_MESSAGE_TEMPLATE', 'WEBHOOK_TRIAL_EXTENDED_MESSAGE_TEMPLATE',
            # Só se usam num servidor de contas locais: é a mensagem que leva a
            # palavra-passe NOVA de uma conta que teve de ser criada de novo.
            'TELEGRAM_CREDENTIALS_MESSAGE_TEMPLATE', 'WEBHOOK_CREDENTIALS_MESSAGE_TEMPLATE',
            'DISCORD_CREDENTIALS_MESSAGE_TEMPLATE', 'WHATSAPP_CREDENTIALS_MESSAGE_TEMPLATE',
            # O link de "esqueci-me da palavra-passe" — também só em servidores
            # de contas locais.
            'TELEGRAM_PASSWORD_RESET_MESSAGE_TEMPLATE', 'WEBHOOK_PASSWORD_RESET_MESSAGE_TEMPLATE',
            'DISCORD_PASSWORD_RESET_MESSAGE_TEMPLATE', 'WHATSAPP_PASSWORD_RESET_MESSAGE_TEMPLATE',
            'OVERSEERR_ENABLED', 'OVERSEERR_URL', 'OVERSEERR_API_KEY',
            'DISABLE_ONLINE_MEDIA_SOURCES_ON_CLAIM', 'ONLINE_MEDIA_SOURCES_TO_DISABLE',
            'CLEANUP_PENDING_PAYMENTS_ENABLED', 'CLEANUP_PENDING_PAYMENTS_DAYS', 'CLEANUP_TIME',
            'IMAGE_CACHE_CLEANUP_ENABLED', 'IMAGE_CACHE_MAX_AGE_DAYS', 'IMAGE_CACHE_CLEANUP_TIME',
            'ENABLE_LINK_SHORTENER', 'PAYMENT_LINK_GRACE_PERIOD_DAYS',
            'PAYMENT_TOKEN_VALIDITY_DAYS',
            'SHORT_LINK_CLEANUP_ENABLED', 'SHORT_LINK_MAX_AGE_DAYS',
            'ACHIEVEMENT_MOVIE_MARATHON_BRONZE', 'ACHIEVEMENT_MOVIE_MARATHON_SILVER', 'ACHIEVEMENT_MOVIE_MARATHON_GOLD',
            'ACHIEVEMENT_SERIES_BINGER_BRONZE', 'ACHIEVEMENT_SERIES_BINGER_SILVER', 'ACHIEVEMENT_SERIES_BINGER_GOLD',
            'ACHIEVEMENT_TIME_TRAVELER_BRONZE', 'ACHIEVEMENT_TIME_TRAVELER_SILVER', 'ACHIEVEMENT_TIME_TRAVELER_GOLD',
            'ACHIEVEMENT_DIRECTOR_FAN_BRONZE', 'ACHIEVEMENT_DIRECTOR_FAN_SILVER', 'ACHIEVEMENT_DIRECTOR_FAN_GOLD',
            'ACHIEVEMENT_NIGHT_OWL_BRONZE', 'ACHIEVEMENT_NIGHT_OWL_SILVER', 'ACHIEVEMENT_NIGHT_OWL_GOLD',
            'ACHIEVEMENT_PIONEER_BRONZE', 'ACHIEVEMENT_PIONEER_SILVER', 'ACHIEVEMENT_PIONEER_GOLD', 'ACHIEVEMENT_PIONEER_WINDOW_HOURS',
            'XP_PER_MINUTE_WATCHED', 'XP_BONUS_PER_COMPLETED_ITEM', 'XP_COMPLETION_THRESHOLD_PERCENT',
            'XP_LEVEL_TABLE', 'XP_RESET_ENABLED', 'XP_RESET_MONTHS',
            'RECOMMENDATIONS_ENABLED', 'RECOMMENDATIONS_HISTORY_DAYS', 'RECOMMENDATIONS_MIN_PERCENT_WATCHED',
            'RECOMMENDATIONS_MIN_CO_OCCURRENCE', 'RECOMMENDATIONS_MAX_SECTIONS', 'RECOMMENDATIONS_ITEMS_PER_SECTION',
            'RECOMMENDATIONS_TRENDING_LIMIT', 'RECOMMENDATIONS_RESPECT_PRIVACY', 'RECOMMENDATIONS_GENRE_LOOKUP_LIMIT',
            'BULK_SEND_INTERVAL_SECONDS',
            'WHATSAPP_AUTO_ENABLED', 'WHATSAPP_AUTO_MESSAGES', 'WHATSAPP_WEBHOOK_SECRET', 'WHATSAPP_GOWA_BUTTONS',
            'WHATSAPP_AUTO_TRIAL', 'WHATSAPP_AUTO_LIBRARIES', 'WHATSAPP_AUTO_DURATION',
            'WHATSAPP_AUTO_VALIDITY', 'WHATSAPP_AUTO_SCREENS',
            'WHATSAPP_ENABLED', 'WHATSAPP_PROVIDER', 'WHATSAPP_API_URL', 'WHATSAPP_API_KEY', 'WHATSAPP_INSTANCE', 'WHATSAPP_DEFAULT_COUNTRY_CODE', 'WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE', 'WHATSAPP_EXPIRATION_MESSAGE_TEMPLATE', 'WHATSAPP_RENEWAL_MESSAGE_TEMPLATE', 'WHATSAPP_REACTIVATION_MESSAGE_TEMPLATE', 'WHATSAPP_TRIAL_END_MESSAGE_TEMPLATE', 'WHATSAPP_TRIAL_EXTENDED_MESSAGE_TEMPLATE', 'WHATSAPP_BULK_MESSAGE_TEMPLATE',
            'TELEGRAM_MEDIA_REQUEST_MESSAGE_TEMPLATE', 'WHATSAPP_MEDIA_REQUEST_MESSAGE_TEMPLATE', 'DISCORD_MEDIA_REQUEST_MESSAGE_TEMPLATE',
            'PRORATION_ENABLED', 'PRORATION_MIN_CHARGE', 'PRORATION_MIN_DAYS', 'PRORATION_FREE_BELOW_MINIMUM',
            'REFERRAL_ENABLED', 'REFERRAL_REWARD_TYPE', 'REFERRAL_REWARD_DAYS', 'REFERRAL_REWARD_CREDIT',
            'REFERRAL_DEFAULT_INVITE_CODE', 'REFERRAL_MAX_REWARDS_PER_USER',
            'TELEGRAM_MEDIA_PENDING_MESSAGE_TEMPLATE',
            'WHATSAPP_MEDIA_PENDING_MESSAGE_TEMPLATE',
            'DISCORD_MEDIA_PENDING_MESSAGE_TEMPLATE',
            'TELEGRAM_MEDIA_APPROVED_MESSAGE_TEMPLATE',
            'WHATSAPP_MEDIA_APPROVED_MESSAGE_TEMPLATE',
            'DISCORD_MEDIA_APPROVED_MESSAGE_TEMPLATE',
            'TELEGRAM_MEDIA_AVAILABLE_MESSAGE_TEMPLATE',
            'WHATSAPP_MEDIA_AVAILABLE_MESSAGE_TEMPLATE',
            'DISCORD_MEDIA_AVAILABLE_MESSAGE_TEMPLATE',
            'TELEGRAM_MEDIA_DECLINED_MESSAGE_TEMPLATE',
            'WHATSAPP_MEDIA_DECLINED_MESSAGE_TEMPLATE',
            'DISCORD_MEDIA_DECLINED_MESSAGE_TEMPLATE',
            'TELEGRAM_MEDIA_FAILED_MESSAGE_TEMPLATE',
            'WHATSAPP_MEDIA_FAILED_MESSAGE_TEMPLATE',
            'DISCORD_MEDIA_FAILED_MESSAGE_TEMPLATE',
            'TELEGRAM_BULK_MESSAGE_TEMPLATE', 'DISCORD_BULK_MESSAGE_TEMPLATE', 'WEBHOOK_BULK_MESSAGE_TEMPLATE',
            'UNIVERSAL_EXPIRATION_ENABLED', 'UNIVERSAL_EXPIRATION_TIME',
            'DISCORD_ENABLED', 'DISCORD_WEBHOOK_URL', 'DISCORD_EXPIRATION_MESSAGE_TEMPLATE',
            'DISCORD_RENEWAL_MESSAGE_TEMPLATE', 'DISCORD_REACTIVATION_MESSAGE_TEMPLATE', 'DISCORD_TRIAL_END_MESSAGE_TEMPLATE',
            'DISCORD_TRIAL_EXTENDED_MESSAGE_TEMPLATE',
            'STREAM_CHECK_INTERVAL_SECONDS', 'TERMINATION_MSG_BLOCKED_MANUAL', 'TERMINATION_MSG_BLOCKED_EXPIRED',
            'TERMINATION_MSG_BLOCKED_TRIAL_EXPIRED', 'TERMINATION_MSG_SCREEN_LIMIT', 'SCREEN_LIMIT_TERMINATION_STRATEGY',
            'FORCE_STREAM_TERMINATION',
            'BACKUP_ENABLED', 'BACKUP_TIME', 'BACKUP_MAX_COUNT',
            # ⚠️ As CHAVES VAPID não estão aqui de propósito: não vêm do
            # formulário, são geradas pelo painel na primeira vez que as
            # notificações são ligadas. Aceitá-las do navegador deixava
            # qualquer administrador invalidar, sem saber, todas as
            # subscrições já feitas.
            'PUSH_ENABLED', 'PUSH_VAPID_SUBJECT',
            'PUSH_ADMIN_PAYMENTS', 'PUSH_ADMIN_MEDIA_REQUESTS', 'PUSH_ADMIN_INVITES',
            'PUSH_EXPIRATION_TITLE_TEMPLATE', 'PUSH_EXPIRATION_MESSAGE_TEMPLATE',
            'PUSH_RENEWAL_TITLE_TEMPLATE', 'PUSH_RENEWAL_MESSAGE_TEMPLATE',
            'PUSH_REACTIVATION_TITLE_TEMPLATE', 'PUSH_REACTIVATION_MESSAGE_TEMPLATE',
            'PUSH_TRIAL_END_TITLE_TEMPLATE', 'PUSH_TRIAL_END_MESSAGE_TEMPLATE',
            'PUSH_TRIAL_EXTENDED_TITLE_TEMPLATE', 'PUSH_TRIAL_EXTENDED_MESSAGE_TEMPLATE',
            'PUSH_BULK_TITLE_TEMPLATE', 'PUSH_BULK_MESSAGE_TEMPLATE',
            'PUSH_MEDIA_REQUEST_TITLE_TEMPLATE', 'PUSH_MEDIA_REQUEST_MESSAGE_TEMPLATE',
            'PUSH_MEDIA_PENDING_TITLE_TEMPLATE', 'PUSH_MEDIA_PENDING_MESSAGE_TEMPLATE',
            'PUSH_MEDIA_APPROVED_TITLE_TEMPLATE', 'PUSH_MEDIA_APPROVED_MESSAGE_TEMPLATE',
            'PUSH_MEDIA_AVAILABLE_TITLE_TEMPLATE', 'PUSH_MEDIA_AVAILABLE_MESSAGE_TEMPLATE',
            'PUSH_MEDIA_DECLINED_TITLE_TEMPLATE', 'PUSH_MEDIA_DECLINED_MESSAGE_TEMPLATE',
            'PUSH_MEDIA_FAILED_TITLE_TEMPLATE', 'PUSH_MEDIA_FAILED_MESSAGE_TEMPLATE',
        ]
        
        numeric_fields = [
            'AUTO_BOT_DURATION', 'AUTO_BOT_VALIDITY', 'AUTO_BOT_SCREENS',
            'WHATSAPP_AUTO_DURATION', 'WHATSAPP_AUTO_VALIDITY', 'WHATSAPP_AUTO_SCREENS',
            'DAYS_TO_REMOVE_BLOCKED_USER', 'DAYS_TO_NOTIFY_EXPIRATION',
            'CLEANUP_PENDING_PAYMENTS_DAYS', 'IMAGE_CACHE_MAX_AGE_DAYS', 'SHORT_LINK_MAX_AGE_DAYS',
            'PAYMENT_LINK_GRACE_PERIOD_DAYS', 'PAYMENT_TOKEN_VALIDITY_DAYS',
            'ACHIEVEMENT_MOVIE_MARATHON_BRONZE', 'ACHIEVEMENT_MOVIE_MARATHON_SILVER', 'ACHIEVEMENT_MOVIE_MARATHON_GOLD',
            'ACHIEVEMENT_SERIES_BINGER_BRONZE', 'ACHIEVEMENT_SERIES_BINGER_SILVER', 'ACHIEVEMENT_SERIES_BINGER_GOLD',
            'ACHIEVEMENT_TIME_TRAVELER_BRONZE', 'ACHIEVEMENT_TIME_TRAVELER_SILVER', 'ACHIEVEMENT_TIME_TRAVELER_GOLD',
            'ACHIEVEMENT_DIRECTOR_FAN_BRONZE', 'ACHIEVEMENT_DIRECTOR_FAN_SILVER', 'ACHIEVEMENT_DIRECTOR_FAN_GOLD',
            'ACHIEVEMENT_NIGHT_OWL_BRONZE', 'ACHIEVEMENT_NIGHT_OWL_SILVER', 'ACHIEVEMENT_NIGHT_OWL_GOLD',
            'ACHIEVEMENT_PIONEER_BRONZE', 'ACHIEVEMENT_PIONEER_SILVER', 'ACHIEVEMENT_PIONEER_GOLD', 'ACHIEVEMENT_PIONEER_WINDOW_HOURS',
            'STREAM_CHECK_INTERVAL_SECONDS', 'BACKUP_MAX_COUNT', 'XP_BONUS_PER_COMPLETED_ITEM', 'XP_COMPLETION_THRESHOLD_PERCENT', 'REFERRAL_REWARD_DAYS', 'REFERRAL_MAX_REWARDS_PER_USER', 'PRORATION_MIN_DAYS',
            'RECOMMENDATIONS_HISTORY_DAYS', 'RECOMMENDATIONS_MIN_PERCENT_WATCHED', 'RECOMMENDATIONS_MIN_CO_OCCURRENCE',
            'RECOMMENDATIONS_MAX_SECTIONS', 'RECOMMENDATIONS_ITEMS_PER_SECTION',
            'RECOMMENDATIONS_TRENDING_LIMIT', 'RECOMMENDATIONS_GENRE_LOOKUP_LIMIT'
        ]

        # 🐛 CORREÇÃO: XP_PER_MINUTE_WATCHED precisa de aceitar valores decimais
        # (ex: 0.1), mas estava dentro de 'numeric_fields', que força int(value)
        # e truncava qualquer casa decimal para 0. Tratado à parte, com float().
        float_fields = ['XP_PER_MINUTE_WATCHED', 'REFERRAL_REWARD_CREDIT', 'PRORATION_MIN_CHARGE', 'GATES2B_MIN_AMOUNT', 'MERCADOPAGO_MIN_AMOUNT',
                        # A pausa do envio em massa é sub-segundo (0.2): como int
                        # seria truncada para 0 e o campo perderia o sentido.
                        'BULK_SEND_INTERVAL_SECONDS']

        if 'SCREEN_PRICES' in new_data:
            config_to_update['SCREEN_PRICES'] = new_data['SCREEN_PRICES']
            
        for field in fields_to_update:
            if field in new_data and field not in xp_changes and field not in achievement_changes:
                value = new_data[field]
                
                if (field in ('TELEGRAM_ENABLED', 'WHATSAPP_ENABLED', 'AUTO_BOT_ENABLED', 'WHATSAPP_AUTO_ENABLED')
                        and not isinstance(value, bool)):
                    return jsonify(success=False, message=_('Selecione uma opção válida para o canal e o autoatendimento.')), 400

                # Ignora as chaves escondidas pela interface
                if isinstance(value, dict) and "is_set" in value:
                    continue

                if field == 'TELEGRAM_BOT_TOKEN' and isinstance(value, str):
                    value = value.strip()
                if field in ('AUTO_BOT_DURATION', 'WHATSAPP_AUTO_DURATION') and not str(value).strip().isdecimal():
                    return jsonify(success=False, message=_('Informe a duração do teste em minutos inteiros.')), 400
                if field in ('AUTO_BOT_VALIDITY', 'WHATSAPP_AUTO_VALIDITY') and not str(value).strip().isdecimal():
                    return jsonify(success=False, message=_('Informe a validade do convite em minutos inteiros, ou 0 para não expirar.')), 400
                if field in ('AUTO_BOT_SCREENS', 'WHATSAPP_AUTO_SCREENS') and str(value).strip() not in ('0', '1', '2', '3', '4', '5', '6'):
                    return jsonify(success=False, message=_('Informe um número inteiro de 0 a 6 para as telas simultâneas.')), 400
                if field in numeric_fields or field in float_fields:
                    try:
                        config_to_update[field] = settings_validation.number(field, value, integer=field in numeric_fields)
                    except ValueError:
                        return jsonify(success=False, message=_("Confira o valor de %(field)s.", field=field)), 400
                elif field == 'ONLINE_MEDIA_SOURCES_TO_DISABLE':
                    # Lista de chaves da Plex: filtrada no servidor para que uma
                    # interface adulterada não consiga guardar lixo no config.json.
                    from ...services.media_server.plex.online_media import sanitize_source_keys
                    config_to_update[field] = sanitize_source_keys(value)
                elif field == 'SCREEN_LIMIT_TERMINATION_STRATEGY':
                    # Defesa extra: só aceita os dois valores válidos, mesmo que a UI já restrinja isso.
                    config_to_update[field] = value if value in ('oldest', 'newest') else old_config.get(field, 'oldest')
                elif isinstance(value, bool): 
                    config_to_update[field] = value
                else: 
                    config_to_update[field] = value
                    
        if new_data.get('plex_token') and new_data.get('plex_url'):
            config_to_update['PLEX_TOKEN'] = new_data['plex_token']
            config_to_update['PLEX_URL'] = new_data['plex_url']
            
        from ...services.telegram_autoatendimento import validar
        from ...services.whatsapp_autoatendimento import validar as validar_whatsapp
        desativar_autoatendimento_sem_agente(config_to_update)
        erro_bot = validar(config_to_update) or validar_whatsapp(config_to_update)
        if erro_bot:
            return jsonify(success=False, message=erro_bot), 400
        if BOLETIM_PADRAO.keys() & new_data.keys():
            from ...services.boletim_envio import validar as validar_boletim
            erro = validar_boletim(config_to_update)
            if erro:
                return jsonify(success=False, message=erro), 400
            if new_data.get('WEEKLY_LIBRARIES'):
                from ...services.boletim import bibliotecas_disponiveis
                try:
                    opcoes = bibliotecas_disponiveis(config_to_update)
                except Exception as erro:
                    LogBoletim('bibliotecas').warning("Falha ao validar bibliotecas (%s).", motivo(erro))
                    return jsonify(success=False, message=_('Falha ao validar as bibliotecas.')), 503
                if not set(config_to_update['WEEKLY_LIBRARIES'].split()).issubset(opcoes):
                    return jsonify(success=False, message=_('Atualize a seleção de bibliotecas do boletim.')), 400
        if not save_app_config(config_to_update):
            return jsonify(success=False, message=_("Não foi possível salvar as configurações.")), 500
        
        # Atualiza a configuração global da App
        app = current_app._get_current_object()
        app.config.update(config_to_update)

        # ⚡ RECARGA SELETIVA: antes, QUALQUER gravação de configurações (mesmo
        # alterar apenas o texto de uma mensagem do Telegram) reconectava ao Plex,
        # reinicializava todos os clientes de pagamento, chamava a API da Efí para
        # reconfigurar o webhook e deitava fora todas as caches — até 3 chamadas de
        # rede externas e a perda de todo o trabalho de cache já feito.
        # Agora só recarregamos os serviços cujas credenciais realmente mudaram.
        def _changed(*keys):
            return any(old_config.get(k) != config_to_update.get(k) for k in keys)

        if (_changed('ACHIEVEMENT_SYNC_MINUTES') and _ext.scheduler and _ext.scheduler.running
                and _ext.scheduler.get_job('sync_achievements_job')):
            minutes = config_to_update['ACHIEVEMENT_SYNC_MINUTES']
            _ext.scheduler.reschedule_job('sync_achievements_job', trigger='interval', minutes=minutes)
            _ext.scheduler.modify_job('sync_achievements_job', misfire_grace_time=minutes * 60)
        if _changed(*xp_changes, *achievement_changes):
            from ...services.xp.ledger import invalidate
            invalidate()
        if _changed('LOG_LEVEL'):
            apply_log_level(app, config_to_update['LOG_LEVEL'])

        plex_changed = _changed('PLEX_URL', 'PLEX_TOKEN')
        jellyfin_changed = _changed('JELLYFIN_URL', 'JELLYFIN_API_KEY', 'MEDIA_SERVER_TYPE')
        efi_changed = _changed(
            'EFI_CLIENT_ID', 'EFI_CLIENT_SECRET', 'EFI_CERTIFICATE', 'EFI_SANDBOX',
            'EFI_PIX_KEY', 'EFI_ENABLED', 'EFI_USE_MTLS', 'EFI_WEBHOOK_HMAC_SECRET',
            'APP_BASE_URL'
        )
        tautulli_changed = _changed('TAUTULLI_URL', 'TAUTULLI_API_KEY')
        mp_changed = _changed('MERCADOPAGO_ACCESS_TOKEN', 'MERCADOPAGO_ENABLED', 'MERCADOPAGO_WEBHOOK_SECRET',
                              'MERCADOPAGO_MIN_AMOUNT', 'APP_BASE_URL')
        overseerr_changed = _changed('OVERSEERR_URL', 'OVERSEERR_API_KEY', 'OVERSEERR_ENABLED')
        # 🐛 A Gates2b tinha sido esquecida na recarga seletiva: as credenciais
        # em memória nunca eram atualizadas ao gravar as configurações.
        gates2b_changed = _changed('GATES2B_ENABLED', 'GATES2B_AUTH_TOKEN', 'GATES2B_MIN_AMOUNT', 'APP_BASE_URL')

        # Trocar de servidor de média, ou mudar as credenciais do Jellyfin, tem
        # de reconectar — senão o painel continua a falar com o servidor antigo
        # até ao próximo reinício.
        if jellyfin_changed and media_server.SERVER_TYPE == 'jellyfin':
            media_server.reload_connections()

        if efi_changed:
            efi_manager.reload_credentials()
        if mp_changed:
            mercado_pago_manager.reload_credentials()
        if gates2b_changed:
            gates2b_manager.reload_credentials()
        if tautulli_changed:
            stats_manager.reload_credentials()
        elif _changed(
            'RECOMMENDATIONS_ENABLED', 'RECOMMENDATIONS_HISTORY_DAYS', 'RECOMMENDATIONS_MIN_PERCENT_WATCHED',
            'RECOMMENDATIONS_MIN_CO_OCCURRENCE', 'RECOMMENDATIONS_MAX_SECTIONS', 'RECOMMENDATIONS_ITEMS_PER_SECTION',
            'RECOMMENDATIONS_TRENDING_LIMIT', 'RECOMMENDATIONS_RESPECT_PRIVACY', 'RECOMMENDATIONS_GENRE_LOOKUP_LIMIT'
        ):
            # Afinar o motor de recomendações tem de dar efeito imediato; caso
            # contrário o administrador testa e não vê nada mudar durante 30 min.
            stats_manager.invalidate_recommendations_cache()

        if overseerr_changed:
            if hasattr(overseerr_manager, 'reload_credentials'):
                overseerr_manager.reload_credentials()
            elif hasattr(overseerr_manager, 'reload_config'):
                overseerr_manager.reload_config()

        # As notificações push: a mudança do interruptor tem de chegar ao
        # gestor, e ligá-las pela primeira vez é o momento em que o par de
        # chaves VAPID nasce. Sem isto, a interface mostrava o botão "Ativar
        # notificações" sem chave nenhuma para dar ao navegador.
        if _changed('PUSH_ENABLED', 'PUSH_VAPID_SUBJECT',
                    'PUSH_ADMIN_PAYMENTS', 'PUSH_ADMIN_MEDIA_REQUESTS',
                    'PUSH_ADMIN_INVITES'):
            if config_to_update.get('PUSH_ENABLED'):
                push_manager.garantir_chaves()
            push_manager.reload_credentials()

        # A configuração do webhook na Efí é uma chamada de rede à API deles:
        # só faz sentido quando algo relevante para o webhook mudou.
        if efi_changed and config_to_update.get("EFI_ENABLED"):
            efi_manager.configure_webhook()

        failed_jobs = _aplicar_horarios(config_to_update, old_config)

        # 🛡️ A gravação das Configurações reescreve preços, URLs e credenciais
        # dos gateways, e até aqui não deixava rasto nenhum: nem no log, nem em
        # lado nenhum. Quem perguntasse, meses depois, "desde quando é que o
        # plano de 2 telas custa 35?" não tinha onde ir ver.
        #
        # Só o que MUDOU é registado — repetir o config inteiro a cada gravação
        # tornava a auditoria ilegível — e o valor de uma credencial nunca entra,
        # fica só a marca de que mudou (ver `audit.diferenca`).
        mudancas = audit.diferenca(old_config, config_to_update)
        if mudancas:
            audit.registar(
                'definicoes.gravar',
                alvo_tipo='config',
                detalhes={'campos': mudancas},
            )

        # Só reconecta ao Plex (2 chamadas de rede + perda das caches de utilizadores
        # e bibliotecas) quando o URL ou o Token mudaram de facto.
        if plex_changed:
            success, message = media_server.reload_connections()
        else:
            success, message = True, _("Configurações salvas com sucesso.")

        if failed_jobs and success:
            return jsonify(success=True, warning=True, message=_(
                "Configurações salvas. Algumas tarefas não foram atualizadas. Confira os logs do sistema."))
        return jsonify({"success": success, "message": message})

    # --- GET SETTINGS (Com Ocultação de Chaves Sensíveis) ---
    config_to_send = load_or_create_config()

    sensitive_keys = [
        'SECRET_KEY', 'PLEX_TOKEN', 'WEBHOOK_AUTHORIZATION_HEADER', 'DISCORD_WEBHOOK_URL',
        'WEBHOOK_URL', 'EFI_WEBHOOK_HMAC_SECRET',
        'TELEGRAM_BOT_TOKEN', 'TAUTULLI_API_KEY', 'EFI_CLIENT_SECRET',
        # 🛡️ A chave da API do Jellyfin é uma credencial de administrador do
        # servidor de média — dá acesso a tudo lá dentro. Era a única que
        # descia em claro para o navegador na resposta das definições.
        'JELLYFIN_API_KEY',
        'MERCADOPAGO_ACCESS_TOKEN', 'MERCADOPAGO_WEBHOOK_SECRET', 'GATES2B_AUTH_TOKEN', 'OVERSEERR_API_KEY',
        # A chave da API de WhatsApp é uma credencial: nunca deve viajar em claro
        # para o navegador, tal como as restantes.
        'WHATSAPP_API_KEY', 'WHATSAPP_WEBHOOK_SECRET',
        # 🛡️ A chave PRIVADA do VAPID assina cada notificação em nome deste
        # painel. Quem a tiver consegue entregar notificações que os aparelhos
        # aceitam como sendo daqui.
        'PUSH_VAPID_PRIVATE_KEY',
        # Quem o tiver, mais a tabela `api_keys`, pode testar chaves
        # offline — que é precisamente o que ele existe para impedir.
        'API_KEYS_PEPPER',
    ]

    for key in sensitive_keys:
        if key in config_to_send and config_to_send[key]:
            config_to_send[key] = {
                "is_set": True,
                "length": len(config_to_send[key])
            }
        else:
            if key in config_to_send:
                config_to_send[key] = { "is_set": False, "length": 0 }

    config_to_send.pop('SECRET_KEY', None)
    config_to_send.pop('XP_MISSION_HISTORY', None)

    # 🪜 Editor de níveis: se o administrador ainda não personalizou nada, a chave
    # 'XP_LEVEL_TABLE' está vazia (o que significa "usar a tabela padrão do código").
    # Enviamos aqui a tabela EFETIVA para que o editor na interface já apareça
    # preenchido com os níveis padrão, prontos a editar, em vez de vazio.
    from ...services.tautulli.stats_handler import normalize_level_table
    config_to_send['XP_LEVEL_TABLE'] = normalize_level_table(config_to_send.get('XP_LEVEL_TABLE'))

    from ...services.tautulli.stats_handler import get_default_level_table, extended_levels
    config_to_send['XP_SEASON_LEVEL_TABLE'] = normalize_level_table(
        config_to_send.get('XP_SEASON_LEVEL_TABLE') or config_to_send['XP_LEVEL_TABLE'])
    config_to_send['xp_presets'] = [get_default_level_table(), extended_levels()]
    return jsonify(config_to_send)

# ==========================================
# SETUP E DIAGNÓSTICO (TESTES)
# ==========================================

@system_api_bp.route('/status')
@limiter.exempt
def estado_do_processo():
    """Diz quem está a responder: que arranque, e que servidor de média.

    É a rota que o navegador consulta enquanto espera por um reinício — o do
    assistente ao trocar de servidor, e o de um restauro de backup. Ela é
    pedida de segundo a segundo durante esse tempo, e por isso está fora do
    limitador: o que a protege é não haver aqui nada a proteger.

    🔒 Não devolve nada que não esteja já à vista de quem abre o painel: a marca
    do arranque é um número aleatório sem significado fora desta espera, e a
    marca do servidor de média é o que a própria página de login mostra a quem
    chega ("Entrar com o Plex", o formulário do Jellyfin). Não pode exigir
    sessão: quem faz a pergunta está precisamente no momento em que o painel
    não responde.
    """
    return jsonify({
        "success": True,
        "boot_id": _marca_de_arranque(),
        "media_server_type": getattr(_ext.media_server, 'SERVER_TYPE', None),
    })


@system_api_bp.route('/about')
@login_required
@admin_required
def sobre_o_painel():
    """O que a aba "Sobre" mostra sem depender de ninguém: versão e fuso.

    ⚠️ **O fuso é o do AGENDADOR, e é essa a pergunta que interessa.** As
    tarefas datadas (fim de teste, vencimento, hora universal de expiração) são
    marcadas nele, e uma data escrita às 23:59 no Brasil já apareceu gravada
    para as 20:59 por causa de um contentor sem `TZ` — a falha era muda, e
    perceber que o painel corria em UTC exigia entrar no contentor. Aqui está
    dito, com a hora que ele tem neste momento ao lado.

    A release mais recente NÃO vem por aqui: ela depende do GitHub e é um
    pedido de rede. A aba abre com isto, que é instantâneo, e vai buscar a
    outra à parte — assim uma rede fechada não deixa a aba em branco.
    """
    from ...versao import REPOSITORIO, URL_DAS_RELEASES, VERSAO

    nome_do_fuso = _get_safe_timezone()
    try:
        agora = datetime.now(pytz.timezone(nome_do_fuso))
    except Exception:
        # Um nome que o pytz não conheça não pode derrubar a aba inteira: o
        # que se perde é a hora de exemplo, não a versão nem o diagnóstico.
        nome_do_fuso, agora = 'UTC', datetime.now(pytz.UTC)

    return jsonify({
        "success": True,
        "versao": VERSAO,
        "repositorio": REPOSITORIO,
        "url_das_releases": URL_DAS_RELEASES,
        "fuso": {
            "nome": nome_do_fuso,
            # De onde ele veio. `TZ` é o que o docker-compose força; sem ela, o
            # painel lê o do sistema — e são coisas diferentes de corrigir.
            "origem": 'TZ' if os.environ.get('TZ') else 'sistema',
            "tz_ambiente": os.environ.get('TZ') or "",
            "deslocamento": agora.strftime('%z'),
            # Já formatada, e de propósito: o que isto responde é "que horas
            # são PARA O PAINEL". Mandar um instante fazia o navegador
            # convertê-lo para o fuso de quem olha, que é exatamente a
            # diferença que esta linha existe para mostrar.
            "agora": agora.strftime('%d/%m/%Y %H:%M:%S'),
        },
    })


@system_api_bp.route('/latest-release')
@login_required
@admin_required
def ultima_release_publicada():
    """A última release do GitHub, para dizer se há atualização.

    ⚠️ **Responde 200 mesmo quando não consegue saber.** Não conseguir falar
    com o GitHub não é um erro do painel — há instalações sem rede de saída —,
    e um 500 aqui pintava a aba de vermelho por causa de uma informação que é
    um extra. Quem chama recebe `disponivel: false` e diz "não foi possível
    verificar", que é diferente de "está atualizado".
    """
    from ...services import atualizacoes
    from ...versao import VERSAO, ha_atualizacao

    release = atualizacoes.ultima_release(
        forcar=request.args.get('forcar', type=str) in ('1', 'true', 'sim'))

    if not release:
        return jsonify({"success": True, "disponivel": False, "versao_instalada": VERSAO})

    return jsonify({
        "success": True,
        "disponivel": True,
        "versao_instalada": VERSAO,
        "versao": release["versao"],
        "etiqueta": release["etiqueta"],
        "nome": release["nome"],
        "url": release["url"],
        "publicada_em": release["publicada_em"],
        # Quem decide é o SERVIDOR: a comparação é por números e não por texto
        # (`22.10` é posterior a `22.3`, e em ordem alfabética não seria), e
        # repeti-la no JavaScript era ter duas ideias de qual versão é a nova.
        "ha_atualizacao": ha_atualizacao(VERSAO, release["versao"]),
    })


@system_api_bp.route('/setup/servers')
def get_plex_servers():
    token = session.get('plex_token')
    if not token:
        return jsonify({"success": False, "message": _("Token do Plex não encontrado. Autentique-se novamente.")}), 401
    try:
        account = MyPlexAccount(token=token)
        resources = account.resources()
        servers = []
        for r in resources:
            if r.product == 'Plex Media Server' and r.owned:
                server_connections = []
                processed_uris = set()

                for c in r.connections:
                    if c.uri not in processed_uris:
                        server_connections.append({"uri": c.uri, "local": c.local})
                        processed_uris.add(c.uri)

                    http_uri = f"http://{c.address}:{c.port}"
                    if http_uri not in processed_uris:
                        server_connections.append({"uri": http_uri, "local": c.local})
                        processed_uris.add(http_uri)

                if server_connections:
                    servers.append({
                        "name": r.name,
                        "connections": server_connections
                    })

        if not servers:
            return jsonify({"success": True, "servers": [], "message": _("Nenhum servidor encontrado na sua conta Plex.")})

        return jsonify({"success": True, "servers": servers, "token": token, "username": account.username})
    except Exception as e:
        logger.error(f"Erro ao buscar servidores Plex: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível buscar os servidores Plex.")}), 500

@system_api_bp.route('/setup/restore-backup', methods=['POST'])
@limiter.limit("5 per hour")
def setup_restore_backup():
    """
    Restaura um backup durante a configuração inicial (antes de existir qualquer
    administrador autenticado). É o caminho de recuperação para quem reinstalou
    o painel e quer recuperar tudo de uma vez.

    🔒 SEGURANÇA: esta rota não pode exigir login (ainda não há utilizadores), por
    isso está protegida de outra forma: só funciona enquanto o sistema NÃO estiver
    configurado. Depois da configuração inicial concluída, devolve 403 — a partir
    daí o restauro só é possível pela área de administração autenticada
    (/api/system/backup/restore). Sem isto, qualquer pessoa na rede poderia
    sobrescrever uma instalação em produção enviando um ficheiro .zip.
    Há ainda um rate limit para travar tentativas repetidas.
    """
    import threading
    import signal

    if is_configured():
        logger.warning("Tentativa de usar o restauro de backup do setup com o sistema já configurado. Pedido negado.")
        return jsonify({
            "success": False,
            "message": _("O sistema já está configurado. Use a área de administração para restaurar um backup.")
        }), 403

    if 'file' not in request.files:
        return jsonify({"success": False, "message": _("Nenhum arquivo enviado.")}), 400

    uploaded_file = request.files['file']
    if not uploaded_file or not uploaded_file.filename:
        return jsonify({"success": False, "message": _("Nenhum arquivo selecionado.")}), 400

    try:
        # Registado ANTES: um restauro substitui a base de dados por baixo da
        # aplicação, e a linha escrita depois iria parar à base de dados NOVA —
        # que é a do backup, e não sabe nada disto. Assim fica registado na que
        # está a ser substituída, que é onde a pergunta "quem trocou isto?" se
        # faz. (A do backup guarda o restauro ANTERIOR, pela mesma razão.)
        audit.registar(
            'backup.restaurar',
            alvo_tipo='backup',
            alvo_id=getattr(uploaded_file, 'filename', None),
        )
        _restaurar_backup(uploaded_file.stream)
    except ValueError:
        # Validação falhou (ZIP inválido / config.json corrompido) — nada foi alterado.
        return jsonify({"success": False, "message": _("Backup inválido ou incompatível com esta versão do painel.")}), 400
    except Exception as e:
        logger.error(f"Erro crítico ao restaurar backup durante o setup: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Falha ao restaurar o backup.")}), 500

    _agendar_reinicio("RESTAURO DE BACKUP concluído a partir do assistente de configuração.")

    return jsonify({
        "success": True,
        "restarting": True,
        "boot_id": _marca_de_arranque(),
        "message": _("Backup restaurado com sucesso! A aplicação será reiniciada — aguarde e recarregue a página.")
    })


def _restaurar_backup(ficheiro):
    """Restaura um ZIP com o painel já calado.

    🐛 O restauro TROCA os ficheiros `.db` por baixo da aplicação. Com o
    agendador ainda a correr, ele relia o jobstore restaurado, encontrava lá as
    tarefas com a hora de execução no PASSADO — a do momento em que o backup
    foi feito — e tentava submetê-las todas de uma vez, em cima do reinício que
    o próprio restauro agenda. O resultado era um `cannot schedule new futures
    after shutdown` por tarefa, logo a seguir a um restauro BEM-SUCEDIDO.

    Parar primeiro também protege o outro lado: ninguém fica a escrever na base
    de dados antiga enquanto ela é substituída.
    """
    from ... import parar_servicos_de_fundo

    parar_servicos_de_fundo()
    _ext.backup_manager.restore_from_zip(ficheiro)

    # As ligações abertas apontam para o ficheiro que acabou de ser
    # substituído: sem isto, o que resta deste processo continuaria a ler e a
    # escrever no ficheiro antigo (que já nem tem nome).
    try:
        _ext.db.session.remove()
        _ext.db.engine.dispose()
    except Exception as e:
        logger.debug(f"Aviso ao fechar as ligações à base de dados: {e}")


def _agendar_reinicio(motivo: str):
    """Pede ao processo que termine, para o supervisor o voltar a levantar.

    O Docker (ou o systemd) reinicia o serviço; o atraso dá tempo à resposta
    HTTP de chegar ao navegador antes de o processo morrer. Estava copiado em
    três sítios — o restauro de backup no assistente, o restauro nas
    definições e a troca de servidor de média.

    ⚠️ **Calar os serviços de fundo faz parte de mandar terminar.** Sob gunicorn,
    o SIGTERM que enviamos a nós próprios NÃO chega ao `shutdown_scheduler` do
    painel: o worker instala os handlers dele por cima dos nossos depois do
    `fork`, e o que corre é o encerramento gracioso do gunicorn. Tudo o que
    ficasse em voo — o agendador, o listener de eventos, a varredura periódica
    do Flask-Limiter — só era desmontado no desmonte do interpretador, que é
    precisamente onde um `threading.Timer` sob gevent acorda com o
    `threading._active` já desfeito e deixa um `KeyError` no log logo a seguir a
    uma instalação BEM-SUCEDIDA. Fazê-lo aqui, com o processo ainda de pé, é
    determinístico.

    O restauro de backup já chamava o mesmo (por outra razão: não deixar
    ninguém a escrever na base de dados que está a ser substituída) — e é
    idempotente, por isso continuar a chamá-lo lá não custa nada.
    """
    logger.warning(f"⚠️ {motivo} A aplicação vai reiniciar...")

    def _reinicio_adiado():
        import time as _time
        _time.sleep(2)

        from ... import parar_servicos_de_fundo
        parar_servicos_de_fundo()

        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=_reinicio_adiado, daemon=True).start()


def _marca_de_arranque() -> str:
    """A marca deste processo, para quem está à espera do reinício.

    Quem pede o reinício leva-a na resposta e fica a perguntar por ela até
    mudar: enquanto for a mesma, quem responde é o processo ANTIGO, que ainda
    não morreu — e recarregar aí é voltar ao painel que se acabou de trocar.
    """
    return str(current_app.config.get('BOOT_ID', ''))


def _concluir_com_reinicio(config, backend):
    """Fecha a instalação quando o TIPO de servidor mudou.

    A sessão de administrador é criada aqui e sobrevive ao reinício (vive num
    cookie), por isso o administrador volta já autenticado. Os serviços de fundo
    não são arrancados neste processo: quem os arranca é o `create_app()` do
    processo novo, que já vem com o backend certo.
    """
    conta = backend.get_owner_account()
    if conta is not None and str(config.get('ADMIN_USER_ID', '') or '') != str(conta.id):
        config['ADMIN_USER_ID'] = str(conta.id)
        save_app_config(config)

    _agendar_reinicio(
        f"O tipo de servidor de média mudou para '{backend.SERVER_TYPE}', e todo o painel "
        "tem de passar a falar com o servidor novo."
    )

    if conta is not None:
        from ..auth import _login_user_session
        resposta = _login_user_session(conta, 'admin', 'main.index')
        corpo = resposta.get_json()
        corpo['restarting'] = True
        corpo['boot_id'] = _marca_de_arranque()
        corpo['message'] = _("Configuração salva. A aplicação vai reiniciar — aguarde alguns segundos e recarregue a página.")
        return jsonify(corpo)

    return jsonify({
        "success": True, "restarting": True,
        "boot_id": _marca_de_arranque(),
        "redirect_url": url_for('main.index', _external=False),
        "message": _("Configuração salva. A aplicação vai reiniciar — aguarde alguns segundos e recarregue a página."),
    })


@system_api_bp.route('/setup/save', methods=['POST'])
@limiter.limit("10 per hour")
def save_setup():
    """
    Grava a configuração do assistente de instalação e autentica o administrador.

    🔒 SEGURANÇA: esta rota não pode exigir login, porque durante a instalação
    inicial ainda não existe administrador nenhum — e por isso está também isenta
    do redirecionamento para o assistente (ver `exempt_from_setup` em __init__.py).
    Faltava-lhe, no entanto, a segunda metade dessa proteção (a que a rota irmã
    `/setup/restore-backup` já tinha): recusar o acesso DEPOIS de o sistema estar
    configurado. Sem isso, num painel já em produção qualquer visitante anónimo
    podia enviar um POST para aqui e, de uma só vez, reescrever o config.json
    (incluindo ADMIN_USER, PLEX_URL e PLEX_TOKEN) e receber de volta uma sessão de
    administrador — ver o `login_user()` no fim desta função. A partir daqui, com o
    sistema configurado, só um administrador autenticado pode reconfigurar.
    """
    if is_configured() and not (current_user.is_authenticated and current_user.is_admin()):
        logger.warning(
            "Tentativa de reconfiguração bloqueada: /setup/save foi chamado num sistema "
            "já configurado sem sessão de administrador."
        )
        return jsonify({
            "success": False,
            "message": _("O sistema já está configurado. Apenas um administrador autenticado pode reconfigurá-lo.")
        }), 403

    # 🛡️ Um corpo que não seja um objeto JSON rebentava com AttributeError (erro 500
    # e uma página de erro HTML no meio do assistente). Agora é recusado com uma
    # mensagem clara.
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": _("Pedido inválido: era esperado um corpo JSON.")}), 400

    config = load_or_create_config()
    previous_admin = str(config.get('ADMIN_USER', '') or '').strip().lower()

    # ✅ VALIDAÇÃO PRÉVIA: sem estes três campos não há instalação possível. Antes,
    # um pedido incompleto era gravado à mesma no config.json (com IS_CONFIGURED a
    # True) e só depois falhava na ligação ao Plex, deixando o ficheiro sujo com
    # valores vazios ou nulos.
    from ...services.media_server import resolve_media_server_type

    tipo_servidor = resolve_media_server_type(data.get('media_server_type'))
    data['media_server_type'] = tipo_servidor

    if tipo_servidor == 'jellyfin':
        obrigatorios = {
            'jellyfin_url': _("URL do Jellyfin"),
            'jellyfin_api_key': _("Chave de API do Jellyfin"),
            'admin_user': _("Conta do administrador"),
        }
    else:
        obrigatorios = {
            'plex_url': _("Servidor Plex"),
            'plex_token': _("Token do Plex"),
            'admin_user': _("Conta do administrador"),
        }
    em_falta = [
        rotulo for campo, rotulo in obrigatorios.items()
        if not str(data.get(campo) or '').strip()
    ]
    if em_falta:
        return jsonify({
            "success": False,
            "message": _(
                "Faltam dados obrigatórios: %(campos)s. Volte atrás e conclua a conexão "
                "ao servidor e a escolha da conta de administrador.",
                campos=", ".join(em_falta)
            )
        }), 400

    # 🔑 Credenciais opcionais que o assistente envia SEMPRE, mesmo em branco. Numa
    # reconfiguração (/setup?force=true) os campos aparecem vazios porque o
    # assistente nunca mostra segredos guardados — gravá-los tal e qual apagava as
    # chaves do Tautulli e do Seerr de uma instalação a funcionar. Um valor em
    # branco passa a significar "manter o que já existe"; para limpar de facto uma
    # chave usa-se a página de Configurações.
    credenciais_preservadas = ('TAUTULLI_API_KEY', 'OVERSEERR_API_KEY')

    normalized_data = {}
    for key, value in data.items():
        upper_key = key.upper()
        if upper_key.endswith('_ID') or upper_key == 'DAYS_TO_REMOVE_BLOCKED_USER' or upper_key == 'DAYS_TO_NOTIFY_EXPIRATION':
            try: value = int(value)
            except (ValueError, TypeError): value = 0
        if upper_key in credenciais_preservadas and not str(value or '').strip() and config.get(upper_key):
            logger.info(f"Assistente de instalação: '{upper_key}' veio vazio — a chave já guardada foi mantida.")
            continue
        normalized_data[upper_key] = value
    config.update(normalized_data)
    config['IS_CONFIGURED'] = True

    # Se o administrador passou a ser outra conta Plex, o ADMIN_USER_ID gravado
    # aponta para a pessoa ERRADA (é o ID do administrador anterior). Limpamo-lo
    # para que seja repreenchido no primeiro login do novo administrador — ver
    # auth.check_plex_pin. Sem isto, tarefas automáticas continuariam a tratar o
    # antigo dono como administrador.
    new_admin = str(config.get('ADMIN_USER', '') or '').strip().lower()
    if new_admin != previous_admin:
        config['ADMIN_USER_ID'] = ''

    save_app_config(config)
    
    stats_manager.reload_credentials()
    efi_manager.reload_credentials() 
    
    if hasattr(overseerr_manager, 'reload_credentials'):
        overseerr_manager.reload_credentials()
    elif hasattr(overseerr_manager, 'reload_config'):
        overseerr_manager.reload_config()

    if config.get("EFI_ENABLED"):
        efi_manager.configure_webhook()

    # ⚠️ O backend do servidor de média é escolhido no arranque, e os blueprints
    # guardam a referência POR VALOR (`from ..extensions import media_server`).
    # Trocar o objeto em memória deixaria metade do painel a falar com o servidor
    # antigo, por isso uma mudança de tipo obriga a reiniciar — como no restauro
    # de backup. A ligação é validada ANTES, com um backend temporário, para não
    # reiniciar para uma configuração que não funciona.
    trocou_de_servidor = tipo_servidor != media_server.SERVER_TYPE

    if trocou_de_servidor:
        from ...services.media_server import create_media_server

        temporario = create_media_server(
            tipo_servidor,
            data_manager=data_manager, stats_manager=stats_manager,
            notifier_manager=notifier_manager, requests_manager=overseerr_manager,
        )
        success, message = temporario.reload_connections()
    else:
        success, message = media_server.reload_connections()

    if not success:
        config['IS_CONFIGURED'] = False
        save_app_config(config)
        return jsonify({"success": False, "message": _("Configuração salva, mas falha ao conectar: %(message)s", message=message)})

    if trocou_de_servidor:
        return _concluir_com_reinicio(config, temporario)

    account = media_server.get_owner_account()

    # 🛡️ Regista já o ID Plex do administrador (imutável), em vez de esperar pelo
    # seu próximo login. Sem ele, o 'removal_job' e a revalidação da sessão de
    # administrador ficam dependentes apenas do username — que o Plex permite
    # trocar — durante os 30 dias em que a sessão criada aqui é válida.
    if account is not None:
        try:
            if str(config.get('ADMIN_USER_ID', '') or '') != str(account.id):
                config['ADMIN_USER_ID'] = str(account.id)
                save_app_config(config)
                logger.info(f"ID do administrador ({account.id}) registado durante a instalação.")
        except Exception as e:
            logger.warning(f"Não foi possível registar o ADMIN_USER_ID durante a instalação: {e}")

    # 🚀 ARRANQUE DOS SERVIÇOS DE FUNDO: numa instalação nova o agendador nunca
    # tinha sido iniciado (o `create_app()` corre com a aplicação ainda por
    # configurar). Sem esta chamada o administrador era levado para um painel sem
    # nenhuma automação a correr — controlo de telas, avisos de vencimento,
    # remoções, limpezas e backups só arrancariam no reinício seguinte.
    from ... import start_background_services
    if start_background_services(current_app._get_current_object()):
        logger.info("Serviços de fundo iniciados no fim do assistente de instalação.")
    else:
        logger.warning(
            "O assistente concluiu, mas o agendador não arrancou neste processo. "
            "Se as tarefas automáticas não funcionarem, reinicie a aplicação."
        )

    # 🔒 A sessão é criada pelo MESMO caminho do login normal: renovação da sessão
    # (anti-fixação), sessão permanente com 'remember me' e — sobretudo — o ID
    # NUMÉRICO da conta Plex como identificador. Antes gravava-se aqui o username
    # em 'id'; numa reconfiguração (/setup?force=true), em que o ADMIN_USER_ID já
    # está preenchido, a revalidação por ID falhava logo no pedido seguinte e o
    # administrador era atirado de volta para o ecrã de login — mesmo tendo
    # acabado de concluir o assistente com sucesso.
    if account is not None:
        from ..auth import _login_user_session
        return _login_user_session(account, 'admin', 'main.index')

    # Sem conta Plex disponível (cenário improvável), mantemos o caminho antigo
    # para não bloquear a instalação.
    logger.warning("Conta Plex indisponível após a ligação; a sessão de administrador usa o username.")
    user_details = {
        'id': config.get('ADMIN_USER'), 'username': config.get('ADMIN_USER'),
        'email': None, 'thumb': None, 'role': 'admin'
    }
    user = User(**user_details)
    login_user(user, remember=True)
    session.permanent = True
    session['user_details'] = user_details
    session.pop('plex_token', None)
    session.pop('plex_username', None)
    return jsonify({"success": True, "redirect_url": url_for('main.index')})

@system_api_bp.route('/test/tautulli-connection', methods=['POST'])
def test_tautulli_connection():
    if is_configured() and not (current_user.is_authenticated and current_user.is_admin()):
        return jsonify({'success': False, 'message': _('Acesso não autorizado.')}), 403

    config = load_or_create_config()
    data = request.get_json()
    url = data.get('url')
    api_key = data.get('api_key')

    if not url:
        return jsonify({'success': False, 'message': _('URL é obrigatória.')}), 400

    is_placeholder = all(char == '*' for char in api_key) if api_key else False
    if is_placeholder:
        api_key = config.get('TAUTULLI_API_KEY')
        logger.info("Chave de API do Tautulli recebida como placeholder. A usar a chave guardada na configuração para o teste.")

    if not api_key:
        return jsonify({'success': False, 'message': _('Chave da API é obrigatória.')}), 400

    return jsonify(stats_manager.test_connection(url, api_key))


@system_api_bp.post('/test/tautulli-diagnostics')
@login_required
@admin_required
@limiter.limit('5 per minute', override_defaults=False)
def tautulli_diagnostics():
    from ...services.tautulli.diagnostics import diagnose
    if not request.is_json or request.headers.get('Sec-Fetch-Site') == 'cross-site':
        return jsonify(message=_('Acesso negado.')), 403
    data = request.get_json()
    if not isinstance(data, dict):
        return jsonify(message=_('URL é obrigatória.')), 400
    url, key = data.get('url'), data.get('api_key')
    if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
        return jsonify(message=_('URL é obrigatória.')), 400
    if isinstance(key, str) and key and not key.strip('*'):
        config = load_or_create_config()
        key = config.get('TAUTULLI_API_KEY') if url.rstrip('/') == config.get('TAUTULLI_URL', '').rstrip('/') else None
    if not isinstance(key, str) or not key:
        return jsonify(message=_('Chave da API é obrigatória.')), 400
    plex = getattr(stats_manager.api_client, 'servidor', None)
    return jsonify(results=diagnose(url, key, plex))


def _credencial_com_placeholder(recebida, chave_guardada):
    """Devolve a credencial a usar no teste.

    A interface nunca mostra segredos guardados: envia asteriscos. Quando é
    isso que chega, testa-se com a chave que já está na configuração — senão o
    botão "Testar" falhava sempre numa instalação a funcionar.
    """
    if recebida and all(c == '*' for c in recebida):
        return chave_guardada
    return recebida


@system_api_bp.route('/test/jellyfin-connection', methods=['POST'])
def test_jellyfin_connection():
    if is_configured() and not (current_user.is_authenticated and current_user.is_admin()):
        return jsonify({'success': False, 'message': _('Acesso não autorizado.')}), 403

    from ...services.media_server.jellyfin.api_client import test_connection

    dados = request.get_json(silent=True) or {}
    url = (dados.get('url') or '').strip()
    api_key = _credencial_com_placeholder(dados.get('api_key'), load_or_create_config().get('JELLYFIN_API_KEY'))

    if not url:
        return jsonify({'success': False, 'message': _('URL é obrigatória.')}), 400
    if not api_key:
        return jsonify({'success': False, 'message': _('Chave da API é obrigatória.')}), 400

    return jsonify(test_connection(url, api_key))


@system_api_bp.route('/setup/jellyfin-users', methods=['POST'])
@limiter.limit("20 per hour")
def get_jellyfin_users_for_setup():
    """Contas do servidor Jellyfin, para o administrador se identificar.

    🔒 Como a rota irmã `/setup/servers`, tem de funcionar ANTES de existir um
    administrador — e por isso fecha-se assim que o sistema esteja configurado,
    para não se tornar uma forma de listar utilizadores sem sessão.
    """
    if is_configured() and not (current_user.is_authenticated and current_user.is_admin()):
        return jsonify({'success': False, 'message': _('Acesso não autorizado.'), 'users': []}), 403

    from ...services.media_server.jellyfin.api_client import list_administrators

    dados = request.get_json(silent=True) or {}
    url = (dados.get('url') or '').strip()
    api_key = _credencial_com_placeholder(dados.get('api_key'), load_or_create_config().get('JELLYFIN_API_KEY'))

    if not url or not api_key:
        return jsonify({'success': False, 'message': _('URL e chave de API são obrigatórios.'), 'users': []}), 400

    return jsonify(list_administrators(url, api_key))


@system_api_bp.route('/test/overseerr-connection', methods=['POST'])
def test_overseerr_connection():
    if is_configured() and not (current_user.is_authenticated and current_user.is_admin()):
        return jsonify({'success': False, 'message': _('Acesso não autorizado.')}), 403

    config = load_or_create_config()
    data = request.get_json()
    url = data.get('url')
    api_key = data.get('api_key')

    if not url:
        return jsonify({'success': False, 'message': _('URL é obrigatória.')}), 400

    is_placeholder = all(char == '*' for char in api_key) if api_key else False
    if is_placeholder:
        api_key = config.get('OVERSEERR_API_KEY')
        logger.info("Chave de API do Overseerr recebida como placeholder. A usar a chave guardada na configuração para o teste.")

    if not api_key:
        return jsonify({'success': False, 'message': _('Chave da API é obrigatória.')}), 400

    return jsonify(overseerr_manager.test_connection(url, api_key))

@system_api_bp.route('/plex/online-media-sources', methods=['GET'])
@login_required
@admin_required
def get_online_media_sources():
    """
    Lista as Fontes de Mídia Online que o admin pode desligar nas contas de
    quem aceita um convite. As chaves vêm da própria conta Plex ligada ao
    painel, para acompanhar o que a Plex oferece em cada momento.

    Nem todos os servidores têm este conceito. Em vez de comparar o tipo de
    servidor, pergunta-se pela capacidade: quem não a tiver recebe uma lista
    vazia e a interface esconde a secção, em vez de rebentar com um 500.
    """
    if not media_server.capabilities.fontes_media_online:
        return jsonify({
            "success": True, "sources": [], "account_read": False,
            "not_supported": True,
            "message": _("Este servidor de média não tem Fontes de Mídia Online."),
        })

    try:
        return jsonify({"success": True, **media_server.online_media.get_catalog()})
    except Exception as e:
        logger.error(f"Falha ao listar as fontes de mídia online: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível obter as fontes de mídia online."), "sources": [], "account_read": False}), 500

@system_api_bp.route('/bulk-notify', methods=['POST'])
@login_required
@admin_required
def bulk_notify():
    try:
        data = request.get_json()
        message = data.get('message')
        target_audience = data.get('target_audience', 'active')
        target_user_ids = data.get('user_ids')

        if not message:
            return jsonify({"success": False, "message": _("A mensagem não pode estar vazia.")}), 400

        if target_audience == 'specific':
            if not target_user_ids or not isinstance(target_user_ids, list):
                return jsonify({"success": False, "message": _("Lista de IDs de usuários inválida ou ausente para o público 'specific'.")}), 400
            try:
                target_user_ids = [int(uid) for uid in target_user_ids]
            except (ValueError, TypeError):
                 return jsonify({"success": False, "message": _("Lista de IDs de usuários contém valores inválidos.")}), 400

        config = load_or_create_config()
        is_any_notifier_enabled = (
            config.get("TELEGRAM_ENABLED", False) or
            config.get("DISCORD_ENABLED", False) or
            config.get("WEBHOOK_ENABLED", False) or
            # Sem isto, um servidor que use APENAS o WhatsApp tinha o envio em
            # massa bloqueado com a mensagem "nenhum agente ativado".
            config.get("WHATSAPP_ENABLED", False)
        )
        if not is_any_notifier_enabled:
            return jsonify({"success": False, "message": _("Nenhum agente de notificação (Telegram, Discord, etc.) está ativado nas configurações.")}), 400

        task_payload = {
            'message': message,
            'target_audience': target_audience,
            'user_ids': target_user_ids if target_audience == 'specific' else None 
        }
        
        # 1. Cria a tarefa na base de dados
        task = data_manager.create_task('bulk_notification', task_payload)
        task_id = task['id'] if isinstance(task, dict) else task.id

        # 2. Marcamos logo como 'running' para o Agendador antigo ignorar
        data_manager.update_task(task_id, {'status': 'running'})
        
        # 3. Disparamos o envio em massa IMEDIATAMENTE e no ambiente correto
        notifier_manager.process_bulk_notification_task(task)

        return jsonify({"success": True, "message": _("A tarefa de envio de notificações em massa foi iniciada e está rodando em tempo real!"), "task_id": task_id})
    except Exception as e:
        logger.error(f"Erro na rota bulk-notify: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível iniciar o envio de notificações.")}), 500


# ==========================================
# BACKUP E RESTAURO
# ==========================================

@system_api_bp.route('/test-gates2b', methods=['POST'])
@login_required
@admin_required
@limiter.limit("20 per minute")
def test_gates2b_connection():
    """
    Valida a chave de API da Gates2b através do endpoint dedicado
    '/api-key/validate', que confirma a validade e devolve a data de expiração.

    Aceita a chave no corpo do pedido para que o administrador possa testar antes
    de gravar as configurações. Se vier mascarada (o formulário devolve asteriscos
    quando o valor não foi alterado), usamos a que já está guardada.
    """
    data = request.get_json() or {}
    auth_token = (data.get('auth_token') or '').strip()

    # O formulário devolve '*' repetidos quando a senha não foi alterada: nesse
    # caso testamos com a chave já gravada, em vez de falhar com um valor falso.
    if not auth_token or all(c == '*' for c in auth_token):
        auth_token = load_or_create_config().get('GATES2B_AUTH_TOKEN', '')

    if not auth_token:
        return jsonify({'success': False, 'message': _('O Token de Autorização é obrigatório.')}), 400

    try:
        result = gates2b_manager.test_connection(auth_token)
        return jsonify(result), (200 if result.get('success') else 400)
    except Exception as e:
        logger.error(f"Erro ao testar a ligação à Gates2b: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível testar a conexão com a Gates2b.")}), 500


@system_api_bp.route('/test-whatsapp', methods=['POST'])
@login_required
@admin_required
@limiter.limit("10 per minute")
def test_whatsapp_connection():
    """
    Testa a integração de WhatsApp. Se for enviado um número, dispara uma mensagem
    real; caso contrário, valida apenas se a configuração está coerente.

    O limite de pedidos existe porque cada teste com número envia uma mensagem
    verdadeira — sem ele, seria fácil abusar da instância de WhatsApp.
    """
    data = request.get_json() or {}
    phone = (data.get('phone') or '').strip() or None
    try:
        result = notifier_manager.test_whatsapp_connection(phone=phone)
        return jsonify(result), (200 if result.get('success') else 400)
    except Exception as e:
        logger.error(f"Erro ao testar a ligação de WhatsApp: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível testar a conexão com o WhatsApp.")}), 500


@system_api_bp.route('/webhook/overseerr', methods=['POST'])
@limiter.exempt
@chave_de_api_necessaria('webhooks')
def overseerr_webhook():
    """
    Recebe notificações do agente de Webhook do Overseerr/Jellyseerr e reencaminha-as
    para o canal pessoal do utilizador que fez o pedido (Telegram, WhatsApp ou Discord).

    🔒 SEGURANÇA: a rota é pública (o Overseerr não faz login), por isso é
    protegida pela chave de API — ver `chave_de_api_necessaria`. Sem isso,
    qualquer pessoa poderia enviar mensagens falsas aos utilizadores em nome do
    painel.

    Configuração no Overseerr:
      Settings → Notifications → Webhook
        Webhook URL   : https://SEU-PAINEL/api/system/webhook/overseerr
        Authorization : a sua Chave de API
        (o payload JSON pode ficar com o modelo por omissão)
    """
    data = request.get_json(silent=True) or {}

    # O Overseerr envia um evento de teste ao gravar as definições — respondemos
    # OK para que o teste seja dado como bem-sucedido no painel dele.
    tipo = (data.get('notification_type') or '').upper()
    if tipo in ('TEST_NOTIFICATION', 'TEST'):
        logger.info("Webhook de teste do Overseerr recebido com sucesso.")
        return jsonify({"success": True, "message": "Teste recebido."}), 200

    try:
        # NOTA: neste módulo o pacote de extensões é importado como '_ext'
        # (ver imports no topo). Usar 'extensions' aqui dava NameError em runtime,
        # e o erro ficava escondido no except que devolve sempre HTTP 200.
        resultado = _ext.overseerr_manager.handle_notification_webhook(data)
        return jsonify(resultado), (200 if resultado.get('success') else 200)
    except Exception as e:
        logger.error(f"Erro ao processar o webhook do Overseerr: {e}", exc_info=True)
        # Devolvemos 200 de propósito: um erro do nosso lado não deve fazer o
        # Overseerr repetir a notificação indefinidamente.
        return jsonify({"success": False, "message": _("Falha ao processar a notificação do Overseerr.")}), 200


@system_api_bp.route('/sync-profiles', methods=['POST'])
@login_required
@admin_required
@limiter.limit("5 per minute")
def sync_profiles_route():
    """
    Preenche os emails em falta nos perfis, a partir dos dados do Plex.

    Permite ao administrador importar os emails de imediato, sem esperar pela
    sincronização diária e sem que cada utilizador tenha de iniciar sessão.
    """
    data = request.get_json() or {}
    # 'force=true' reescreve também os emails já preenchidos.
    only_missing = not bool(data.get('force'))
    try:
        resultado = media_server.sync_profiles_from_server(only_missing=only_missing)
        if resultado.get('success'):
            resultado['message'] = _(
                "%(atualizados)d perfil(s) atualizado(s) de %(verificados)d verificado(s). "
                "%(sem_email)d usuário(s) não expõem o e-mail no Plex.",
                atualizados=resultado.get('atualizados', 0),
                verificados=resultado.get('verificados', 0),
                sem_email=resultado.get('sem_email_no_plex', 0),
            )
        return jsonify(resultado), (200 if resultado.get('success') else 500)
    except Exception as e:
        logger.error(f"Erro ao sincronizar perfis: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível sincronizar os perfis.")}), 500


# ==========================================
# CHAVES DE API COM ESCOPO
# ==========================================
#
# ⚠️ Estas são as ÚNICAS chaves do painel. Houve uma `INTERNAL_TRIGGER_KEY` no
# config.json que valia para todos os escopos e era a mesma para toda a gente:
# regenerá-la porque um bot foi comprometido derrubava também o Seerr, e não
# havia forma de saber qual das integrações a estava a usar. Foi removida, com
# as rotas e o cartão que a mostravam.

@system_api_bp.route('/api-keys', methods=['GET'])
@login_required
@admin_required
def listar_chaves_de_api():
    """As chaves existentes. 🛡️ NUNCA a chave em si: ela não está guardada."""
    from ...dominios import ESCOPOS_DE_API
    from ...services import api_keys

    return jsonify({
        "success": True,
        "keys": api_keys.listar(),
        "scopes": list(ESCOPOS_DE_API),
    })


@system_api_bp.route('/api-keys', methods=['POST'])
@login_required
@admin_required
def criar_chave_de_api():
    """Cria uma chave e devolve-a — a ÚNICA vez que ela existe fora de quem a copiar.

    🛡️ O que fica na base de dados é o resumo. Não voltar a aparecer é o ponto,
    não um incómodo: quem lesse a tabela (ou um ZIP de backup, que é só um
    ficheiro) ficava com uma porta aberta por cada integração ligada.
    """
    from ...services import api_keys

    # 🛡️ O texto que a pessoa lê é escolhido AQUI, a partir de um motivo
    # estável. Devolver `str(e)` faz sair na resposta o que quer que tenha sido
    # levantado dentro do `try` — hoje são mensagens escritas por nós, amanhã é
    # o texto de um erro do SQLAlchemy com o caminho da base de dados lá
    # dentro. É a mesma decisão do resgate de convites, e o CodeQL já marcou
    # este padrão neste repositório.
    MOTIVOS = {
        api_keys.DadosInvalidos.SEM_NOME: _("A chave precisa de um nome."),
        api_keys.DadosInvalidos.SEM_ESCOPO: _("Escolha pelo menos uma permissão para a chave."),
    }

    dados = request.get_json(silent=True) or {}
    try:
        linha, chave = api_keys.criar(dados.get('nome'), dados.get('escopos'))
    except api_keys.DadosInvalidos as e:
        return jsonify({
            "success": False,
            "message": MOTIVOS.get(e.motivo, _("Não foi possível criar a chave.")),
        }), 400
    except Exception as e:
        logger.error(f"Erro ao criar a chave de API: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível criar a chave.")}), 500

    # A CHAVE não entra na auditoria — só o facto de ter sido criada, com que
    # nome e com que permissões, que é o que interessa saber depois.
    audit.registar('chave_api.criar', alvo_tipo='chave_api', alvo_id=linha.id, detalhes={
        'nome': linha.nome,
        'prefixo': linha.prefixo,
        # Os escopos GRAVADOS, não os pedidos: um escopo inventado é descartado
        # em silêncio, e a auditoria tem de dizer o que a chave pode fazer —
        # não o que alguém escreveu no pedido.
        'escopos': json.loads(linha.escopos or '[]'),
    })

    return jsonify({
        "success": True,
        "key": chave,
        "id": linha.id,
        "message": _("Chave criada. Copie-a agora: ela não volta a ser mostrada."),
    }), 201


@system_api_bp.route('/api-keys/<int:id_da_chave>', methods=['DELETE'])
@login_required
@admin_required
def revogar_chave_de_api(id_da_chave):
    """Desliga uma chave sem tocar nas outras — que é a razão de elas existirem."""
    from ...services import api_keys

    linha = api_keys.revogar(id_da_chave)
    if linha is None:
        return jsonify({"success": False, "message": _("Chave não encontrada.")}), 404

    audit.registar('chave_api.revogar', alvo_tipo='chave_api', alvo_id=linha.id,
                   detalhes={'nome': linha.nome, 'prefixo': linha.prefixo})
    return jsonify({"success": True, "message": _("Chave revogada.")})


# ==========================================
# TEMPORADAS DE XP
# ==========================================

@system_api_bp.route('/xp/season', methods=['GET'])
@login_required
@admin_required
def xp_season_info():
    """Devolve o estado da temporada de XP atual (data de fim, dias restantes)."""
    try:
        return jsonify({"success": True, "season": stats_manager.get_season_info()})
    except Exception as e:
        logger.error(f"Erro ao obter informação da temporada de XP: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível consultar a temporada de XP.")}), 500


@system_api_bp.route('/xp/season/reset', methods=['POST'])
@login_required
@admin_required
def xp_season_reset():
    """
    Força o reinício imediato da temporada de XP: repõe o XP de todos os
    utilizadores a zero e recomeça a contagem do período. O XP acumulado de
    sempre ('lifetime_xp') é preservado.
    """
    from .xp import maintain, same_origin
    same_origin()
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or body.get('action') != 'close':
        return jsonify(success=False, message=_('Confirme a temporada a encerrar.')), 400
    return maintain()


# ==========================================
# BACKUP E RESTAURO
# ==========================================

@system_api_bp.route('/backup/download', methods=['GET'])
@login_required
@admin_required
def backup_download_now():
    """Gera um backup na hora e devolve-o diretamente como download (não fica guardado em disco)."""
    from flask import send_file
    import io
    try:
        backup_bytes = _ext.backup_manager.create_backup_bytes()
        timestamp = datetime.now().strftime('%Y%m%d-%H%M%S')
        filename = f"painel-plex-backup-{timestamp}.zip"
        return send_file(
            io.BytesIO(backup_bytes),
            mimetype='application/zip',
            as_attachment=True,
            download_name=filename
        )
    except Exception as e:
        logger.error(f"Erro ao gerar backup sob demanda: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Falha ao gerar o backup.")}), 500


@system_api_bp.route('/backup/list', methods=['GET'])
@login_required
@admin_required
def backup_list():
    """Lista os backups automáticos guardados em disco."""
    try:
        return jsonify({"success": True, "backups": _ext.backup_manager.list_backups()})
    except Exception as e:
        logger.error(f"Erro ao listar backups: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível listar os backups.")}), 500


@system_api_bp.route('/backup/download/<path:filename>', methods=['GET'])
@login_required
@admin_required
def backup_download_stored(filename):
    """Descarrega um backup automático já guardado em disco."""
    from flask import send_file
    filepath = _ext.backup_manager.get_backup_path(filename)
    if not filepath:
        return jsonify({"success": False, "message": _("Backup não encontrado.")}), 404
    return send_file(filepath, mimetype='application/zip', as_attachment=True, download_name=os.path.basename(filepath))


@system_api_bp.route('/backup/<path:filename>', methods=['DELETE'])
@login_required
@admin_required
def backup_delete(filename):
    """Apaga um backup automático guardado em disco."""
    try:
        if _ext.backup_manager.delete_backup(filename):
            return jsonify({"success": True, "message": _("Backup removido com sucesso.")})
        return jsonify({"success": False, "message": _("Backup não encontrado.")}), 404
    except Exception as e:
        logger.error(f"Erro ao apagar backup '{filename}': {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Não foi possível excluir o backup.")}), 500


@system_api_bp.route('/backup/restore', methods=['POST'])
@login_required
@admin_required
def backup_restore():
    """
    Restaura o config.json e as bases de dados a partir de um ZIP de backup
    enviado pelo administrador. ⚠️ Ação destrutiva e irreversível: substitui
    os dados atuais pelos do backup. Após concluir, a aplicação é reiniciada
    automaticamente (é necessário que o contentor/processo tenha uma política
    de reinício automático, ex: 'restart: unless-stopped' no Docker) para que
    as novas ligações à base de dados sejam recriadas de forma limpa.
    """
    import threading
    import signal

    if 'file' not in request.files:
        return jsonify({"success": False, "message": _("Nenhum arquivo enviado.")}), 400

    uploaded_file = request.files['file']
    if not uploaded_file or not uploaded_file.filename:
        return jsonify({"success": False, "message": _("Nenhum arquivo selecionado.")}), 400

    try:
        _restaurar_backup(uploaded_file.stream)
    except ValueError:
        # Erro de validação (ZIP inválido, config.json corrompido, etc.) — seguro, nada foi alterado.
        return jsonify({"success": False, "message": _("Backup inválido ou incompatível com esta versão do painel.")}), 400
    except Exception as e:
        logger.error(f"Erro crítico ao restaurar backup: {e}", exc_info=True)
        return jsonify({"success": False, "message": _("Falha ao restaurar o backup.")}), 500

    _agendar_reinicio(f"RESTAURO DE BACKUP CONCLUÍDO por '{current_user.username}'.")

    return jsonify({
        "success": True,
        "restarting": True,
        "boot_id": _marca_de_arranque(),
        "message": _("Backup restaurado com sucesso! A aplicação será reiniciada automaticamente em alguns segundos — aguarde e recarregue a página.")
    })