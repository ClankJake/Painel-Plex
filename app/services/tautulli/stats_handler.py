# app/services/tautulli/stats_handler.py

import logging
from datetime import datetime, timedelta, timezone
from collections import Counter
from typing import Dict, List, Any, Optional

from flask_babel import gettext as _
from requests.exceptions import RequestException

from app.config import load_or_create_config
from ...utils.identity import normalize_user_id
from ...utils.image_proxy import proxied_image_url

logger = logging.getLogger(__name__)


def _safe_int_float(value: Any, default: int = 0) -> int:
    """Converte um valor para int de forma segura, lidando com strings vazias, nulas ou objetos inválidos."""
    if value is None or value == '':
        return default
    try:
        return int(float(value))
    except (ValueError, TypeError, OverflowError):
        return default


# ==========================================================================
# SISTEMA DE NÍVEIS / XP
# ==========================================================================
# Tabela de níveis PADRÃO (usada apenas se o administrador ainda não tiver
# personalizado nada em Configurações -> Gamificação -> XP/Níveis). A partir
# daqui, a tabela de verdade vive em config['XP_LEVEL_TABLE'] — uma lista de
# dicionários {"threshold": int, "name": str, "icon": str} totalmente editável
# pelo administrador (adicionar, remover, renomear níveis, mudar o XP necessário).
def get_default_level_table() -> List[Dict[str, Any]]:
    return [
        {"threshold": 0,     "name": str(_("Espectador Casual")),     "icon": "🍿"},
        {"threshold": 500,   "name": str(_("Fã Dedicado")),           "icon": "📺"},
        {"threshold": 1500,  "name": str(_("Cinéfilo")),              "icon": "🎬"},
        {"threshold": 3500,  "name": str(_("Crítico Amador")),        "icon": "📝"},
        {"threshold": 7000,  "name": str(_("Crítico de Cinema")),     "icon": "🎭"},
        {"threshold": 13000, "name": str(_("Maratonista Lendário")),  "icon": "🏆"},
        {"threshold": 22000, "name": str(_("Mestre do Sofá")),        "icon": "🛋️"},
        {"threshold": 35000, "name": str(_("Lenda do Streaming")),    "icon": "👑"},
    ]


def extended_levels():
    return get_default_level_table()[:5] + [
        dict(threshold=xp, icon=icon, name=name) for xp, icon, name in [
            (10000, "🎞️", _("Colecionador de Histórias")), (15000, "🔥", _("Maratonista")),
            (22000, "🏆", _("Maratonista Lendário")), (30000, "🛋️", _("Mestre do Sofá")),
            (40000, "👑", _("Lenda do Streaming")), (55000, "💎", _("Cinéfilo Diamante")),
            (75000, "⚡", _("Mestre das Maratonas")), (100000, "🌟", _("Estrela de Hollywood")),
            (150000, "🚀", _("Imperador do Streaming")), (250000, "🌌", _("Imortal do Cinema"))]]


def normalize_level_table(raw_table: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """
    Sanitiza uma tabela de níveis vinda do config.json (potencialmente editada
    à mão ou por um formulário com bugs): remove entradas inválidas, ordena por
    threshold crescente, remove thresholds duplicados e garante que o primeiro
    nível começa em 0 XP (senão um utilizador novo, com 0 XP, ficaria "sem nível").
    Nunca lança exceção — na pior das hipóteses, devolve a tabela padrão.
    """
    if not raw_table or not isinstance(raw_table, list):
        return get_default_level_table()

    cleaned = []
    seen_thresholds = set()
    for entry in raw_table:
        if not isinstance(entry, dict):
            continue
        try:
            threshold = int(entry.get("threshold", 0))
        except (ValueError, TypeError):
            continue
        name = str(entry.get("name") or "").strip()
        icon = str(entry.get("icon") or "⭐").strip() or "⭐"
        if not name or threshold < 0 or threshold in seen_thresholds:
            continue
        seen_thresholds.add(threshold)
        cleaned.append({"threshold": threshold, "name": name, "icon": icon})

    if not cleaned:
        return get_default_level_table()

    cleaned.sort(key=lambda lvl: lvl["threshold"])

    if cleaned[0]["threshold"] != 0:
        cleaned.insert(0, {"threshold": 0, "name": str(_("Nível 1")), "icon": "🍿"})

    return cleaned


def get_level_info(xp: int, level_table: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """
    Calcula, a partir do XP total acumulado, o nível atual, o progresso dentro
    dele e o quanto falta para o próximo nível. Não depende de rede/BD — é
    puro cálculo, fácil de testar isoladamente.

    'level_table' já deve vir normalizado (ver normalize_level_table); se não
    for fornecida, usa a tabela padrão.
    """
    xp = max(0, xp or 0)
    table = level_table if level_table else get_default_level_table()

    current_index = 0
    for i, level in enumerate(table):
        if xp >= level["threshold"]:
            current_index = i
        else:
            break

    current = table[current_index]
    is_max_level = current_index == len(table) - 1

    if is_max_level:
        next_threshold = None
        progress_percent = 100
        xp_for_next_level = 0
    else:
        next_threshold = table[current_index + 1]["threshold"]
        current_threshold = current["threshold"]
        xp_into_level = xp - current_threshold
        xp_needed_for_level = next_threshold - current_threshold
        progress_percent = round(min(100, (xp_into_level / xp_needed_for_level) * 100), 1) if xp_needed_for_level > 0 else 100
        xp_for_next_level = max(0, next_threshold - xp)

    return {
        "xp": xp,
        "level_number": current_index + 1,
        "level_name": current["name"],
        "level_icon": current["icon"],
        "xp_current_level_threshold": current["threshold"],
        "xp_next_level_threshold": next_threshold,
        "xp_for_next_level": xp_for_next_level,
        "progress_percent": progress_percent,
        "is_max_level": is_max_level,
        "total_levels": len(table),
        "next_level": None if is_max_level else table[current_index+1],
    }


class StatsHandler:
    """Gere toda a lógica de análise de dados e gamificação baseada na API do Tautulli."""
    
    def __init__(self, api_client, data_manager=None):
        self.api = api_client
        self.data_manager = data_manager

    def sync_user_xp(self, media_user_id: str, username: str) -> Optional[int]:
        """Sincroniza com o extrato persistente ou com um adaptador de perfis."""
        from ..data_manager import DataManager
        from ..xp import compat, ledger

        config = load_or_create_config()
        if not self.data_manager or not config.get('XP_ENABLED', True):
            return None
        persistent = isinstance(self.data_manager, DataManager)
        try:
            backend = ledger if persistent else compat
            return backend.sync(self.api, self.data_manager, media_user_id, username, config)
        except Exception as exc:
            logger.warning("Sincronização de XP interrompida (%s).", type(exc).__name__)
            return None

    def get_season_info(self) -> Optional[Dict[str, Any]]:
        from ..data_manager import DataManager
        from ..xp import seasons
        config = load_or_create_config()
        active = seasons.current() if isinstance(self.data_manager, DataManager) and config.get('XP_RESET_ENABLED') else None
        return seasons.info(config, active)

    def reset_season_if_due(self, force: bool = False) -> Dict[str, Any]:
        """Regulariza ciclos vencidos ou encerra o atual por decisão administrativa."""
        from ..data_manager import DataManager
        from ..xp import compat, seasons
        config = load_or_create_config()
        try:
            if isinstance(self.data_manager, DataManager):
                return seasons.reset(config, force)
            return compat.reset(self.data_manager, config, force)
        except Exception as exc:
            logger.warning("Falha na temporada de XP (%s).", type(exc).__name__)
            return dict(success=False, message=_('Não foi possível reiniciar a temporada de XP.'))

    def get_watch_stats(self, days: int = 7, plex_users_info: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """Devolve o top visualizadores de todos os utilizadores (Estatística Global)."""
        try:
            after_date = (datetime.now(timezone.utc) - timedelta(days=days)).strftime('%Y-%m-%d')
            history_response = self.api.get_history(after=after_date)
            history_data = history_response.get('data', [])
            
            user_stats = {}
            for item in history_data:
                # ⚠️ O Tautulli devolve o `user_id` como INTEIRO e o painel
                # guarda a identidade como TEXTO. É por este id que o pódio vai
                # buscar o nível de XP e o avatar de cada pessoa — sem
                # normalizar, nenhuma das duas coisas casava, e o pódio ficava
                # sem níveis e (depois de a fachada passar a devolver texto)
                # sem caras.
                user_id = normalize_user_id(item.get("user_id"))
                if user_id:
                    if user_id not in user_stats:
                        user_stats[user_id] = {"plays": 0, "total_duration": 0, "username": item.get("user")}
                    user_stats[user_id]["plays"] += 1
                    user_stats[user_id]["total_duration"] += max(0, _safe_int_float(item.get("duration")))

            # 🎮 Nível/XP: busca em lote (1 única query) os perfis de todos os utilizadores
            # que aparecem no leaderboard, para anexar o ícone/nome do nível ao lado do nome.
            xp_by_user = {}
            if self.data_manager and user_stats and load_or_create_config().get('XP_ENABLED', True):
                level_table = normalize_level_table(load_or_create_config().get("XP_LEVEL_TABLE"))
                profiles_by_id = self.data_manager.get_user_profiles_by_id(list(user_stats.keys()))
                for uid, profile in profiles_by_id.items():
                    xp_by_user[uid] = get_level_info(profile.get('lifetime_xp', profile.get('xp', 0)), level_table)
            
            formatted_stats = [
                {
                    'user_id': uid, 
                    'username': details['username'], 
                    'plays': details['plays'], 
                    'total_duration': details['total_duration'],
                    'avg_duration': details['total_duration'] / details['plays'] if details['plays'] > 0 else 0,
                    'thumb': plex_users_info.get(uid) if plex_users_info else None,
                    'level_info': xp_by_user.get(uid)
                }
                for uid, details in user_stats.items()
            ]
            
            return {"success": True, "stats": sorted(formatted_stats, key=lambda x: x['total_duration'], reverse=True)}
        except RequestException as e:
            return {"success": False, "message": str(e)}
        except Exception as e:
            logger.error(f"Erro em get_watch_stats: {e}", exc_info=True)
            return {"success": False, "message": str(e)}

    # ==========================================================================
    # PLEX WRAPPED (RETROSPECTIVA ANUAL)
    # ==========================================================================

    def get_wrapped_data(self, media_user_id: str, username: str, year: Optional[int] = None) -> Dict[str, Any]:
        """
        Gera a retrospectiva anual "estilo Spotify Wrapped" de um utilizador,
        com base em todo o histórico do Tautulli daquele ano civil.

        Reaproveita a mesma infraestrutura de agregação usada nas Estatísticas
        (_process_history_item), evitando duplicar a lógica de contagem de
        géneros/filmes/séries/realizadores — só adiciona o que é exclusivo do
        Wrapped: quebra mensal, "dia mais épico" e a "personalidade do ano".
        """
        try:
            current_year = datetime.now(timezone.utc).year
            year = int(year) if year else current_year
            if year < 2000 or year > current_year:
                return {"success": False, "message": _("Ano inválido.")}

            start_ts = int(datetime(year, 1, 1, tzinfo=timezone.utc).timestamp())
            end_ts = int(datetime(year + 1, 1, 1, tzinfo=timezone.utc).timestamp())

            # Busca a partir do início do ano pedido; filtramos o limite superior
            # em Python (por timestamp exato) em vez de confiar num parâmetro
            # 'before' da API do Tautulli que não está documentado/testado aqui.
            after_date_str = f"{year}-01-01"
            history_response = self.api.get_history(after=after_date_str, user_id=media_user_id)
            all_history = history_response.get('data', []) if isinstance(history_response, dict) else []
            history = []
            for item in all_history:
                if not isinstance(item, dict):
                    continue
                timestamp = _safe_int_float(item.get('date'))
                if start_ts <= timestamp < end_ts:
                    history.append({**item, 'date': timestamp, 'duration': max(0, _safe_int_float(item.get('duration')))})

            if not history:
                return {"success": True, "year": year, "has_data": False, "wrapped": None}

            config = load_or_create_config()
            stats = self._initialize_stats_dict()
            series_genre_cache = {}
            monthly_duration = [0] * 12
            daily_duration = Counter()

            for item in history:
                self._process_history_item(item, stats, series_genre_cache, recently_added_lookup=None)
                dt = datetime.fromtimestamp(item.get('date', 0), tz=timezone.utc)
                monthly_duration[dt.month - 1] += item.get('duration', 0) or 0
                daily_duration[dt.date()] += item.get('duration', 0) or 0

            self._finalize_stats(stats)

            busiest_day = None
            if daily_duration:
                busiest_date, busiest_seconds = max(daily_duration.items(), key=lambda x: x[1])
                busiest_day = {
                    "date": busiest_date.strftime('%d/%m/%Y'),
                    "hours": round(busiest_seconds / 3600, 1)
                }

            top_movie = stats["top_movies"].most_common(1)
            top_show = stats["top_shows"].most_common(1)
            top_genre = stats["genre_counts"].most_common(1)
            top_director = stats["director_counts"].most_common(1)

            # Contar dias distintos em ordem cronológica também cobre anos bissextos.
            dates = sorted(daily_duration)
            first = last = start = previous = dates[0]
            for day in dates[1:]:
                if day - previous != timedelta(days=1):
                    start = day
                if day - start > last - first:
                    first, last = start, day
                previous = day

            titles = [
                {"title": title, "type": kind, "plays": count}
                for kind, counter in (("movie", stats["top_movies"]), ("show", stats["top_shows"]))
                for title, count in counter.items() if title
            ]
            titles.sort(key=lambda entry: (-entry["plays"], entry["title"].casefold()))
            week = stats["weekly_activity_python"]
            wrapped_data = {
                "longest_streak": {
                    "days": (last - first).days + 1,
                    "start": first.strftime('%d/%m'), "end": last.strftime('%d/%m'),
                },
                "top_titles": titles[:3],
                "average_daily_minutes": round(stats["total_duration"] / (60 * len(dates))),
                "favorite_weekday": week.index(max(week)) if max(week) else None,
                "peak_month": monthly_duration.index(max(monthly_duration)) if max(monthly_duration) else None,
                "username": username,
                "total_hours": round(stats["total_duration"] / 3600, 1),
                "total_plays": stats["plays"],
                "movie_count": stats["movie_count"],
                "episode_count": stats["episode_count"],
                "unique_days_active": len(stats["unique_days"]),
                "unique_genres_count": len(stats["unique_genres"]),
                "unique_platforms_count": len(stats["unique_platforms"]),
                "top_genre": top_genre[0][0] if top_genre else None,
                "top_movie": top_movie[0][0] if top_movie else None,
                "top_show": top_show[0][0] if top_show else None,
                "top_director": top_director[0][0] if top_director else None,
                "busiest_day": busiest_day,
                "night_owl_sessions": stats["night_owl_session_count"],
                "monthly_hours": [round(m / 3600, 1) for m in monthly_duration],
                "personality": self._determine_wrapped_personality(stats),
            }

            # 🎮 Integração com o sistema de XP/Níveis: mostra no Wrapped o nível
            # alcançado e uma estimativa do XP gerado por este ano especificamente
            # (calculado com as mesmas regras da sincronização normal, para bater
            # com o que o utilizador vê na página de estatísticas).
            if self.data_manager and load_or_create_config().get('XP_ENABLED', True):
                profile = self.data_manager.get_user_profile(media_user_id) or {}
                level_table = normalize_level_table(config.get("XP_LEVEL_TABLE"))
                wrapped_data["level_info"] = get_level_info(profile.get('lifetime_xp', profile.get('xp', 0)), level_table)
                wrapped_data["lifetime_xp"] = profile.get('lifetime_xp') or 0

                xp_per_minute = config.get("XP_PER_MINUTE_WATCHED", 1)
                xp_bonus = config.get("XP_BONUS_PER_COMPLETED_ITEM", 20)
                threshold = config.get("XP_COMPLETION_THRESHOLD_PERCENT", 90)
                year_xp = (stats["total_duration"] / 60) * xp_per_minute
                year_xp += sum(
                    xp_bonus for item in history
                    if _safe_int_float(item.get('percent_complete'), default=0) >= threshold
                )
                wrapped_data["year_xp"] = int(year_xp)

            return {"success": True, "year": year, "has_data": True, "wrapped": wrapped_data}
        except Exception:
            logger.exception("Erro ao gerar o Wrapped do utilizador %s", media_user_id)
            return {"success": False, "message": _("Não foi possível carregar a retrospectiva.")}

    def _determine_wrapped_personality(self, stats: Dict[str, Any]) -> Dict[str, str]:
        """
        Atribui uma "personalidade do ano" divertida, baseada em heurísticas
        simples sobre os hábitos já calculados (sem precisar de nenhum dado extra).
        """
        total_plays = max(1, stats.get("plays", 0))
        total_duration = max(1, stats.get("total_duration", 0))
        movie_ratio = stats.get("movie_count", 0) / total_plays
        night_owl_ratio = stats.get("night_owl_session_count", 0) / total_plays
        weekend_duration = stats["weekly_activity_python"][5] + stats["weekly_activity_python"][6]  # sáb + dom
        weekend_ratio = weekend_duration / total_duration

        if night_owl_ratio >= 0.25:
            return {"title": str(_("Coruja Notívaga")), "icon": "🦉", "description": str(_("Você não perdoa nem de madrugada — sempre pronto para mais um episódio."))}
        if weekend_ratio >= 0.55:
            return {"title": str(_("Guerreiro de Fim de Semana")), "icon": "🛋️", "description": str(_("De segunda a sexta você aguenta, mas o sábado e domingo são só para maratonas."))}
        if movie_ratio >= 0.7:
            return {"title": str(_("Cinéfilo de Carteirinha")), "icon": "🎬", "description": str(_("Filmes são a sua religião — poucas séries conseguem competir."))}
        if movie_ratio <= 0.3 and stats.get("episode_count", 0) > 0:
            return {"title": str(_("Maratonista de Séries")), "icon": "📺", "description": str(_("\"Só mais um episódio\" nunca foi só mais um episódio."))}
        return {"title": str(_("Espectador Equilibrado")), "icon": "🎭", "description": str(_("Filmes, séries, um pouco de tudo — sem exageros, do jeito certo."))}

    def get_user_watch_details(self, media_user_id: str, username: str, days: int = 7) -> Dict[str, Any]:
        """Consulta o estado já confirmado. O filtro só afeta as métricas visuais."""
        from ..achievements.progress import read
        config = load_or_create_config()
        stats = self._initialize_stats_dict()
        status = 'unavailable'
        try:
            if getattr(self.api, 'is_configured', True):
                after = (datetime.now(timezone.utc) - timedelta(days=int(days))).date().isoformat()
                response = self.api.get_history(after=after, user_id=media_user_id)
                history = response['data']
                if not isinstance(history, list) or response.get('unavailable'):
                    raise ValueError('Histórico indisponível')
                status = 'available' if history else 'empty'
                if history:
                    genres = {}
                    recent = self._get_recently_added_lookup()
                    for item in history:
                        self._process_history_item(item, stats, genres, recent)
        except Exception as error:
            logger.warning("Histórico indisponível nos detalhes (%s).", type(error).__name__)
            stats = self._initialize_stats_dict()
            status = 'unavailable'

        self._finalize_stats(stats)
        stats.update(read(media_user_id, config, self.data_manager))
        stats.update(history_status=status, level_info=None)
        if self.data_manager and config.get('XP_ENABLED', True):
            profile = self.data_manager.get_user_profile(media_user_id) or {}
            table = normalize_level_table(config.get('XP_LEVEL_TABLE'))
            level = get_level_info(profile.get('lifetime_xp', profile.get('xp', 0)), table)
            level['lifetime_xp'] = profile.get('lifetime_xp') or 0
            level['season'] = self.get_season_info()
            stats.update(level_info=level, permanent_level=level['level_number'])
        return {"success": True, "details": stats}

    def _get_recently_added_lookup(self) -> Dict[str, int]:
        """
        Constrói um dicionário {rating_key: added_at_timestamp} com os itens
        recentemente adicionados ao servidor, usado para calcular a conquista
        "Pioneiro". Busca uma janela ampla (90 dias) para cobrir o histórico
        de visualização mais longo possível sem precisar de uma chamada extra
        por item assistido (só 1 chamada no total, reaproveitando get_recently_added).

        Falha de forma segura: se a API do Tautulli não devolver o formato
        esperado, devolve um dicionário vazio (a conquista "Pioneiro" simplesmente
        não é concedida nesta execução, sem quebrar o resto das estatísticas).
        """
        try:
            config = load_or_create_config()
            window_hours = config.get("ACHIEVEMENT_PIONEER_WINDOW_HOURS", 48)
            # Busca uma janela generosa (90 dias) de itens adicionados, para cobrir
            # o período de histórico consultado pelo utilizador.
            response = self.api.get_recently_added(count=500)
            items = response.get('recently_added', []) if isinstance(response, dict) else []

            lookup = {}
            for item in items:
                rating_key = item.get('rating_key')
                added_at = _safe_int_float(item.get('added_at'), default=0)
                if rating_key and added_at > 0:
                    lookup[str(rating_key)] = added_at
            lookup['_window_hours'] = window_hours
            return lookup
        except Exception as e:
            logger.debug(f"Não foi possível construir a lista de 'recém-adicionados' para a conquista Pioneiro: {e}")
            return {}

    # --- HELPERS DA LÓGICA DE DETALHES ---

    def _initialize_stats_dict(self) -> Dict[str, Any]:
        """Inicializa as variáveis com estruturas de dados explícitas e limpas."""
        return {
            "plays": 0,
            "total_duration": 0,
            "movie_count": 0,
            "total_movie_duration": 0,
            "episode_count": 0,
            "total_episode_duration": 0,
            "late_night_plays": 0,
            "night_owl_session_count": 0,
            "pioneer_count": 0,
            "genre_counts": Counter(),
            "recent": [],
            "weekly_activity_python": [0] * 7,
            "weekly_activity_js": [0] * 7,
            "top_movies": Counter(),
            "top_shows": Counter(),
            "unique_genres": set(),
            "unique_days": set(),
            "unique_platforms": set(),
            "director_counts": Counter(),
            "unique_decades": set()
        }

    def _process_history_item(self, item: Dict[str, Any], stats: Dict[str, Any], series_genre_cache: Dict[str, Any], recently_added_lookup: Optional[Dict[str, int]] = None) -> None:
        """Trata cada entrada do histórico alimentando as métricas parciais."""
        dt = datetime.fromtimestamp(_safe_int_float(item.get('date')), tz=timezone.utc)
        duration = max(0, _safe_int_float(item.get('duration')))
        media_type = item.get("media_type")

        stats["plays"] += 1
        stats["total_duration"] += duration
        stats["weekly_activity_python"][dt.weekday()] += duration
        stats["weekly_activity_js"][(dt.weekday() + 1) % 7] += duration
        stats["unique_days"].add(dt.date())
        
        if item.get("platform"): 
            stats["unique_platforms"].add(item.get("platform"))
            
        if 0 <= dt.hour < 4: 
            stats["late_night_plays"] += 1

        # Indicador histórico do Wrapped, independente da avaliação de medalhas.
        if 2 <= dt.hour < 5:
            stats["night_owl_session_count"] += 1

        # Indicador geral: assistiu a algo pouco tempo depois de ser
        # adicionado ao servidor (não confundir com data de lançamento/estreia).
        if recently_added_lookup:
            rating_key = str(item.get('rating_key') or '')
            added_at_ts = recently_added_lookup.get(rating_key)
            if added_at_ts:
                window_hours = recently_added_lookup.get('_window_hours', 48)
                watched_ts = _safe_int_float(item.get('date'))
                elapsed_hours = (watched_ts - added_at_ts) / 3600
                if 0 <= elapsed_hours <= window_hours:
                    stats["pioneer_count"] += 1
            
        item_genres = item.get("genres")
        if not item_genres and media_type == 'episode':
            grandparent_rating_key = item.get('grandparent_rating_key')
            if grandparent_rating_key:
                if grandparent_rating_key not in series_genre_cache:
                    try:
                        metadata = self.api.get_metadata(grandparent_rating_key)
                        series_genre_cache[grandparent_rating_key] = metadata.get('genres', []) if metadata else []
                    except RequestException:
                        series_genre_cache[grandparent_rating_key] = []
                item_genres = series_genre_cache[grandparent_rating_key]
                
        if item_genres and isinstance(item_genres, list):
            stats["genre_counts"].update(item_genres)
            stats["unique_genres"].update(item_genres)

        if media_type == 'movie':
            stats["movie_count"] += 1
            stats["total_movie_duration"] += duration
            stats["top_movies"][item.get("title")] += 1
            
            if item.get("directors"): 
                stats["director_counts"].update(item.get("directors"))
                
            year = _safe_int_float(item.get("year"))
            if year > 0:
                stats["unique_decades"].add(f"{year // 10}0s")
                
        elif media_type == 'episode':
            stats["episode_count"] += 1
            stats["total_episode_duration"] += duration
            stats["top_shows"][item.get("grandparent_title")] += 1
            
        if len(stats["recent"]) < 9:
            # Quem sabe de onde se pede esta capa é a FONTE (ver `image_payload`):
            # aqui só se agrega, e a agregação é a mesma em qualquer servidor.
            poster_url = proxied_image_url(self.api.image_payload(item.get('thumb'), 200, 300))

            stats["recent"].append({
                "type": media_type, 
                "title": item.get("title"), 
                "series": item.get("grandparent_title"), 
                "poster_url": poster_url, 
                "play_date": dt.strftime('%d/%m/%Y %H:%M')
            })

    def _finalize_stats(self, stats: Dict[str, Any]) -> None:
        """Converte Sets para Listas de forma ao JSON serializar para a API final."""
        stats["favorite_genre"] = stats["genre_counts"].most_common(1)[0][0] if stats["genre_counts"] else _('N/D')
        
        favorite_director_info = stats["director_counts"].most_common(1)
        stats["favorite_director_count"] = favorite_director_info[0][1] if favorite_director_info else 0
        
        stats['unique_genres'] = list(stats['unique_genres'])
        stats['unique_platforms'] = list(stats['unique_platforms'])
        stats['unique_decades'] = list(stats['unique_decades'])
        stats['unique_days'] = [d.isoformat() for d in stats['unique_days']]

    # --- RESTANTES MÉTODOS PÚBLICOS ---

    def get_user_watch_history(self, user_id: str, page: int = 1, length: int = 25, search: str = "") -> Dict[str, Any]:
        try:
            history_response = self.api.get_history(
                user_id=user_id, start=(page - 1) * length, length=length, search=search
            )
            
            history_data = history_response.get('data', [])
            total_count = history_response.get('recordsFiltered', 0)
            
            processed_history = []
            for item in history_data:
                thumb_key = item.get('thumb')
                if item.get('media_type') == 'episode' and item.get('grandparent_thumb'):
                    thumb_key = item.get('grandparent_thumb')
                poster_url = proxied_image_url(self.api.image_payload(thumb_key, 200, 300))

                title = item.get("title")
                subtitle = str(item.get("year")) if item.get("year") else ""
                if item.get("media_type") == 'episode':
                    title = item.get("grandparent_title")
                    parent_index = _safe_int_float(item.get('parent_media_index', 0))
                    media_index = _safe_int_float(item.get('media_index', 0))
                    subtitle = f"S{parent_index:02d} · E{media_index:02d} - {item.get('title')}"

                processed_history.append({
                    "title": title,
                    "subtitle": subtitle,
                    "date": datetime.fromtimestamp(item.get('date', 0), tz=timezone.utc).strftime('%d/%m/%Y %H:%M'),
                    "player": item.get('player'),
                    "percent_complete": item.get('percent_complete'),
                    "poster_url": poster_url,
                })

            total_pages = (total_count + length - 1) // length if length > 0 else 1

            return {
                "success": True,
                "history": processed_history,
                "pagination": {
                    "current_page": page,
                    "total_pages": total_pages,
                    "total_records": total_count,
                }
            }
        except RequestException as e:
            logger.error(f"Erro de API ao buscar histórico para user_id {user_id}: {e}")
            return {"success": False, "message": f"Erro de comunicação com o Tautulli: {e}"}
        except Exception as e:
            logger.error(f"Erro inesperado ao buscar histórico para user_id {user_id}: {e}", exc_info=True)
            return {"success": False, "message": f"Erro inesperado: {e}"}

    def get_recently_added(self, days: int = 7) -> Dict[str, Any]:
        try:
            response = self.api.get_recently_added(count=250)
            all_media = response.get('recently_added', [])
            cutoff_date = datetime.now(timezone.utc) - timedelta(days=days)
            filtered_media = []
            
            for item in all_media:
                if not item.get('added_at'):
                    continue
                    
                added_at = datetime.fromtimestamp(int(item.get('added_at')), tz=timezone.utc)
                if added_at >= cutoff_date:
                    thumb_key = item.get('thumb')
                    if item.get('media_type') == 'episode' and item.get('grandparent_thumb'): 
                        thumb_key = item.get('grandparent_thumb')
                        
                    poster_url = proxied_image_url(self.api.image_payload(thumb_key, 300, 450))

                    filtered_media.append({ 
                        'title': item.get('title'), 
                        'year': item.get('year'), 
                        'poster_url': poster_url, 
                        'added_at': added_at.isoformat(), 
                        'media_type': item.get('media_type'), 
                        'grandparent_title': item.get('grandparent_title'), 
                        'parent_title': item.get('parent_title'), 
                        'media_index': _safe_int_float(item.get('media_index')), 
                        'parent_media_index': _safe_int_float(item.get('parent_media_index'))
                    })
                    
            return {"success": True, "media": filtered_media}
        except RequestException as e:
            return {"success": False, "message": str(e)}
        except Exception as e:
            logger.error(f"Erro em get_recently_added: {e}", exc_info=True)
            return {"success": False, "message": str(e)}

    def get_user_devices(self, media_user_id: str) -> Dict[str, Any]:
        try:
            history_response = self.api.get_history(user_id=media_user_id, length=500)
            history = history_response.get('data', [])
            if not history: return {"success": True, "devices": []}
            
            devices = {}
            for item in history:
                # Usa nome limpo se existir para não causar chaves gigantes
                player = item.get('player', 'Desconhecido')
                platform = item.get('platform', 'Desconhecida')
                device_key = f"{player}|{platform}"
                
                if device_key not in devices or item.get('date', 0) > devices[device_key]['last_seen']:
                    devices[device_key] = {
                        'player': player, 
                        'platform': platform, 
                        'last_seen': item.get('date', 0)
                    }
            return {"success": True, "devices": sorted(list(devices.values()), key=lambda x: x['last_seen'], reverse=True)}
        except RequestException as e:
            return {"success": False, "message": str(e)}
        except Exception as e:
            logger.error(f"Erro em get_user_devices: {e}", exc_info=True)
            return {"success": False, "message": str(e)}
