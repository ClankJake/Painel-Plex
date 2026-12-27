import os
import json
import secrets
import logging

from .xp_settings import DEFAULTS as XP_DEFAULTS
from .utils.ficheiros import proteger_ficheiro

logger = logging.getLogger(__name__)

# --- Constantes ---
# O diretório de configuração pode ser redirecionado através da variável de
# ambiente PAINEL_PLEX_CONFIG_DIR. Isto é usado pelos testes automatizados (para
# não tocarem no config.json real) e permite, em instalações personalizadas,
# manter os dados fora da pasta do código.
CONFIG_DIR = os.environ.get('PAINEL_PLEX_CONFIG_DIR') or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), '..', 'config'
)
CONFIG_FILE = os.path.join(CONFIG_DIR, 'config.json')

BOLETIM_PADRAO = {
    "WEEKLY_ENABLED": False,
    "WEEKLY_TIME": "18:00",
    "WEEKLY_LIBRARIES": "",
    "WEEKLY_MIN_VIEWERS": 3,
    "WEEKLY_TELEGRAM_CHATS": "",
    "WEEKLY_WHATSAPP_GROUPS": "",
    "WEEKLY_WHATSAPP_PRIVATE": False,
    "WEEKLY_DISCORD": False,
    "WEEKLY_WEBHOOK": False,
}


def desativar_autoatendimento_sem_agente(config):
    """Desliga os atendimentos cujos canais estão desativados, inclusive em configurações antigas."""
    alterado = False
    for agente, atendimento in (('TELEGRAM_ENABLED', 'AUTO_BOT_ENABLED'),
                               ('WHATSAPP_ENABLED', 'WHATSAPP_AUTO_ENABLED')):
        if config.get(agente) is not True and config.get(atendimento, False) is not False:
            config[atendimento] = False
            alterado = True
    return alterado


def load_or_create_config():
    """
    Carrega a configuração do config.json ou cria um ficheiro padrão se não existir.
    A SECRET_KEY é tratada com prioridade para segurança.
    """
    # Garante que o diretório de configuração existe
    os.makedirs(CONFIG_DIR, exist_ok=True)

    # Prioridade 1: Tenta carregar a chave a partir de uma variável de ambiente.
    # Isto é ideal para ambientes de produção (ex: Docker, Heroku).
    secret_key_from_env = os.environ.get('SECRET_KEY')

    if not os.path.exists(CONFIG_FILE):
        logger.info(f"O ficheiro de configuração '{CONFIG_FILE}' não foi encontrado. Criando um novo.")
        default_config = {
            **XP_DEFAULTS,
            "IS_CONFIGURED": False,
            # Se a variável de ambiente existir, usa-a; senão, gera uma nova chave segura.
            "SECRET_KEY": secret_key_from_env or secrets.token_hex(16),
            "APP_TITLE": "Painel Plex",
            "APP_BASE_URL": "",
            "LOG_LEVEL": "INFO",
            "LOG_FILE": os.path.join(CONFIG_DIR, "app.log"),
            "LOG_MAX_BYTES": 1024 * 1024, # 1 MB
            "LOG_BACKUP_COUNT": 5,
            # Janela (segundos) durante a qual mensagens de log idênticas são
            # agrupadas em vez de repetidas linha a linha. 0 desativa.
            "LOG_DEDUP_SECONDS": 60,
            "LAST_NOTIFICATION_CHECK": "1970-01-01T00:00:00",
            "ADMIN_USER": "",
            "ADMIN_USER_ID": "",
            # Qual o servidor de média que este painel administra. Ver
            # app/services/media_server/factory.py para os valores suportados.
            "MEDIA_SERVER_TYPE": "plex",
            "PLEX_URL": "",
            "PLEX_TOKEN": "",
            "JELLYFIN_URL": "",
            "JELLYFIN_API_KEY": "",
            "TAUTULLI_URL": "",
            "TAUTULLI_API_KEY": "",
            "STREAM_CHECK_INTERVAL_SECONDS": 15,
            "SCREEN_LIMIT_TERMINATION_STRATEGY": "oldest",
            # Há clientes que recebem a ordem de parar e continuam a reproduzir.
            # Com isto ativo, o painel passa a usar o meio mais forte que o
            # servidor oferecer — no Jellyfin, revogar o acesso do aparelho, o
            # que obriga a pessoa a autenticar-se lá de novo. Fica desligado por
            # omissão porque é agressivo e não tem volta pelo painel.
            "FORCE_STREAM_TERMINATION": False,
            # Reparação de uma vez: marca que já se tirou do servidor o
            # `MaxActiveSessions` que o painel lá pôs a pensar que era um limite
            # de telas. Ver `clear_session_limits`.
            "JELLYFIN_SESSION_LIMIT_CLEARED": False,
            "DAYS_TO_REMOVE_BLOCKED_USER": 0,
            "EXPIRATION_NOTIFICATION_TIME": "09:00",
            "BLOCK_REMOVAL_TIME": "02:00",
            "UNIVERSAL_EXPIRATION_ENABLED": False,
            "UNIVERSAL_EXPIRATION_TIME": "23:59",
            "WEBHOOK_URL": "",
            "WEBHOOK_AUTHORIZATION_HEADER": "",
            "WEBHOOK_ENABLED": False,
            "WEBHOOK_EXPIRATION_MESSAGE_TEMPLATE": '{"content": "Atenção: O acesso de {username} expira em {days} dias. Para renovar, acesse: {payment_link}"}',
            "WEBHOOK_RENEWAL_MESSAGE_TEMPLATE": '{"content": "✅ A assinatura de {username} foi renovada. Novo vencimento: {new_date}."}',
            "WEBHOOK_REACTIVATION_MESSAGE_TEMPLATE": '{"content": "✅ A assinatura de {username} foi reativada. Novo vencimento: {new_date}. Acesse o servidor: {invite_link}"}',
            "WEBHOOK_TRIAL_END_MESSAGE_TEMPLATE": '{"content": "O período de teste para {username} terminou. Para renovar, acesse: {payment_link}"}',
            "WEBHOOK_TRIAL_EXTENDED_MESSAGE_TEMPLATE": '{"content": "⏳ O período de teste de {username} foi estendido até {new_date}."}',
            "WEBHOOK_CREDENTIALS_MESSAGE_TEMPLATE": '{"content": "A conta de {username} foi criada novamente no servidor. Usuário: {new_username} — Senha: {new_password}"}',
            "WEBHOOK_PASSWORD_RESET_MESSAGE_TEMPLATE": '{"content": "{username} pediu para redefinir a senha. Link válido {reset_minutes} min: {reset_link}"}',
            "WEBHOOK_BULK_MESSAGE_TEMPLATE": '{"phone": "{phone_number}@s.whatsapp.net", "message": "{message}"}',
            "AUTO_BOT_ENABLED": False,
            "AUTO_BOT_SUPPORT": '',
            "AUTO_BOT_TRIAL": False,
            "AUTO_BOT_LIBRARIES": '',
            "AUTO_BOT_DURATION": 120,
            "AUTO_BOT_VALIDITY": 30,
            "AUTO_BOT_SCREENS": 1,
            "TELEGRAM_BOT_TOKEN": "",
            "TELEGRAM_CHAT_ID": "", 
            "TELEGRAM_ENABLED": False,
            "TELEGRAM_EXPIRATION_MESSAGE_TEMPLATE": "Olá {name}, {greeting}!\n\nEste é um lembrete de que sua fatura está com o vencimento próximo.\nVencimento: *{date}*\nValor: *{price}*\nPlano: *{plan_name}*\nAcesso: `{email}`\n\nNa data do vencimento o sistema poderá bloquear o acesso. Para evitar a interrupção, realize o pagamento clicando no botão abaixo:",
            "TELEGRAM_RENEWAL_MESSAGE_TEMPLATE": "✅ *Renovação Confirmada*\n\nOlá {name}!\nSua assinatura foi renovada com sucesso.\nNovo vencimento: *{new_date}*.",
            "TELEGRAM_REACTIVATION_MESSAGE_TEMPLATE": "✅ *Conta Reativada*\n\nOlá {name}!\nSua assinatura foi renovada e sua conta reativada com sucesso.\nNovo vencimento: *{new_date}*\n\nPara voltar a acessar, use o link abaixo:\n{invite_link}",
            "TELEGRAM_TRIAL_END_MESSAGE_TEMPLATE": "⌛ *Fim do Período de Teste*\n\n{name}, seu período de teste terminou.\nPara manter seu acesso, realize a renovação no botão abaixo:",
            "TELEGRAM_TRIAL_EXTENDED_MESSAGE_TEMPLATE": "⏳ *Período de Teste Estendido*\n\nOlá {name}!\nSeu período de teste no {server_name} foi estendido.\nAgora ele vai até *{new_date}*.\n\nBom entretenimento!",
            "TELEGRAM_CREDENTIALS_MESSAGE_TEMPLATE": "🔑 *Acesso Restaurado*\n\nOlá {name}!\nSua conta no {server_name} foi criada novamente, por isso a senha mudou.\n\nUsuário: `{new_username}`\nSenha: `{new_password}`\n\nEntre em {invite_link} e troque a senha assim que puder.",
            "TELEGRAM_PASSWORD_RESET_MESSAGE_TEMPLATE": "🔑 *Redefinir a senha*\n\nOlá {name}!\nVocê pediu para redefinir a senha dsua conta no {server_name}.\n\nAbra este link e escolha uma nova:\n{reset_link}\n\nO link vale {reset_minutes} minutos e só pode ser usado uma vez. Se não foi você, ignore esta mensagem — nada muda até alguém abrir o link.",
            "TELEGRAM_BULK_MESSAGE_TEMPLATE": "📢 *Aviso do Servidor*\n\nOlá {name},\n\n{message}",
            "DISCORD_ENABLED": False,
            "DISCORD_WEBHOOK_URL": "",
            "DISCORD_EXPIRATION_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Aviso de Vencimento", "description": "Olá **{username}**! 👋\\n\\nSeu acesso ao **{server_name}** está prestes a expirar em **{days} dia(s)**, no dia **{date}**.\\n\\nPara evitar a interrupção do serviço, por favor, [clique aqui para renovar]({payment_link}).", "color": 16776960}]}',
            "DISCORD_RENEWAL_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Renovação Confirmada!", "description": "Olá **{username}**! ✅\\n\\nSua assinatura foi renovada com sucesso. Seu novo vencimento é em **{new_date}**.\\n\\nObrigado e aproveite!", "color": 65280}]}',
            "DISCORD_REACTIVATION_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Conta Reativada!", "description": "Olá **{username}**! ✅\\n\\nSua assinatura foi reativada com sucesso. Seu novo vencimento é em **{new_date}**.\\n\\n[Clique aqui para voltar a acessar]({invite_link})", "color": 65280}]}',
            "DISCORD_TRIAL_END_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Período de Teste Terminou", "description": "Olá **{username}**! ⌛\\n\\nSeu período de teste gratuito terminou. Para continuar com acesso, por favor, [clique aqui para renovar]({payment_link}).", "color": 16711680}]}',
            "DISCORD_TRIAL_EXTENDED_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Período de Teste Estendido", "description": "Olá **{username}**! ⏳\\n\\nSeu período de teste no **{server_name}** foi estendido e agora vai até **{new_date}**.", "color": 16753920}]}',
            "DISCORD_CREDENTIALS_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Acesso Restaurado", "description": "Olá **{username}**! 🔑\\n\\nSua conta no **{server_name}** foi criada novamente, por isso a senha mudou.\\n\\nUsuário: `{new_username}`\\nSenha: `{new_password}`\\n\\nTroque a senha assim que puder.", "color": 3447003}]}',
            "DISCORD_PASSWORD_RESET_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Redefinir a senha", "description": "Olá **{username}**! 🔑\\n\\nVocê pediu para redefinir a senha dsua conta no **{server_name}**.\\n\\n[Clique aqui para escolher uma nova]({reset_link})\\n\\nO link vale {reset_minutes} minutos e só pode ser usado uma vez. Se não foi você, ignore esta mensagem.", "color": 3447003}]}',
            "DISCORD_BULK_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Aviso do Servidor", "description": "{message}", "color": 3447003}]}',
            # --- NOTIFICAÇÕES PUSH (Web Push) ---
            # ⚠️ O par de chaves VAPID é gerado UMA vez, na primeira vez que as
            # notificações são ligadas, e nunca mais muda: é ele que identifica
            # este painel perante o serviço de push de cada navegador. Gerar um
            # par novo invalida, de uma vez, todas as subscrições já feitas.
            "PUSH_ENABLED": False,
            "PUSH_VAPID_PUBLIC_KEY": "",
            "PUSH_VAPID_PRIVATE_KEY": "",
            # O segredo que entra no resumo das chaves de API. Nasce na
            # primeira chave criada e nunca muda: trocá-lo invalida todas.
            "API_KEYS_PEPPER": "",
            # Contato de quem envia, que a norma pede no JWT ("mailto:..." ou um
            # endereço). Vazio usa a APP_BASE_URL.
            "PUSH_VAPID_SUBJECT": "",
            # O que o ADMINISTRADOR quer receber no celular dele.
            "PUSH_ADMIN_PAYMENTS": True,
            "PUSH_ADMIN_MEDIA_REQUESTS": True,
            "PUSH_ADMIN_INVITES": True,
            "DAYS_TO_NOTIFY_EXPIRATION": 2,
            "EFI_ENABLED": False,
            "EFI_CLIENT_ID": "",
            "EFI_CLIENT_SECRET": "",
            "EFI_CERTIFICATE": "/app/certs/efisandbox.pem",
            "EFI_SANDBOX": True,
            "EFI_PIX_KEY": "", # A sua chave PIX
            "EFI_USE_MTLS": True,
            "EFI_WEBHOOK_HMAC_SECRET": secrets.token_hex(16),
            "MERCADOPAGO_ENABLED": False,
            "MERCADOPAGO_ACCESS_TOKEN": "",
            "MERCADOPAGO_WEBHOOK_SECRET": "",
            "MERCADOPAGO_MIN_AMOUNT": 1.0,
            "GATES2B_ENABLED": False,
            "GATES2B_AUTH_TOKEN": "",
            "GATES2B_MIN_AMOUNT": 3.0,
            "RENEWAL_PRICE": "10.00",
            "SCREEN_PRICES_MIGRATED": True,
            "SCREEN_PRICES": {
                "1": "10.00",
                "2": "18.00",
                "3": "25.00",
                "4": "30.00",
                "5": "35.00",
                "6": "40.00"
            },
            "OVERSEERR_ENABLED": False,
            "OVERSEERR_URL": "",
            "OVERSEERR_API_KEY": "",
            # 📺 Fontes de Mídia Online do Plex (TV ao Vivo, Filmes e Programas
            # de TV gratuitos...). Quando ativo, são desligadas na conta de quem
            # aceita o convite, para que só o conteúdo do servidor apareça.
            "DISABLE_ONLINE_MEDIA_SOURCES_ON_CLAIM": False,
            "ONLINE_MEDIA_SOURCES_TO_DISABLE": [
                "tv.plex.provider.vod",
                "tv.plex.provider.epg",
            ],
            "CLEANUP_PENDING_PAYMENTS_ENABLED": True,
            "CLEANUP_PENDING_PAYMENTS_DAYS": 3,
            "CLEANUP_TIME": "03:00",
            "ENABLE_LINK_SHORTENER": True,
            "PAYMENT_LINK_GRACE_PERIOD_DAYS": 7,
            # 🛡️ Quantos dias vale um link de pagamento a contar do envio. É
            # renovado sempre que uma notificação leva o link, por isso quem
            # recebe um aviso de vencimento tem sempre um link bom. 0 desliga a
            # validade e volta ao comportamento antigo (um token eterno).
            "PAYMENT_TOKEN_VALIDITY_DAYS": 30,
            "ACHIEVEMENT_ENABLED": True,
            "ACHIEVEMENT_SHOW_LOCKED": True,
            "ACHIEVEMENT_SHOW_PROGRESS": True,
            "ACHIEVEMENT_PUBLIC": True,
            "ACHIEVEMENT_DISABLED": [],
            "ACHIEVEMENT_PERMANENT_BRONZE": 2,
            "ACHIEVEMENT_PERMANENT_SILVER": 5,
            "ACHIEVEMENT_PERMANENT_GOLD": 8,
            "ACHIEVEMENT_REWARDS_ENABLED": True,
            "ACHIEVEMENT_XP_BRONZE": 25,
            "ACHIEVEMENT_XP_SILVER": 75,
            "ACHIEVEMENT_XP_GOLD": 150,
            "ACHIEVEMENT_XP_SEASONAL": False,
            "ACHIEVEMENT_RECURRING": [],
            "ACHIEVEMENT_RARITY_ENABLED": True,
            "ACHIEVEMENT_RARITY_MIN_USERS": 5,
            "ACHIEVEMENT_NOTIFY_INTERNAL": True,
            "ACHIEVEMENT_NOTIFY_WHATSAPP": False,
            "ACHIEVEMENT_NOTIFY_WEBHOOK": False,
            "ACHIEVEMENT_WEEKEND_BRONZE_PERCENT": 55,
            "ACHIEVEMENT_WEEKEND_SILVER_PERCENT": 65,
            "ACHIEVEMENT_WEEKEND_GOLD_PERCENT": 75,
            "ACHIEVEMENT_WEEKEND_BRONZE_HOURS": 3,
            "ACHIEVEMENT_WEEKEND_SILVER_HOURS": 6,
            "ACHIEVEMENT_WEEKEND_GOLD_HOURS": 10,
            "ACHIEVEMENT_RETENTION_DAYS": 0,
            "ACHIEVEMENT_IDLE_MINUTES": 360,
            "ACHIEVEMENT_STRICT_COMPLETION": False,
            "ACHIEVEMENT_UNKNOWN_SECONDS": 900,
            "ACHIEVEMENT_PERIOD_DAYS": 30,
            "ACHIEVEMENT_SYNC_MINUTES": 30,
            "ACHIEVEMENT_COMPLETION_PERCENT": 85,
            "ACHIEVEMENT_SESSION_MINUTES": 15,
            "ACHIEVEMENT_OWL_START": 2,
            "ACHIEVEMENT_OWL_END": 5,
            "ACHIEVEMENT_PERIODS": {},
            "ACHIEVEMENT_MOVIE_MARATHON_BRONZE": 5,
            "ACHIEVEMENT_MOVIE_MARATHON_SILVER": 10,
            "ACHIEVEMENT_MOVIE_MARATHON_GOLD": 20,
            "ACHIEVEMENT_SERIES_BINGER_BRONZE": 20,
            "ACHIEVEMENT_SERIES_BINGER_SILVER": 50,
            "ACHIEVEMENT_SERIES_BINGER_GOLD": 100,
            "ACHIEVEMENT_TIME_TRAVELER_BRONZE": 3,
            "ACHIEVEMENT_TIME_TRAVELER_SILVER": 5,
            "ACHIEVEMENT_TIME_TRAVELER_GOLD": 7,
            "ACHIEVEMENT_DIRECTOR_FAN_BRONZE": 3,
            "ACHIEVEMENT_DIRECTOR_FAN_SILVER": 5,
            "ACHIEVEMENT_DIRECTOR_FAN_GOLD": 7,
            "ACHIEVEMENT_NIGHT_OWL_BRONZE": 3,
            "ACHIEVEMENT_NIGHT_OWL_SILVER": 10,
            "ACHIEVEMENT_NIGHT_OWL_GOLD": 25,
            "ACHIEVEMENT_PIONEER_BRONZE": 1,
            "ACHIEVEMENT_PIONEER_SILVER": 5,
            "ACHIEVEMENT_PIONEER_GOLD": 15,
            "ACHIEVEMENT_PIONEER_WINDOW_HOURS": 48,
            "XP_PER_MINUTE_WATCHED": 1.0,
            "XP_BONUS_PER_COMPLETED_ITEM": 20,
            "XP_COMPLETION_THRESHOLD_PERCENT": 90,
            # 🎯 Recomendações ("Porque assistiu X, pode gostar de Y").
            "RECOMMENDATIONS_ENABLED": True,
            "RECOMMENDATIONS_HISTORY_DAYS": 180,
            "RECOMMENDATIONS_MIN_PERCENT_WATCHED": 25,
            "RECOMMENDATIONS_MIN_CO_OCCURRENCE": 2,
            "RECOMMENDATIONS_MAX_SECTIONS": 4,
            "RECOMMENDATIONS_ITEMS_PER_SECTION": 8,
            "RECOMMENDATIONS_TRENDING_LIMIT": 3,
            "RECOMMENDATIONS_RESPECT_PRIVACY": True,
            "RECOMMENDATIONS_GENRE_LOOKUP_LIMIT": 40,
            "WHATSAPP_ENABLED": False,
            "WHATSAPP_AUTO_ENABLED": False,
            "WHATSAPP_GOWA_BUTTONS": False,
            "WHATSAPP_AUTO_TRIAL": False,
            "WHATSAPP_AUTO_LIBRARIES": '',
            "WHATSAPP_AUTO_DURATION": 120,
            "WHATSAPP_AUTO_VALIDITY": 30,
            "WHATSAPP_AUTO_SCREENS": 1,
            "WHATSAPP_AUTO_MESSAGES": {},
            "WHATSAPP_WEBHOOK_SECRET": "",
            "WHATSAPP_PROVIDER": "evolution",
            "WHATSAPP_API_URL": "",
            "WHATSAPP_API_KEY": "",
            "WHATSAPP_INSTANCE": "",
            "WHATSAPP_DEFAULT_COUNTRY_CODE": "55",
            "WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE": "",
            # Pausa (segundos) entre cada envio no disparo em massa. A proteção
            # real contra o limite de ritmo é feita pelo tratamento do 429 e do
            # Retry-After; isto é apenas uma folga extra, ajustável para quem
            # tem bases grandes (0 desativa).
            "BULK_SEND_INTERVAL_SECONDS": 0.2,
            "BULK_WEBHOOK_INDIVIDUAL": False,
            "BULK_WEBHOOK_DESTINATION_PATH": "",
            "BULK_WHATSAPP_DESTINATION_PATH": "",
            "BULK_MAX_CAMPAIGNS": 2,
            "BULK_MAX_ATTEMPTS": 3,
            "PRORATION_ENABLED": False,
            "PRORATION_MIN_CHARGE": 2.0,
            "PRORATION_MIN_DAYS": 3,
            "PRORATION_FREE_BELOW_MINIMUM": True,
            "REFERRAL_ENABLED": False,
            "REFERRAL_REWARD_TYPE": "days",
            "REFERRAL_REWARD_DAYS": 7,
            "REFERRAL_REWARD_CREDIT": 5.0,
            "REFERRAL_DEFAULT_INVITE_CODE": "",
            "REFERRAL_MAX_REWARDS_PER_USER": 0,
            "XP_LEVEL_TABLE": [],
            "XP_RESET_ENABLED": False,
            "XP_RESET_MONTHS": [],
            "XP_LAST_RESET_AT": "",
            "XP_LAST_RESET_PERIOD": "",
            "TERMINATION_MSG_BLOCKED_MANUAL": "O seu acesso ao servidor foi bloqueado pelo administrador.",
            "TERMINATION_MSG_BLOCKED_EXPIRED": "A sua subscrição para o utilizador {username} expirou. Por favor, renove para continuar.",
            "TERMINATION_MSG_BLOCKED_TRIAL_EXPIRED": "O seu período de teste para {username} terminou. Renove para continuar.",
            "TERMINATION_MSG_SCREEN_LIMIT": "{username}, você excedeu o seu limite de {limit} tela(s) simultânea(s).",
            "IMAGE_CACHE_CLEANUP_ENABLED": True,
            "IMAGE_CACHE_MAX_AGE_DAYS": 30,
            "IMAGE_CACHE_CLEANUP_TIME": "04:00",
            "SHORT_LINK_CLEANUP_ENABLED": True,
            "SHORT_LINK_MAX_AGE_DAYS": 30,
            # Ao fim de quantos dias um convite que NINGUÉM resgatou é apagado.
            # Os que foram resgatados ficam para sempre: são eles que respondem
            # ao "membro desde" de quem entrou por eles. 0 desliga a limpeza.
            "INVITE_CLEANUP_DAYS": 90,
            **BOLETIM_PADRAO,
            "BACKUP_ENABLED": False,
            "BACKUP_TIME": "05:00",
            "BACKUP_MAX_COUNT": 7
        }
        save_app_config(default_config)
        return default_config
    else:
        try:
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                config = json.load(f)
            
            # Garante que a SECRET_KEY existe e é segura
            if secret_key_from_env:
                # A variável de ambiente tem sempre prioridade
                config['SECRET_KEY'] = secret_key_from_env
            elif 'SECRET_KEY' not in config or not config['SECRET_KEY']:
                # Se não houver chave no ficheiro, gera uma nova e guarda
                logger.warning("SECRET_KEY não encontrada no config.json. A gerar uma nova chave segura.")
                config['SECRET_KEY'] = secrets.token_hex(16)
                save_app_config(config)

            # 🛡️ MIGRAÇÃO DE CONFIGURAÇÃO: Preenche com valores padrão qualquer chave que
            # ainda não exista no config.json. Isto roda SEMPRE que um ficheiro já existente
            # é carregado (independentemente do estado da SECRET_KEY), para que atualizações
            # do sistema que introduzam novos campos não deixem instalações antigas com
            # configurações em falta.
            config_was_modified = False

            def _set_default(key, value):
                nonlocal config_was_modified
                if key not in config:
                    config[key] = value
                    config_was_modified = True

            def _remover_obsoleta(key):
                """Apaga do config.json uma chave que o painel deixou de usar.

                🛡️ Para uma CREDENCIAL isto não é arrumação. Enquanto a
                `INTERNAL_TRIGGER_KEY` lá ficasse, era um segredo que já não
                abre porta nenhuma a ocupar um ficheiro que vai inteiro dentro
                do ZIP de backup — e que a página das Configurações tem de se
                lembrar de não deixar descer para o navegador. O que não existe
                não precisa de ser protegido.
                """
                nonlocal config_was_modified
                if key in config:
                    del config[key]
                    config_was_modified = True

            # A chave única das integrações. Foi substituída pelas chaves por
            # integração (`app/services/api_keys.py`), que têm nome, permissões
            # e revogação individual; esta valia para tudo e não havia forma de
            # saber quem a estava a usar.
            _remover_obsoleta("INTERNAL_TRIGGER_KEY")

            _set_default("ADMIN_USER_ID", "")
            # Instalações anteriores à camada de servidores de média não têm esta
            # chave: todas elas são, por definição, instalações Plex.
            _set_default("MEDIA_SERVER_TYPE", "plex")
            _set_default("JELLYFIN_URL", "")
            _set_default("JELLYFIN_API_KEY", "")
            _set_default("APP_BASE_URL", "")
            _set_default("LOG_LEVEL", "INFO")
            _set_default("LOG_FILE", os.path.join(CONFIG_DIR, "app.log"))
            _set_default("LOG_MAX_BYTES", 1024 * 1024)
            _set_default("LOG_BACKUP_COUNT", 5)
            _set_default("LOG_DEDUP_SECONDS", 60)
            _set_default("STREAM_CHECK_INTERVAL_SECONDS", 15)
            _set_default("SCREEN_LIMIT_TERMINATION_STRATEGY", "oldest")
            _set_default("FORCE_STREAM_TERMINATION", False)
            # Numa instalação já existente fica a False de propósito: é
            # justamente onde a limpeza tem de correr.
            _set_default("JELLYFIN_SESSION_LIMIT_CLEARED", False)
            _set_default("TERMINATION_MSG_BLOCKED_MANUAL", "O seu acesso ao servidor foi bloqueado pelo administrador.")
            _set_default("TERMINATION_MSG_BLOCKED_EXPIRED", "A sua subscrição para o utilizador {username} expirou. Por favor, renove para continuar.")
            _set_default("TERMINATION_MSG_BLOCKED_TRIAL_EXPIRED", "O seu período de teste para {username} terminou. Renove para continuar.")
            _set_default("TERMINATION_MSG_SCREEN_LIMIT", "{username}, você excedeu o seu limite de {limit} tela(s) simultânea(s).")
            _set_default("EXPIRATION_NOTIFICATION_TIME", "09:00")
            _set_default("BLOCK_REMOVAL_TIME", "02:00")
            _set_default("UNIVERSAL_EXPIRATION_ENABLED", False)
            _set_default("UNIVERSAL_EXPIRATION_TIME", "23:59")
            _set_default("WEBHOOK_URL", "")
            _set_default("WEBHOOK_AUTHORIZATION_HEADER", "")
            _set_default("WEBHOOK_ENABLED", False)
            _set_default("AUTO_BOT_ENABLED", False)
            if config.get("AUTO_BOT_TOKEN") and not config.get("TELEGRAM_BOT_TOKEN"):
                config["TELEGRAM_BOT_TOKEN"] = config["AUTO_BOT_TOKEN"].strip()
            _remover_obsoleta("AUTO_BOT_TOKEN")
            _set_default("AUTO_BOT_SUPPORT", '')
            _set_default("AUTO_BOT_TRIAL", False)
            _set_default("AUTO_BOT_LIBRARIES", '')
            _set_default("AUTO_BOT_DURATION", 120)
            _set_default("AUTO_BOT_VALIDITY", 30)
            _set_default("AUTO_BOT_SCREENS", 1)
            _set_default("TELEGRAM_BOT_TOKEN", "")
            _set_default("TELEGRAM_CHAT_ID", "")
            _set_default("TELEGRAM_ENABLED", False)
            _set_default("DISCORD_ENABLED", False)
            _set_default("PUSH_ENABLED", False)
            _set_default("PUSH_VAPID_PUBLIC_KEY", "")
            _set_default("PUSH_VAPID_PRIVATE_KEY", "")
            _set_default("API_KEYS_PEPPER", "")
            _set_default("PUSH_VAPID_SUBJECT", "")
            _set_default("PUSH_ADMIN_PAYMENTS", True)
            _set_default("PUSH_ADMIN_MEDIA_REQUESTS", True)
            _set_default("PUSH_ADMIN_INVITES", True)
            _set_default("DISCORD_WEBHOOK_URL", "")
            _set_default("LAST_NOTIFICATION_CHECK", "1970-01-01T00:00:00")
            _set_default("EFI_ENABLED", False)
            _set_default("EFI_CLIENT_ID", "")
            _set_default("EFI_CLIENT_SECRET", "")
            _set_default("EFI_CERTIFICATE", "/app/certs/efisandbox.pem")
            _set_default("EFI_SANDBOX", True)
            _set_default("EFI_PIX_KEY", "")
            _set_default("RENEWAL_PRICE", "10.00")
            _set_default("MERCADOPAGO_ENABLED", False)
            _set_default("MERCADOPAGO_ACCESS_TOKEN", "")
            _set_default("MERCADOPAGO_WEBHOOK_SECRET", "")
            _set_default("MERCADOPAGO_MIN_AMOUNT", 1.0)
            _set_default("GATES2B_ENABLED", False)
            _set_default("GATES2B_AUTH_TOKEN", "")
            _set_default("GATES2B_MIN_AMOUNT", 3.0)

            # 🔄 MIGRAÇÃO BPIX -> GATES2B: o gateway mudou de marca e de domínio
            # (api.bpix.app -> api.gates2b.com). Quem já tinha a integração
            # configurada não deve perder as credenciais nem ter de as reintroduzir,
            # por isso copiamos os valores antigos uma única vez. As chaves antigas
            # são removidas a seguir para não ficarem a confundir no config.json.
            if "BPIX_AUTH_TOKEN" in config:
                if not config.get("GATES2B_AUTH_TOKEN"):
                    config["GATES2B_AUTH_TOKEN"] = config.get("BPIX_AUTH_TOKEN", "")
                    config["GATES2B_ENABLED"] = config.get("BPIX_ENABLED", False)
                    logger.info("Configuração da BPIX migrada automaticamente para a Gates2b.")
                config.pop("BPIX_AUTH_TOKEN", None)
                config.pop("BPIX_ENABLED", None)
                config_was_modified = True
            _set_default("OVERSEERR_ENABLED", False)
            _set_default("OVERSEERR_URL", "")
            _set_default("OVERSEERR_API_KEY", "")
            _set_default("DISABLE_ONLINE_MEDIA_SOURCES_ON_CLAIM", False)
            _set_default("ONLINE_MEDIA_SOURCES_TO_DISABLE", ["tv.plex.provider.vod", "tv.plex.provider.epg"])
            _set_default("CLEANUP_PENDING_PAYMENTS_ENABLED", True)
            _set_default("CLEANUP_PENDING_PAYMENTS_DAYS", 3)
            _set_default("CLEANUP_TIME", "03:00")
            _set_default("ENABLE_LINK_SHORTENER", True)
            _set_default("PAYMENT_LINK_GRACE_PERIOD_DAYS", 7)
            _set_default("PAYMENT_TOKEN_VALIDITY_DAYS", 30)
            _set_default("ACHIEVEMENT_ENABLED", True)
            _set_default("ACHIEVEMENT_SHOW_LOCKED", True)
            _set_default("ACHIEVEMENT_SHOW_PROGRESS", True)
            _set_default("ACHIEVEMENT_PUBLIC", True)
            _set_default("ACHIEVEMENT_DISABLED", [])
            _set_default("ACHIEVEMENT_PERMANENT_BRONZE", 2)
            _set_default("ACHIEVEMENT_PERMANENT_SILVER", 5)
            _set_default("ACHIEVEMENT_PERMANENT_GOLD", 8)
            _set_default("ACHIEVEMENT_REWARDS_ENABLED", True)
            _set_default("ACHIEVEMENT_XP_BRONZE", 25)
            _set_default("ACHIEVEMENT_XP_SILVER", 75)
            _set_default("ACHIEVEMENT_XP_GOLD", 150)
            _set_default("ACHIEVEMENT_XP_SEASONAL", False)
            _set_default("ACHIEVEMENT_RECURRING", [])
            _set_default("ACHIEVEMENT_RARITY_ENABLED", True)
            _set_default("ACHIEVEMENT_RARITY_MIN_USERS", 5)
            _set_default("ACHIEVEMENT_NOTIFY_INTERNAL", True)
            _set_default("ACHIEVEMENT_NOTIFY_WHATSAPP", False)
            _set_default("ACHIEVEMENT_NOTIFY_WEBHOOK", False)
            _set_default("ACHIEVEMENT_WEEKEND_BRONZE_PERCENT", 55)
            _set_default("ACHIEVEMENT_WEEKEND_SILVER_PERCENT", 65)
            _set_default("ACHIEVEMENT_WEEKEND_GOLD_PERCENT", 75)
            _set_default("ACHIEVEMENT_WEEKEND_BRONZE_HOURS", 3)
            _set_default("ACHIEVEMENT_WEEKEND_SILVER_HOURS", 6)
            _set_default("ACHIEVEMENT_WEEKEND_GOLD_HOURS", 10)
            _set_default("ACHIEVEMENT_RETENTION_DAYS", 0)
            _set_default("ACHIEVEMENT_IDLE_MINUTES", 360)
            _set_default("ACHIEVEMENT_STRICT_COMPLETION", False)
            _set_default("ACHIEVEMENT_UNKNOWN_SECONDS", 900)
            _set_default("ACHIEVEMENT_PERIOD_DAYS", 30)
            _set_default("ACHIEVEMENT_SYNC_MINUTES", 30)
            _set_default("ACHIEVEMENT_COMPLETION_PERCENT", 85)
            _set_default("ACHIEVEMENT_SESSION_MINUTES", 15)
            _set_default("ACHIEVEMENT_OWL_START", 2)
            _set_default("ACHIEVEMENT_OWL_END", 5)
            _set_default("ACHIEVEMENT_PERIODS", {})
            _set_default("ACHIEVEMENT_MOVIE_MARATHON_BRONZE", 5)
            _set_default("ACHIEVEMENT_MOVIE_MARATHON_SILVER", 10)
            _set_default("ACHIEVEMENT_MOVIE_MARATHON_GOLD", 20)
            _set_default("ACHIEVEMENT_SERIES_BINGER_BRONZE", 20)
            _set_default("ACHIEVEMENT_SERIES_BINGER_SILVER", 50)
            _set_default("ACHIEVEMENT_SERIES_BINGER_GOLD", 100)
            _set_default("ACHIEVEMENT_TIME_TRAVELER_BRONZE", 3)
            _set_default("ACHIEVEMENT_TIME_TRAVELER_SILVER", 5)
            _set_default("ACHIEVEMENT_TIME_TRAVELER_GOLD", 7)
            _set_default("ACHIEVEMENT_DIRECTOR_FAN_BRONZE", 3)
            _set_default("ACHIEVEMENT_DIRECTOR_FAN_SILVER", 5)
            _set_default("ACHIEVEMENT_DIRECTOR_FAN_GOLD", 7)
            _set_default("ACHIEVEMENT_NIGHT_OWL_BRONZE", 3)
            _set_default("ACHIEVEMENT_NIGHT_OWL_SILVER", 10)
            _set_default("ACHIEVEMENT_NIGHT_OWL_GOLD", 25)
            _set_default("ACHIEVEMENT_PIONEER_BRONZE", 1)
            _set_default("ACHIEVEMENT_PIONEER_SILVER", 5)
            _set_default("ACHIEVEMENT_PIONEER_GOLD", 15)
            _set_default("ACHIEVEMENT_PIONEER_WINDOW_HOURS", 48)
            _set_default('XP_SEASON_LEVEL_TABLE', config.get('XP_LEVEL_TABLE') or [])
            for key, value in XP_DEFAULTS.items():
                _set_default(key, value)
            _set_default("XP_PER_MINUTE_WATCHED", 1.0)
            _set_default("XP_BONUS_PER_COMPLETED_ITEM", 20)
            _set_default("XP_COMPLETION_THRESHOLD_PERCENT", 90)
            _set_default("RECOMMENDATIONS_ENABLED", True)
            _set_default("RECOMMENDATIONS_HISTORY_DAYS", 180)
            _set_default("RECOMMENDATIONS_MIN_PERCENT_WATCHED", 25)
            _set_default("RECOMMENDATIONS_MIN_CO_OCCURRENCE", 2)
            _set_default("RECOMMENDATIONS_MAX_SECTIONS", 4)
            # Até aqui, a aba Em alta usava o mesmo limite das faixas de Para você.
            limite_anterior = config.get("RECOMMENDATIONS_ITEMS_PER_SECTION")
            if type(limite_anterior) is not int or not 1 <= limite_anterior <= 20:
                limite_anterior = 3
            _set_default("RECOMMENDATIONS_TRENDING_LIMIT", limite_anterior)
            _set_default("RECOMMENDATIONS_ITEMS_PER_SECTION", 8)
            _set_default("RECOMMENDATIONS_RESPECT_PRIVACY", True)
            _set_default("RECOMMENDATIONS_GENRE_LOOKUP_LIMIT", 40)
            # Tabela de níveis personalizável. Lista vazia = usa a tabela padrão do código.
            _set_default("WHATSAPP_ENABLED", False)
            _set_default("WHATSAPP_AUTO_ENABLED", False)
            _set_default("WHATSAPP_GOWA_BUTTONS", False)
            _set_default("WHATSAPP_AUTO_TRIAL", False)
            for campo in ('LIBRARIES', 'DURATION', 'VALIDITY', 'SCREENS'):
                _set_default('WHATSAPP_AUTO_' + campo, config['AUTO_BOT_' + campo])
            _set_default("WHATSAPP_AUTO_MESSAGES", {})
            _remover_obsoleta("WHATSAPP_REQUESTS_URL")
            _set_default("WHATSAPP_WEBHOOK_SECRET", "")
            _set_default("WHATSAPP_PROVIDER", "evolution")
            _set_default("WHATSAPP_API_URL", "")
            _set_default("WHATSAPP_API_KEY", "")
            _set_default("WHATSAPP_INSTANCE", "")
            _set_default("WHATSAPP_DEFAULT_COUNTRY_CODE", "55")
            _set_default("WHATSAPP_CUSTOM_PAYLOAD_TEMPLATE", "")
            _set_default("BULK_SEND_INTERVAL_SECONDS", 0.2)
            _set_default("BULK_WEBHOOK_INDIVIDUAL", False)
            _set_default("BULK_WEBHOOK_DESTINATION_PATH", "")
            _set_default("BULK_WHATSAPP_DESTINATION_PATH", "")
            _set_default("BULK_MAX_CAMPAIGNS", 2)
            _set_default("BULK_MAX_ATTEMPTS", 3)
            _set_default("PRORATION_ENABLED", False)
            _set_default("PRORATION_MIN_CHARGE", 2.0)
            _set_default("PRORATION_MIN_DAYS", 3)
            _set_default("PRORATION_FREE_BELOW_MINIMUM", True)
            _set_default("REFERRAL_ENABLED", False)
            _set_default("REFERRAL_REWARD_TYPE", "days")
            _set_default("REFERRAL_REWARD_DAYS", 7)
            _set_default("REFERRAL_REWARD_CREDIT", 5.0)
            _set_default("REFERRAL_DEFAULT_INVITE_CODE", "")
            _set_default("REFERRAL_MAX_REWARDS_PER_USER", 0)
            _set_default("XP_LEVEL_TABLE", [])
            _set_default("XP_RESET_ENABLED", False)
            _set_default("XP_RESET_MONTHS", [])
            _set_default("XP_LAST_RESET_AT", "")
            _set_default("XP_LAST_RESET_PERIOD", "")
            _set_default("IMAGE_CACHE_CLEANUP_ENABLED", True)
            _set_default("IMAGE_CACHE_MAX_AGE_DAYS", 30)
            _set_default("IMAGE_CACHE_CLEANUP_TIME", "04:00")
            _set_default("SHORT_LINK_CLEANUP_ENABLED", True)
            _set_default("SHORT_LINK_MAX_AGE_DAYS", 30)
            _set_default("INVITE_CLEANUP_DAYS", 90)
            for campo, valor in BOLETIM_PADRAO.items():
                _set_default(campo, valor)
            _set_default("BACKUP_ENABLED", False)
            _set_default("BACKUP_TIME", "05:00")
            _set_default("BACKUP_MAX_COUNT", 7)

            # A migração das instalações antigas só deve rodar uma vez.
            # Depois disso, a ausência de um preço é uma escolha do administrador.
            _set_default("SCREEN_PRICES", {"1": "10.00", "2": "18.00", "3": "25.00", "4": "30.00", "5": "35.00", "6": "40.00"})
            if not config.get("SCREEN_PRICES_MIGRATED"):
                config["SCREEN_PRICES"].setdefault("5", "35.00")
                config["SCREEN_PRICES"].setdefault("6", "40.00")
                config["SCREEN_PRICES_MIGRATED"] = True
                config_was_modified = True

            # 🔧 AUTO-CURA DOS TEMPLATES DE MENSAGEM: setdefault() só age em chaves AUSENTES.
            # Se uma atualização anterior deixou um template gravado como string vazia (""),
            # setdefault não o corrige. Aqui reescrevemos qualquer template de mensagem que
            # esteja em branco, já que um template vazio nunca é um estado intencional válido
            # (diferente de campos como WEBHOOK_URL, que podem ficar vazios legitimamente).
            # Importado aqui dentro (e não no topo) para evitar import circular:
            # 'notifier_manager' importa 'config'. Assim os textos padrão vivem
            # num único sítio, sem duplicação entre os dois ficheiros.
            from .services.notifier_manager import DEFAULT_TEMPLATES

            message_template_defaults = {
                "TELEGRAM_MEDIA_PENDING_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("TELEGRAM_MEDIA_PENDING_MESSAGE_TEMPLATE", ""),
                "WHATSAPP_MEDIA_PENDING_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("WHATSAPP_MEDIA_PENDING_MESSAGE_TEMPLATE", ""),
                "DISCORD_MEDIA_PENDING_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("DISCORD_MEDIA_PENDING_MESSAGE_TEMPLATE", ""),
                "TELEGRAM_MEDIA_APPROVED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("TELEGRAM_MEDIA_APPROVED_MESSAGE_TEMPLATE", ""),
                "WHATSAPP_MEDIA_APPROVED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("WHATSAPP_MEDIA_APPROVED_MESSAGE_TEMPLATE", ""),
                "DISCORD_MEDIA_APPROVED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("DISCORD_MEDIA_APPROVED_MESSAGE_TEMPLATE", ""),
                "TELEGRAM_MEDIA_AVAILABLE_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("TELEGRAM_MEDIA_AVAILABLE_MESSAGE_TEMPLATE", ""),
                "WHATSAPP_MEDIA_AVAILABLE_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("WHATSAPP_MEDIA_AVAILABLE_MESSAGE_TEMPLATE", ""),
                "DISCORD_MEDIA_AVAILABLE_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("DISCORD_MEDIA_AVAILABLE_MESSAGE_TEMPLATE", ""),
                "TELEGRAM_MEDIA_DECLINED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("TELEGRAM_MEDIA_DECLINED_MESSAGE_TEMPLATE", ""),
                "WHATSAPP_MEDIA_DECLINED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("WHATSAPP_MEDIA_DECLINED_MESSAGE_TEMPLATE", ""),
                "DISCORD_MEDIA_DECLINED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("DISCORD_MEDIA_DECLINED_MESSAGE_TEMPLATE", ""),
                "TELEGRAM_MEDIA_FAILED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("TELEGRAM_MEDIA_FAILED_MESSAGE_TEMPLATE", ""),
                "WHATSAPP_MEDIA_FAILED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("WHATSAPP_MEDIA_FAILED_MESSAGE_TEMPLATE", ""),
                "DISCORD_MEDIA_FAILED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("DISCORD_MEDIA_FAILED_MESSAGE_TEMPLATE", ""),
                "PUSH_EXPIRATION_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_EXPIRATION_TITLE_TEMPLATE", ""),
                "PUSH_EXPIRATION_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_EXPIRATION_MESSAGE_TEMPLATE", ""),
                "PUSH_RENEWAL_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_RENEWAL_TITLE_TEMPLATE", ""),
                "PUSH_RENEWAL_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_RENEWAL_MESSAGE_TEMPLATE", ""),
                "PUSH_REACTIVATION_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_REACTIVATION_TITLE_TEMPLATE", ""),
                "PUSH_REACTIVATION_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_REACTIVATION_MESSAGE_TEMPLATE", ""),
                "PUSH_TRIAL_END_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_TRIAL_END_TITLE_TEMPLATE", ""),
                "PUSH_TRIAL_END_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_TRIAL_END_MESSAGE_TEMPLATE", ""),
                "PUSH_TRIAL_EXTENDED_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_TRIAL_EXTENDED_TITLE_TEMPLATE", ""),
                "PUSH_TRIAL_EXTENDED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_TRIAL_EXTENDED_MESSAGE_TEMPLATE", ""),
                "PUSH_BULK_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_BULK_TITLE_TEMPLATE", ""),
                "PUSH_BULK_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_BULK_MESSAGE_TEMPLATE", ""),
                "PUSH_MEDIA_REQUEST_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_REQUEST_TITLE_TEMPLATE", ""),
                "PUSH_MEDIA_REQUEST_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_REQUEST_MESSAGE_TEMPLATE", ""),
                "PUSH_MEDIA_PENDING_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_PENDING_TITLE_TEMPLATE", ""),
                "PUSH_MEDIA_PENDING_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_PENDING_MESSAGE_TEMPLATE", ""),
                "PUSH_MEDIA_APPROVED_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_APPROVED_TITLE_TEMPLATE", ""),
                "PUSH_MEDIA_APPROVED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_APPROVED_MESSAGE_TEMPLATE", ""),
                "PUSH_MEDIA_AVAILABLE_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_AVAILABLE_TITLE_TEMPLATE", ""),
                "PUSH_MEDIA_AVAILABLE_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_AVAILABLE_MESSAGE_TEMPLATE", ""),
                "PUSH_MEDIA_DECLINED_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_DECLINED_TITLE_TEMPLATE", ""),
                "PUSH_MEDIA_DECLINED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_DECLINED_MESSAGE_TEMPLATE", ""),
                "PUSH_MEDIA_FAILED_TITLE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_FAILED_TITLE_TEMPLATE", ""),
                "PUSH_MEDIA_FAILED_MESSAGE_TEMPLATE": DEFAULT_TEMPLATES.get("PUSH_MEDIA_FAILED_MESSAGE_TEMPLATE", ""),
                "TELEGRAM_MEDIA_REQUEST_MESSAGE_TEMPLATE": "🍿 *Novo Conteúdo Solicitado*\n\n*{title}*\n\n📝 {overview}\n\n━━━━━━━━━━━━━━━\n👤 *Usuário:* {username}\n📊 *Status:* {status}\n━━━━━━━━━━━━━━━\n\n🚀 *Acesse o pedido:*\n{media_url}",
                "WHATSAPP_MEDIA_REQUEST_MESSAGE_TEMPLATE": "🍿 *Novo Conteúdo Solicitado*\n\n*{title}*\n\n📝 {overview}\n\n━━━━━━━━━━━━━━━\n👤 *Usuário:* {username}\n📊 *Status:* {status}\n━━━━━━━━━━━━━━━\n\n🚀 *Acesse o pedido:*\n{media_url}",
                "DISCORD_MEDIA_REQUEST_MESSAGE_TEMPLATE": '{"embeds": [{"title": "🍿 Novo Conteúdo Solicitado", "description": "**{title}**\\n\\n📝 {overview}", "color": 10181046, "fields": [{"name": "👤 Usuário", "value": "{username}", "inline": true}, {"name": "📊 Status", "value": "{status}", "inline": true}], "url": "{media_url}"}]}',
                "WHATSAPP_EXPIRATION_MESSAGE_TEMPLATE": "Olá {name}, {greeting}!\n\nSeu acesso vence em {days} dia(s), no dia {date}.\nPlano: {plan_name}\nValor: {price}\n\nRenove aqui para não perder o acesso:\n{payment_link}",
                "WHATSAPP_RENEWAL_MESSAGE_TEMPLATE": "✅ Renovação confirmada!\n\nOlá {name}, sua assinatura foi renovada com sucesso.\nNovo vencimento: {new_date}\n\nBom entretenimento!",
                "WHATSAPP_REACTIVATION_MESSAGE_TEMPLATE": "✅ Conta reativada!\n\nOlá {name}, sua conta foi reativada.\nNovo vencimento: {new_date}\n\nUse o link abaixo para voltar a acessar:\n{invite_link}",
                "WHATSAPP_TRIAL_END_MESSAGE_TEMPLATE": "⌛ Seu período de teste terminou\n\nOlá {name}, esperamos que tenha gostado!\nPara continuar com acesso, faça sua assinatura aqui:\n{payment_link}",
                "WHATSAPP_TRIAL_EXTENDED_MESSAGE_TEMPLATE": "⏳ Período de teste estendido\n\nOlá {name}, seu período de teste no {server_name} foi estendido.\nAgora ele vai até {new_date}.\n\nBom entretenimento!",
                "WHATSAPP_CREDENTIALS_MESSAGE_TEMPLATE": "🔑 Acesso restaurado\n\nOlá {name}, sua conta no {server_name} foi criada novamente, por isso a senha mudou.\n\nUsuário: {new_username}\nSenha: {new_password}\n\nEntre em {invite_link} e troque a senha assim que puder.",
                "WHATSAPP_PASSWORD_RESET_MESSAGE_TEMPLATE": "🔑 Redefinir a senha\n\nOlá {name}, você pediu para redefinir a senha dsua conta no {server_name}.\n\nAbra este link e escolha uma nova:\n{reset_link}\n\nVale {reset_minutes} minutos e só pode ser usado uma vez. Se não foi você, ignore esta mensagem.",
                "WHATSAPP_BULK_MESSAGE_TEMPLATE": "📢 Aviso do servidor\n\nOlá {name},\n\n{message}",
                "WEBHOOK_EXPIRATION_MESSAGE_TEMPLATE": '{"content": "Atenção: O acesso de {username} expira em {days} dias. Para renovar, acesse: {payment_link}"}',
                "WEBHOOK_RENEWAL_MESSAGE_TEMPLATE": '{"content": "✅ A assinatura de {username} foi renovada. Novo vencimento: {new_date}."}',
                "WEBHOOK_REACTIVATION_MESSAGE_TEMPLATE": '{"content": "✅ A assinatura de {username} foi reativada. Novo vencimento: {new_date}. Acesse o servidor: {invite_link}"}',
                "WEBHOOK_TRIAL_END_MESSAGE_TEMPLATE": '{"content": "O período de teste para {username} terminou. Para renovar, acesse: {payment_link}"}',
                "WEBHOOK_TRIAL_EXTENDED_MESSAGE_TEMPLATE": '{"content": "⏳ O período de teste de {username} foi estendido até {new_date}."}',
                "WEBHOOK_CREDENTIALS_MESSAGE_TEMPLATE": '{"content": "A conta de {username} foi criada novamente no servidor. Usuário: {new_username} — Senha: {new_password}"}',
                "WEBHOOK_PASSWORD_RESET_MESSAGE_TEMPLATE": '{"content": "{username} pediu para redefinir a senha. Link válido {reset_minutes} min: {reset_link}"}',
                "WEBHOOK_BULK_MESSAGE_TEMPLATE": '{"phone": "{phone_number}@s.whatsapp.net", "message": "{message}"}',
                "TELEGRAM_EXPIRATION_MESSAGE_TEMPLATE": "Olá {name}, {greeting}!\n\nEste é um lembrete de que sua fatura está com o vencimento próximo.\nVencimento: *{date}*\nValor: *{price}*\nPlano: *{plan_name}*\nAcesso: `{email}`\n\nNa data do vencimento o sistema poderá bloquear o acesso. Para evitar a interrupção, realize o pagamento clicando no botão abaixo:",
                "TELEGRAM_RENEWAL_MESSAGE_TEMPLATE": "✅ *Renovação Confirmada*\n\nOlá {name}!\nSua assinatura foi renovada com sucesso.\nNovo vencimento: *{new_date}*.",
                "TELEGRAM_REACTIVATION_MESSAGE_TEMPLATE": "✅ *Conta Reativada*\n\nOlá {name}!\nSua assinatura foi renovada e sua conta reativada com sucesso.\nNovo vencimento: *{new_date}*\n\nPara voltar a acessar, use o link abaixo:\n{invite_link}",
                "TELEGRAM_TRIAL_END_MESSAGE_TEMPLATE": "⌛ *Fim do Período de Teste*\n\n{name}, seu período de teste terminou.\nPara manter seu acesso, realize a renovação no botão abaixo:",
                "TELEGRAM_TRIAL_EXTENDED_MESSAGE_TEMPLATE": "⏳ *Período de Teste Estendido*\n\nOlá {name}!\nSeu período de teste no {server_name} foi estendido.\nAgora ele vai até *{new_date}*.\n\nBom entretenimento!",
                "TELEGRAM_CREDENTIALS_MESSAGE_TEMPLATE": "🔑 *Acesso Restaurado*\n\nOlá {name}!\nSua conta no {server_name} foi criada novamente, por isso a senha mudou.\n\nUsuário: `{new_username}`\nSenha: `{new_password}`\n\nEntre em {invite_link} e troque a senha assim que puder.",
                "TELEGRAM_PASSWORD_RESET_MESSAGE_TEMPLATE": "🔑 *Redefinir a senha*\n\nOlá {name}!\nVocê pediu para redefinir a senha dsua conta no {server_name}.\n\nAbra este link e escolha uma nova:\n{reset_link}\n\nO link vale {reset_minutes} minutos e só pode ser usado uma vez. Se não foi você, ignore esta mensagem — nada muda até alguém abrir o link.",
                "TELEGRAM_BULK_MESSAGE_TEMPLATE": "📢 *Aviso do Servidor*\n\nOlá {name},\n\n{message}",
                "DISCORD_EXPIRATION_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Aviso de Vencimento", "description": "Olá **{username}**! 👋\\n\\nSeu acesso ao **{server_name}** está prestes a expirar em **{days} dia(s)**, no dia **{date}**.\\n\\nPara evitar a interrupção do serviço, por favor, [clique aqui para renovar]({payment_link}).", "color": 16776960}]}',
                "DISCORD_RENEWAL_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Renovação Confirmada!", "description": "Olá **{username}**! ✅\\n\\nSua assinatura foi renovada com sucesso. Seu novo vencimento é em **{new_date}**.\\n\\nObrigado e aproveite!", "color": 65280}]}',
                "DISCORD_REACTIVATION_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Conta Reativada!", "description": "Olá **{username}**! ✅\\n\\nSua assinatura foi reativada com sucesso. Seu novo vencimento é em **{new_date}**.\\n\\n[Clique aqui para voltar a acessar]({invite_link})", "color": 65280}]}',
                "DISCORD_TRIAL_END_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Período de Teste Terminou", "description": "Olá **{username}**! ⌛\\n\\nSeu período de teste gratuito terminou. Para continuar com acesso, por favor, [clique aqui para renovar]({payment_link}).", "color": 16711680}]}',
                "DISCORD_TRIAL_EXTENDED_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Período de Teste Estendido", "description": "Olá **{username}**! ⏳\\n\\nSeu período de teste no **{server_name}** foi estendido e agora vai até **{new_date}**.", "color": 16753920}]}',
                "DISCORD_CREDENTIALS_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Acesso Restaurado", "description": "Olá **{username}**! 🔑\\n\\nSua conta no **{server_name}** foi criada novamente, por isso a senha mudou.\\n\\nUsuário: `{new_username}`\\nSenha: `{new_password}`\\n\\nTroque a senha assim que puder.", "color": 3447003}]}',
                "DISCORD_PASSWORD_RESET_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Redefinir a senha", "description": "Olá **{username}**! 🔑\\n\\nVocê pediu para redefinir a senha dsua conta no **{server_name}**.\\n\\n[Clique aqui para escolher uma nova]({reset_link})\\n\\nO link vale {reset_minutes} minutos e só pode ser usado uma vez. Se não foi você, ignore esta mensagem.", "color": 3447003}]}',
                "DISCORD_BULK_MESSAGE_TEMPLATE": '{"content": "<@{discord_user_id}>", "embeds": [{"title": "Aviso do Servidor", "description": "{message}", "color": 3447003}]}',
            }
            for key, default_value in message_template_defaults.items():
                current_value = config.get(key)
                if not current_value or not str(current_value).strip():
                    if key in config and config[key] != default_value:
                        logger.warning(f"Config '{key}' estava em branco. Restaurando o template padrão.")
                    config[key] = default_value
                    config_was_modified = True

            # Persiste no disco qualquer valor que tenha sido preenchido/corrigido nesta migração,
            # para que a correção não precise ser refeita a cada arranque.
            if desativar_autoatendimento_sem_agente(config) or config_was_modified:
                save_app_config(config)

            log_file_path = config.get("LOG_FILE")
            if log_file_path and not os.path.isabs(log_file_path):
                config["LOG_FILE"] = os.path.join(CONFIG_DIR, os.path.basename(log_file_path))
                logger.debug(f"Caminho do ficheiro de log relativo detetado. Convertido para: {config['LOG_FILE']}")

            return config
        except (json.JSONDecodeError, IOError) as e:
            logger.error(f"Erro ao carregar o ficheiro de configuração: {e}")
            # Retorna uma configuração mínima de emergência
            return {"SECRET_KEY": secrets.token_hex(16)}

def save_app_config(new_config):
    """Salva a nova configuração no config.json.

    🛡️ O ficheiro fica com permissões 0600 a cada gravação, e não só quando é
    criado: guarda a SECRET_KEY, o token do Plex, a chave de administrador do
    Jellyfin e as credenciais dos gateways de pagamento, tudo em texto puro. Sem
    isto nascia com o que o umask ditasse — normalmente legível por qualquer
    conta com acesso ao volume.
    """
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(new_config, f, indent=4)
        proteger_ficheiro(CONFIG_FILE)
        return True
    except IOError as e:
        logger.error(f"Não foi possível salvar a configuração em {CONFIG_FILE}: {e}")
        return False

def is_configured():
    """Verifica se a aplicação já foi configurada."""
    config = load_or_create_config()
    return config.get("IS_CONFIGURED", False)