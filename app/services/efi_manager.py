# app/services/efi_manager.py

import os
import logging
from typing import Dict, Any, Optional

from efipay import EfiPay
from efipay.exceptions import CertificateError, EndpointError, UnauthorizedError
from gevent import Timeout
from flask_babel import gettext as _

from .pix import validade
from ..config import load_or_create_config
from ..utils.log_sanitizer import mask_token, mask_secret, mask_url_credentials

logger = logging.getLogger(__name__)

class EfiManager:
    """
    Gere a integração com a API de pagamentos da Efí (antiga Gerencianet)
    para geração e consulta de cobranças PIX.
    """
    def __init__(self, data_manager):
        self.data_manager = data_manager
        self.config = None
        self.efi: Optional[EfiPay] = None
        self.reload_credentials()

    def reload_credentials(self) -> None:
        """Recarrega as configurações e reinicializa o cliente da API Efí."""
        self.config = load_or_create_config()

        # 🐛 Mesma correção aplicada à BPIX: verificar PRIMEIRO se a integração está
        # ativada. Sem isto, uma instalação com a Efí desativada mas com credenciais
        # antigas guardadas continuava a inicializar o cliente e a escrever no log
        # "credenciais carregadas com sucesso" — sugerindo que o gateway estava a
        # funcionar quando na verdade não está em uso. Também evita o custo de
        # instanciar o cliente e de validar o certificado sem necessidade.
        is_enabled = self.config.get("EFI_ENABLED", False)
        if isinstance(is_enabled, str):
            is_enabled = is_enabled.lower() in ['true', '1', 't', 'y', 'yes']

        if not is_enabled:
            self.efi = None
            logger.debug("Efí está desativada nas configurações. Inicialização ignorada.")
            return

        client_id = self.config.get('EFI_CLIENT_ID')
        client_secret = self.config.get('EFI_CLIENT_SECRET')
        certificate = self.config.get('EFI_CERTIFICATE')
        sandbox = self.config.get('EFI_SANDBOX', True)
        
        if all([client_id, client_secret, certificate]):
            # 🛡️ PROTEÇÃO: Verifica se o arquivo do certificado existe no disco antes de avançar
            if not os.path.exists(str(certificate)):
                logger.error(f"Falha de Configuração: Certificado Efí não encontrado no caminho especificado: '{certificate}'")
                self.efi = None
                return

            credentials = {
                'client_id': client_id,
                'client_secret': client_secret,
                'certificate': certificate,
                'sandbox': sandbox
            }
            try:
                self.efi = EfiPay(credentials)
                logger.info("Credenciais da Efí carregadas e cliente inicializado com sucesso.")
            except Exception as e:
                logger.error(f"Falha ao inicializar o cliente Efí com as credenciais fornecidas: {e}")
                self.efi = None
        else:
            logger.warning("Credenciais da Efí incompletas. O serviço PIX Efí está desativado.")
            self.efi = None

    def check_status(self) -> Dict[str, str]:
        """Verifica o status da configuração da Efí."""
        config = load_or_create_config()
        if not config.get("EFI_ENABLED"):
            return {"status": "DISABLED", "message": _("Desativado nas configurações do sistema.")}
        
        if self.efi:
            return {"status": "ONLINE", "message": _("Serviço ativo e credenciais configuradas.")}
        
        return {"status": "OFFLINE", "message": _("Serviço ativado, mas as credenciais são inválidas ou estão ausentes.")}

    def configure_webhook(self) -> None:
        """Configura a URL de Webhook na API da Efí para receber notificações de pagamento."""
        if not self.efi:
            logger.warning("Configuração de webhook ignorada: Cliente Efí não inicializado.")
            return

        pix_key = self.config.get("EFI_PIX_KEY")
        app_base_url = self.config.get("APP_BASE_URL", "").rstrip('/')
        use_mtls = self.config.get("EFI_USE_MTLS", True)
        hmac_secret = self.config.get("EFI_WEBHOOK_HMAC_SECRET")

        if not pix_key or not app_base_url:
            logger.warning("Configuração de webhook ignorada: 'Chave PIX' ou 'URL Base da Aplicação' ausentes.")
            return
        
        if "localhost" in app_base_url or "127.0.0.1" in app_base_url:
            logger.critical(
                "ALERTA CRÍTICO: A 'URL Base da Aplicação' está configurada como local (%s). "
                "A Efí não conseguirá enviar notificações de pagamento. Configure um domínio público acessível.",
                app_base_url
            )
            return

        try:
            # Constrói a URL do Webhook manualmente para evitar problemas de contexto com url_for
            base_webhook_url = f"{app_base_url}/api/payments/webhook/efi"
            headers = {}
            
            if use_mtls:
                headers['x-skip-mtls-checking'] = 'false'
                webhook_url = f"{base_webhook_url}?ignorar="
            else:
                headers['x-skip-mtls-checking'] = 'true'
                if hmac_secret:
                    webhook_url = f"{base_webhook_url}?hmac={hmac_secret}&ignorar="
                else:
                    logger.error("Configuração Insegura: mTLS está desativado mas nenhum HMAC Secret foi definido. Webhook não configurado.")
                    return

            params = {'chave': pix_key}
            body = {'webhookUrl': webhook_url}
            
            # 🔒 Nem a chave PIX (que pode ser um CPF, telemóvel ou email) nem o
            # segredo HMAC podem ir para o log: os ficheiros de log são
            # frequentemente partilhados em pedidos de suporte. Registamos apenas
            # o URL base, sem a query string que transporta o segredo.
            logger.info(f"A registar Webhook na Efí para a chave {mask_secret(pix_key)}. URL destino: {base_webhook_url}")
            self.efi.pix_config_webhook(params=params, body=body, headers=headers)
            logger.info("Webhook da Efí configurado com sucesso.")
            
        except Exception as e:
            logger.error("Falha ao registrar o webhook Efí (%s).", type(e).__name__)

    def create_pix_charge(self, user_info: Dict[str, Any], price: float, screens: int, coupon_code: Optional[str] = None, *,
                          referral_credit_used=0.0, is_proration=False) -> Dict[str, Any]:
        """Gera uma cobrança PIX imediata (QR Code e Copia/Cola)."""
        if not self.efi:
            return {"success": False, "not_sent": True, "message": _("O provedor de pagamentos Efí não está disponível no momento.")}
        
        app_title = self.config.get("APP_TITLE", "Painel Plex")
        username = user_info.get('username', 'Desconhecido')
        service_desc = f"Renovação - {screens} Tela(s)" if screens > 0 else "Renovação - Plano Padrão"

        body = {
            "calendario": {
                "expiracao": 1200  # 20 minutos de validade
            },
            "valor": {
                "original": f"{price:.2f}"
            },
            "chave": self.config.get("EFI_PIX_KEY"),
            "solicitacaoPagador": f"{app_title}: {username}",
            "infoAdicionais": [
                {"nome": "Servico", "valor": service_desc},
                {"nome": "Utilizador", "valor": username}
            ]
        }
        
        txid = user_info['operation_id']
        # O SDK não define timeout nos requests. No servidor gevent a espera
        # precisa terminar sem perder o txid que já foi reservado no banco.
        with Timeout(15, TimeoutError()):
            response = self.efi.pix_create_charge(params={'txid': txid}, body=body)
        if isinstance(response, (CertificateError, EndpointError, UnauthorizedError)):
            return dict(success=False, not_sent=True, message=_("O provedor Efí está indisponível."))
        if isinstance(response, dict) and response.get('status') in (400, 401, 403, 422):
            return dict(success=False, rejected=True)
        if not isinstance(response, dict) or response.get('txid') != txid:
            return {"success": False}
        code = response.get('pixCopiaECola')
        loc = (response.get('loc') or {}).get('id')
        if not code and loc:
            code = self.pix_copia_e_cola(loc)
        return dict(success=True, txid=txid, pix_copy_paste=code, expires_at=validade(response))

    def pix_copia_e_cola(self, loc):
        with Timeout(10, TimeoutError()):
            return self.efi.pix_generate_qrcode(params={'id': loc}).get('qrcode')

    def detail_pix_charge(self, txid: str) -> Dict[str, Any]:
        """
        Consulta o status atual de uma cobrança PIX na API da Efí pelo seu TXID.
        """
        if not self.efi:
            return {"success": False, "message": "Cliente Efí não inicializado."}
        
        try:
            with Timeout(10, TimeoutError()):
                response = self.efi.pix_detail_charge(params={'txid': txid})
            
            if not isinstance(response, dict):
                logger.error(f"Efí: Resposta inválida ao consultar detalhes do TXID {mask_token(txid)}.")
                return {"success": False, "message": "Resposta inválida da API da Efí."}
                
            return {"success": True, "data": response}
            
        except Exception as e:
            logger.error(f"Efí: Falha ao tentar consultar o status do TXID {mask_token(txid)} ({type(e).__name__})")
            return {"success": False, "message": str(e)}
