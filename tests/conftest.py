# tests/conftest.py
"""
Configuração partilhada dos testes.

⚠️ IMPORTANTE: este ficheiro redireciona o diretório de configuração através da
variável de ambiente ``PAINEL_PLEX_CONFIG_DIR`` **antes** de qualquer módulo da
aplicação ser importado. Sem isto, correr os testes escreveria por cima do
``config/config.json`` e da base de dados reais de quem está a desenvolver.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

# --- Isolamento total do ambiente -----------------------------------------
# O diretório é criado aqui (e não numa fixture) porque `app.config` lê a
# variável de ambiente no momento do import.
ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

_TEST_CONFIG_DIR = tempfile.mkdtemp(prefix="painel-plex-tests-")
os.environ["PAINEL_PLEX_CONFIG_DIR"] = _TEST_CONFIG_DIR
# Fuso fixo: várias rotinas usam a hora local e os resultados têm de ser iguais
# na máquina do programador e no CI.
os.environ["TZ"] = "UTC"
# Chave previsível para as sessões de teste — nunca é um segredo real.
os.environ.setdefault("SECRET_KEY", "chave-de-teste-nao-secreta")


def pytest_sessionfinish(session, exitstatus):
    """Remove o diretório temporário no fim da execução."""
    shutil.rmtree(_TEST_CONFIG_DIR, ignore_errors=True)


@pytest.fixture(scope="session")
def config_dir():
    """Caminho do diretório de configuração usado pelos testes."""
    return Path(_TEST_CONFIG_DIR)


@pytest.fixture(scope="session")
def app():
    """
    Instância única da aplicação Flask.

    É de âmbito 'session' porque `create_app()` regista blueprints e extensões
    globais (que só podem ser inicializadas uma vez por processo). O isolamento
    entre testes é garantido pelas fixtures `db_session` e `config_file`.
    """
    from app import create_app
    from app.extensions import db

    application = create_app()
    application.config.update(TESTING=True, SERVER_NAME="localhost")

    with application.app_context():
        db.create_all()

    yield application

    with application.app_context():
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def app_context(app):
    """Contexto de aplicação ativo (necessário para o SQLAlchemy e o Babel)."""
    with app.app_context():
        yield app


@pytest.fixture()
def db_session(app_context):
    """
    Sessão da base de dados limpa: no fim de cada teste todas as tabelas são
    esvaziadas, para que a ordem dos testes nunca influencie o resultado.
    """
    from app.extensions import db

    yield db.session

    db.session.rollback()
    for table in reversed(db.metadata.sorted_tables):
        db.session.execute(table.delete())
    db.session.commit()
    db.session.remove()


@pytest.fixture()
def client(app):
    """Cliente HTTP de teste."""
    return app.test_client()


@pytest.fixture()
def config_file(config_dir):
    """
    Devolve uma função `set_config(**valores)` que escreve no config.json usado
    pelos testes. O ficheiro original é reposto no fim, mesmo se o teste falhar.
    """
    from app import config as config_module

    path = Path(config_module.CONFIG_FILE)
    original = path.read_bytes() if path.exists() else None

    def set_config(**values):
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        current.update(values)
        path.write_text(json.dumps(current, indent=4), encoding="utf-8")
        return current

    yield set_config

    if original is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(original)


@pytest.fixture()
def data_manager(db_session):
    """DataManager ligado à base de dados de teste."""
    from app.services.data_manager import DataManager

    return DataManager()


def _id(valor):
    """A identidade como o DataManager real a guarda: texto normalizado.

    🐛 Este duplo convertia os IDs para inteiro. Desde que a identidade passou a
    ser texto (para caber um GUID do Jellyfin), isso fazia o duplo comportar-se
    de forma diferente do real — e rebentava com qualquer ID não numérico.
    """
    from app.utils.identity import normalize_user_id

    return normalize_user_id(valor)


class FakeDataManager:
    """
    Substituto em memória do DataManager, para testar a lógica de negócio dos
    serviços (preços, indicações) sem tocar na base de dados.
    """

    def __init__(self, profiles=None, coupons=None, used_coupons=None, blocked=None,
                 paid_users=None, reserved_credit=None, reserved_coupons=None,
                 pending_coupon_charges=None):
        # As chaves são normalizadas à entrada: um teste que semeie o duplo com
        # `{1: {...}}` tem de encontrar o mesmo perfil ao pedir "1" ou 1, tal
        # como acontece com o DataManager real.
        self.profiles = {_id(k): v for k, v in (profiles or {}).items()}
        self.coupons = coupons or {}
        self.used_coupons = {(_id(u), c) for u, c in (used_coupons or [])}
        self.blocked = {_id(k): v for k, v in (blocked or {}).items()}
        # Utilizadores com pagamentos já confirmados e crédito preso em cobranças
        # abertas — ambos entram nas regras do programa de indicações.
        self.paid_users = {_id(u) for u in (paid_users or [])}
        self.reserved_credit = {_id(k): v for k, v in (reserved_credit or {}).items()}
        # Cupões "presos" em cobranças geradas e ainda por pagar: {codigo: nº} e
        # os pares (utilizador, codigo) com uma cobrança aberta.
        self.reserved_coupons = reserved_coupons or {}
        self.pending_coupon_charges = {(_id(u), c) for u, c in (pending_coupon_charges or [])}
        self.achievements = {}
        self.notifications = []
        self.terminations = []

    # --- Perfis ---
    def get_user_profile(self, media_user_id):
        return self.profiles.get(_id(media_user_id))

    def set_user_profile(self, media_user_id, profile_data):
        profile = self.profiles.setdefault(_id(media_user_id), {"media_user_id": _id(media_user_id)})
        profile.update(profile_data)
        return profile

    def get_private_user_ids(self):
        return {uid for uid, profile in self.profiles.items() if profile.get("hide_from_leaderboard")}

    def get_user_profiles_by_id(self, media_user_ids):
        # As chaves saem como texto, tal como no DataManager real — era o
        # último int() que restava neste duplo, e fazia o filtro de privacidade
        # das recomendações parecer estragado quando não estava.
        return {
            _id(user_id): self.profiles[_id(user_id)]
            for user_id in media_user_ids
            if _id(user_id) in self.profiles
        }

    def get_user_profile_by_email(self, email):
        if not email:
            return None
        alvo = str(email).strip().lower()
        for profile in self.profiles.values():
            if (profile.get("email") or "").lower() == alvo:
                return profile
        return None

    def get_user_profile_by_username(self, username):
        if not username:
            return None
        alvo = str(username).strip().lower()
        for profile in self.profiles.values():
            if (profile.get("username") or "").lower() == alvo:
                return profile
        return None

    def pode_indicar(self, media_user_id):
        perfil = self.get_user_profile(media_user_id) or {}
        return (bool(perfil) and (not perfil.get("trial_end_date") or bool(perfil.get("expiration_date")))
                and self.user_has_completed_payment(media_user_id, assinatura_paga=True))

    def get_user_profile_by_referral_code(self, code):
        for profile in self.profiles.values():
            if ((profile.get("referral_code") or "").upper() == str(code).strip().upper()
                    and self.pode_indicar(profile["media_user_id"])):
                return profile
        return None

    def get_all_trial_users(self):
        """Os perfis com data de fim de teste, como a consulta real os devolve."""
        return {
            k: v for k, v in self.profiles.items()
            if (v.get("trial_end_date") or "") != ""
        }

    def get_users_referred_by(self, media_user_id):
        return [dict(p, pagou=self.user_has_completed_payment(p["media_user_id"]))
                for p in self.profiles.values() if _id(p.get("referred_by")) == _id(media_user_id)]

    # --- Indicações (equivalentes em memória das operações atómicas) ---
    def set_user_referral_code(self, media_user_id, code):
        if not self.pode_indicar(media_user_id):
            return None
        profile = self.profiles.setdefault(_id(media_user_id), {"media_user_id": _id(media_user_id)})
        if not profile.get("referral_code"):
            profile["referral_code"] = code
        return profile["referral_code"]

    def add_referral_credit(self, media_user_id, amount):
        valor = round(float(amount or 0), 2)
        if valor <= 0:
            return 0.0
        profile = self.profiles.setdefault(_id(media_user_id), {"media_user_id": _id(media_user_id)})
        profile["referral_credit"] = round(float(profile.get("referral_credit") or 0) + valor, 2)
        return valor

    def consume_referral_credit(self, media_user_id, amount):
        profile = self.profiles.get(_id(media_user_id))
        if not profile:
            return 0.0
        disponivel = float(profile.get("referral_credit") or 0)
        usado = min(disponivel, max(0.0, float(amount or 0)))
        if usado > 0:
            profile["referral_credit"] = round(disponivel - usado, 2)
        return usado

    def get_reserved_referral_credit(self, media_user_id, exclude_txid=None):
        return float(self.reserved_credit.get(_id(media_user_id), 0.0))

    def get_available_referral_credit(self, media_user_id):
        perfil = self.get_user_profile(media_user_id) or {}
        return max(0.0, perfil.get('referral_credit', 0) - self.get_reserved_referral_credit(media_user_id))

    def vincular_indicacao(self, indicado, indicador):
        if not self.pode_indicar(indicador):
            return False
        atual = indicador
        vistos = {_id(indicado)}
        while atual is not None:
            if _id(atual) in vistos:
                return False
            vistos.add(_id(atual))
            atual = self.profiles[_id(atual)].get("referred_by")

        self.profiles[_id(indicado)].update(referred_by=indicador, referral_rewarded=False)
        return True

    def entregar_recompensa(self, indicado, indicador, limite, *, credito=None, calcular_vencimento=None):
        perfil = self.profiles[_id(indicado)]
        if (perfil.get("referral_rewarded") or not self.user_has_completed_payment(indicado)
                or not self.pode_indicar(indicador)
                or (limite and self.count_rewarded_referrals(indicador) >= limite)):
            return None
        if credito is not None:
            self.add_referral_credit(indicador, credito)
        perfil["referral_rewarded"] = True
        return {}

    def count_rewarded_referrals(self, media_user_id):
        return len([
            p for p in self.profiles.values()
            if _id(p.get("referred_by")) == _id(media_user_id) and p.get("referral_rewarded")
        ])

    def user_has_completed_payment(self, media_user_id, *, assinatura_paga=False):
        return _id(media_user_id) in self.paid_users

    def reset_all_users_xp(self):
        for profile in self.profiles.values():
            profile["xp"] = 0
        return len(self.profiles)

    # --- Bloqueios ---
    def get_blocked_user(self, media_user_id):
        return self.blocked.get(_id(media_user_id))

    # --- Conquistas ---
    def get_unlocked_achievements(self, media_user_id):
        return set(self.achievements.get(_id(media_user_id), set()))

    def add_unlocked_achievements(self, media_user_id, username, achievements_to_add):
        atuais = self.achievements.setdefault(_id(media_user_id), set())
        atuais.update(ach["id"] for ach in achievements_to_add)

    # --- Cupões ---
    def get_coupon_by_code(self, code):
        return self.coupons.get(code)

    def has_user_used_coupon(self, media_user_id, code):
        return (_id(media_user_id), code) in self.used_coupons

    def get_reserved_coupon_uses(self, code):
        return int(self.reserved_coupons.get(code, 0))

    def has_user_pending_coupon_charge(self, media_user_id, code):
        return (_id(media_user_id), code) in self.pending_coupon_charges

    # --- Auditoria ---
    def log_stream_termination(self, media_user_id, username, media_title, platform, reason,
                               timestamp=None):
        registo = {
            "media_user_id": media_user_id, "username": username, "media_title": media_title,
            "platform": platform, "reason": reason, "timestamp": timestamp,
        }
        self.terminations.append(registo)
        return registo

    def get_last_termination_timestamp(self, reason):
        """A marca de água de quem importa cortes de fora (ver o DataManager)."""
        momentos = [t['timestamp'] for t in self.terminations
                    if t.get('reason') == reason and t.get('timestamp')]
        return max(momentos) if momentos else None

    # --- Notificações ---
    def create_notification(self, message, category="info", link=None, media_user_id=None):
        self.notifications.append(
            {"message": message, "category": category, "link": link, "media_user_id": media_user_id}
        )
        return True


@pytest.fixture()
def fake_data_manager():
    """Fábrica do DataManager falso (ver `FakeDataManager`)."""
    return FakeDataManager


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    result = (yield).get_result()
    if result.failed:
        item.teste_falhou = True
    if result.failed and getattr(item, 'xp_page', None) and not item.xp_page.is_closed():
        # Apenas páginas de XP com respostas locais, sem cookies do navegador do usuário.
        from pathlib import Path
        folder = Path('xp-browser-failures')
        folder.mkdir(exist_ok=True)
        item.xp_page.screenshot(path=folder / (item.name+'.png'))
        item.xp_page.context.tracing.stop(path=folder / (item.name+'.zip'))
