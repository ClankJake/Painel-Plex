# app/services/referral_manager.py

import logging
import math
import secrets

from flask_babel import gettext as _
from sqlalchemy.exc import IntegrityError

from ..config import load_or_create_config

logger = logging.getLogger(__name__)

# Alfabeto sem caracteres ambíguos (0/O, 1/I/L) — os códigos são partilhados
# por voz/WhatsApp e escritos à mão, por isso evitamos confusões.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 8


def normalizar_codigo(valor):
    # A coluna histórica aceita até 16 caracteres, incluindo dígitos ambíguos.
    if not isinstance(valor, str):
        return None
    codigo = valor.strip()
    if not 1 <= len(codigo) <= 16 or not codigo.isascii() or not codigo.isalnum():
        return None
    return codigo.upper()


class ReferralManager:
    """
    Sistema "Indique e Ganhe": cada utilizador tem um código próprio; quando
    alguém se regista com esse código e efetua o PRIMEIRO pagamento, quem indicou
    recebe automaticamente a recompensa configurada pelo administrador.

    Duas modalidades de recompensa (escolhidas nas Configurações):
      • 'days'   → dias grátis somados diretamente ao vencimento de quem indicou.
      • 'credit' → crédito em dinheiro, abatido automaticamente na próxima renovação.
    """

    def __init__(self, data_manager, subscription_manager=None, notifier_manager=None):
        self.data_manager = data_manager
        self.subscription_manager = subscription_manager
        self.notifier_manager = notifier_manager

    # ------------------------------------------------------------------
    # CÓDIGOS
    # ------------------------------------------------------------------

    def _generate_code(self):
        return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))

    def get_or_create_code(self, media_user_id, max_attempts=10):
        """
        Devolve o código de referência do utilizador, criando-o na primeira vez
        que é pedido (geração preguiçosa — não precisamos de gerar códigos para
        utilizadores que nunca vão usar a funcionalidade).

        A gravação é feita com um UPDATE condicional ("só se ainda não tiver
        código"), e não com uma leitura seguida de escrita: dois pedidos em
        paralelo — dois separadores abertos na página da conta, por exemplo —
        geravam dois códigos diferentes e o segundo apagava o primeiro, deixando
        a circular um link que já não pertencia a ninguém.
        """
        profile = self.data_manager.get_user_profile(media_user_id)
        if not profile:
            return None

        existing = profile.get('referral_code')
        if existing:
            return existing

        for _attempt in range(max_attempts):
            code = self._generate_code()
            try:
                stored = self.data_manager.set_user_referral_code(media_user_id, code)
            except IntegrityError:
                # Colisão com o código de outro utilizador (índice único): tenta outro.
                logger.debug("[Referral] Colisão de código. Gerando outro.")
                continue

            if stored:
                if stored == code:
                    logger.info(f"[Referral] Código gerado para o utilizador ID {media_user_id}.")
                return stored

        logger.error(f"[Referral] Não foi possível gerar um código único para o utilizador ID {media_user_id}.")
        return None

    # ------------------------------------------------------------------
    # REGISTO DA INDICAÇÃO
    # ------------------------------------------------------------------

    def register_referral(self, new_user_id, referral_code):
        """
        Associa um utilizador recém-criado a quem o indicou. Não paga nada ainda —
        a recompensa só é atribuída quando o indicado efetuar o primeiro pagamento
        (ver 'reward_referrer_on_payment'), para evitar que se criem contas falsas
        só para gerar recompensas.
        """
        config = load_or_create_config()
        if not config.get("REFERRAL_ENABLED", False):
            return {"success": False, "message": _("O sistema de indicações está desativado.")}

        codigo = normalizar_codigo(referral_code)
        if not codigo:
            return {"success": False, "message": _("Informe um código de indicação válido.")}

        referrer = self.data_manager.get_user_profile_by_referral_code(codigo)
        if not referrer:
            return {"success": False, "message": _("Código de indicação inválido.")}

        referrer_id = referrer.get('media_user_id')

        if str(referrer_id) == str(new_user_id):
            logger.warning(f"[Referral] Tentativa de auto-indicação bloqueada (ID {new_user_id}).")
            return {"success": False, "message": _("Não pode usar o seu próprio código de indicação.")}

        profile = self.data_manager.get_user_profile(new_user_id)
        if not profile:
            return {"success": False, "message": _("Usuário não encontrado.")}

        # Só se aceita uma indicação por utilizador, e apenas se ainda não tiver uma.
        if profile.get('referred_by'):
            return {"success": False, "message": _("Este usuário já foi indicado por alguém.")}

        # 🛡️ O programa premeia quem TRAZ assinantes novos. Sem esta verificação,
        # um cliente antigo podia introduzir o código de um amigo a qualquer
        # momento e fazer com que a sua própria renovação seguinte — que já ia
        # acontecer de qualquer forma — pagasse uma recompensa a alguém.
        if self.data_manager.user_has_completed_payment(new_user_id):
            logger.info(
                f"[Referral] Indicação recusada: o utilizador ID {new_user_id} já tem pagamentos confirmados."
            )
            return {
                "success": False,
                "message": _("Os códigos de indicação só podem ser usados antes da primeira assinatura."),
            }

        if not self.data_manager.vincular_indicacao(new_user_id, referrer_id):
            return {"success": False, "message": _("Esta conta não pode usar essa indicação.")}

        logger.info(f"[Referral] Utilizador ID {new_user_id} foi indicado por '{referrer.get('username')}' (ID {referrer_id}).")
        return {"success": True, "referrer_username": referrer.get('username')}

    # ------------------------------------------------------------------
    # RECOMPENSA
    # ------------------------------------------------------------------

    def reward_referrer_on_payment(self, paying_user_id):
        """
        Chamado quando um pagamento é confirmado. Se este utilizador foi indicado
        por alguém e a recompensa ainda não foi paga, atribui-a a quem o indicou.

        Falha sempre em silêncio (devolvendo um dicionário) em vez de lançar: um
        problema no sistema de indicações nunca pode impedir a confirmação de um
        pagamento legítimo.
        """
        try:
            config = load_or_create_config()
            if not config.get("REFERRAL_ENABLED", False):
                return {"success": False, "rewarded": False}

            profile = self.data_manager.get_user_profile(paying_user_id)
            if not profile:
                return {"success": False, "rewarded": False}

            referrer_id = profile.get('referred_by')
            if not referrer_id:
                return {"success": True, "rewarded": False}

            # 🛡️ Só a PRIMEIRA compra do indicado gera recompensa.
            if profile.get('referral_rewarded'):
                return {"success": True, "rewarded": False, "message": "Recompensa já atribuída anteriormente."}

            referrer_profile = self.data_manager.get_user_profile(referrer_id)
            if not referrer_profile:
                logger.warning(f"[Referral] Quem indicou (ID {referrer_id}) já não tem perfil. Indicação ignorada.")
                return {"success": False, "rewarded": False}

            # O pagamento do indicador libera as indicações que ficaram retidas.
            if not self._ja_pagou(referrer_id):
                if not self.data_manager.user_has_completed_payment(paying_user_id, assinatura_paga=True):
                    return {"success": True, "rewarded": False}
                logger.info(
                    f"[Referral] Recompensa de '{referrer_profile.get('username')}' fica retida: "
                    "ele ainda não tem nenhum pagamento confirmado. Será entregue quando pagar."
                )
                return {"success": True, "rewarded": False, "retida": True, "referrer_id": referrer_id}

            limite = int(config.get("REFERRAL_MAX_REWARDS_PER_USER", 0) or 0)
            tipo = config.get("REFERRAL_REWARD_TYPE", "days")
            if limite < 0 or tipo not in ("credit", "days"):
                return {"success": False, "rewarded": False}

            if tipo == "credit":
                valor = round(float(config.get("REFERRAL_REWARD_CREDIT", 0) or 0), 2)
                if not math.isfinite(valor) or valor <= 0:
                    return {"success": True, "rewarded": False}
                entregue = self.data_manager.entregar_recompensa(
                    paying_user_id, referrer_id, limite, credito=valor
                )
                reward_desc = f"R$ {valor:.2f}"
            else:
                dias = int(config.get("REFERRAL_REWARD_DAYS", 0) or 0)
                if dias <= 0:
                    return {"success": True, "rewarded": False}
                if not self.subscription_manager:
                    return {"success": False, "rewarded": False}
                entregue = self.subscription_manager.add_days_to_subscription(
                    referrer_id, dias, indicado=paying_user_id, limite=limite
                )
                reward_desc = _("%(days)d dia(s) grátis", days=dias)

            if entregue is None:
                return {"success": True, "rewarded": False}

            # Notifica quem indicou.
            try:
                self.data_manager.create_notification(
                    message=_("A sua indicação de %(username)s foi confirmada! Recebeu %(reward)s.",
                              username=profile.get('username', ''), reward=reward_desc),
                    category='success', link="/account", media_user_id=referrer_id
                )
            except Exception as e:
                logger.warning(f"[Referral] Não foi possível notificar quem indicou: {e}")

            return {"success": True, "rewarded": True, "reward": reward_desc, "referrer_id": referrer_id}

        except Exception as e:
            logger.error(f"[Referral] Falha ao processar a recompensa de indicação: {e}", exc_info=True)
            return {"success": False, "rewarded": False}

    def _ja_pagou(self, media_user_id):
        """Esta pessoa já tem algum pagamento confirmado?

        ⚠️ É esta a pergunta, e não "está em teste". As duas quase sempre
        coincidem, mas a que interessa é a do PAGAMENTO, porque é ela que a
        mensagem promete ("liberado quando você fizer o pagamento") e porque
        quem recebeu acesso à mão, sem nunca pagar, está exatamente na mesma
        situação de quem está em teste. Uma renovação por cupom de 100% conta:
        ela grava um pagamento de valor 0, que é passar pelo fluxo na mesma.
        """
        return bool(self.data_manager.user_has_completed_payment(media_user_id))

    def liberar_recompensas_retidas(self, referrer_id):
        """Entrega as recompensas que ficaram à espera de este utilizador pagar.

        🎁 É a segunda metade do `reward_referrer_on_payment`, e corre no mesmo
        momento — um pagamento confirmado. A diferença é o PAPEL de quem paga:
        ali ele é o INDICADO (e quem recebe é outra pessoa), aqui ele é o
        INDICADOR, e o que se procura é o que ele já ganhou enquanto ainda não
        podia receber.

        Uma retida é um indicado com `referral_rewarded` a FALSO que já tem
        pagamento confirmado — a mesma condição que `reward_referrer_on_payment`
        usou para decidir reter. Não há tabela nova: o estado já estava lá.
        """
        entregues = []
        try:
            config = load_or_create_config()
            if not config.get("REFERRAL_ENABLED", False):
                return {"success": False, "entregues": []}

            # ⚠️ Corre DEPOIS de o pagamento estar gravado, por isso esta
            # verificação já vê o pagamento que a acabou de desbloquear.
            if not self._ja_pagou(referrer_id):
                return {"success": True, "entregues": []}

            for indicado in self.data_manager.get_users_referred_by(referrer_id):
                if indicado.get('referral_rewarded'):
                    continue

                indicado_id = indicado.get('media_user_id')
                if not indicado.get('pagou'):
                    # Ainda não é uma recompensa: o indicado é que não pagou.
                    continue

                resultado = self.reward_referrer_on_payment(indicado_id)
                if resultado.get('rewarded'):
                    entregues.append(indicado.get('username'))

            if entregues:
                logger.info(
                    f"[Referral] Recompensas retidas entregues a {referrer_id} "
                    f"agora que ele pagou: {', '.join(str(u) for u in entregues)}."
                )
            return {"success": True, "entregues": entregues}

        except Exception as e:
            logger.error(f"[Referral] Falha ao libertar as recompensas retidas: {e}", exc_info=True)
            return {"success": False, "entregues": entregues}

    # ------------------------------------------------------------------
    # CONSULTA
    # ------------------------------------------------------------------

    def get_referral_stats(self, media_user_id):
        """Resumo do programa de indicações para o painel do utilizador."""
        config = load_or_create_config()
        profile = self.data_manager.get_user_profile(media_user_id) or {}

        referred = self.data_manager.get_users_referred_by(media_user_id)
        confirmed = [r for r in referred if r.get('referral_rewarded')]

        # 🎁 **Quem ainda não pagou não recebe já — e tem de o saber.** A
        # indicação conta e fica registada; o que espera é a entrega, até ele
        # próprio virar assinante (ver `reward_referrer_on_payment`). Sem isto,
        # a página mostrava "indicação confirmada" a alguém que não ia ver
        # recompensa nenhuma aparecer, e não havia onde perceber porquê.
        pode_receber = self._ja_pagou(media_user_id)

        limite = int(config.get("REFERRAL_MAX_REWARDS_PER_USER", 0) or 0)
        historico = []
        retidas = 0
        for pessoa in referred:
            if pessoa.get('referral_rewarded'):
                status = 'rewarded'
            elif not pessoa.get('pagou'):
                status = 'awaiting_payment'
            elif limite > 0 and len(confirmed) >= limite:
                status = 'limit_reached'
            elif not pode_receber:
                status = 'held'
                retidas += 1
            else:
                status = 'awaiting_reward'
            historico.append({"username": pessoa.get('username'), "status": status,
                              "confirmed": bool(pessoa.get('referral_rewarded'))})

        balance = round(float(profile.get('referral_credit') or 0), 2)
        # Crédito já comprometido em cobranças abertas: mostrá-lo como disponível
        # levaria o utilizador a contar duas vezes com o mesmo dinheiro.
        reserved = round(float(self.data_manager.get_reserved_referral_credit(media_user_id) or 0), 2)

        return {
            "enabled": bool(config.get("REFERRAL_ENABLED", False)),
            "code": profile.get('referral_code'),
            "pode_receber": pode_receber,
            "retidas": retidas,
            "reward_type": config.get("REFERRAL_REWARD_TYPE", "days"),
            "reward_days": int(config.get("REFERRAL_REWARD_DAYS", 0) or 0),
            "reward_credit": float(config.get("REFERRAL_REWARD_CREDIT", 0) or 0),
            "total_referred": len(referred),
            "total_confirmed": len(confirmed),
            "pending": len(referred) - len(confirmed),
            "current_credit": balance,
            "reserved_credit": reserved,
            "available_credit": round(max(0.0, balance - reserved), 2),
            "max_rewards": limite,
            "referred_users": historico,
        }

    def consume_credit(self, media_user_id, amount):
        """
        Abate crédito de indicações do saldo do utilizador (usado ao aplicar o
        desconto numa renovação). Devolve o valor efetivamente consumido, que
        nunca excede o saldo disponível.
        """
        used = float(self.data_manager.consume_referral_credit(media_user_id, amount) or 0)
        if used > 0:
            logger.info(f"[Referral] Crédito de R$ {used:.2f} usado pelo utilizador ID {media_user_id}.")
        return used
