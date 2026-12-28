# app/blueprints/api/stats.py

import logging
import re
from flask import Blueprint, jsonify, request, abort
from flask_login import login_required, current_user
from flask_babel import gettext as _

from ...extensions import media_server, stats_manager, data_manager
from ...services.achievements import rarity
from ...utils.identity import normalize_user_id, same_user

logger = logging.getLogger(__name__)
stats_api_bp = Blueprint('stats_api', __name__)

def _check_server(uid, profile):
    from ...config import load_or_create_config
    from ...extensions import db
    from ...models import AchievementState
    from ...services.achievements.definitions import server_key
    config = load_or_create_config()
    state = db.session.get(AchievementState, uid)
    server = (profile.get('media_server_type') or '').lower()
    if (state and state.server_key and state.server_key != server_key(config)) or (
            server and server != config.get('MEDIA_SERVER_TYPE', 'plex').lower()):
        abort(404)
    return config


def _dono_do_servidor():
    """O administrador do painel, com o avatar já pronto para a interface.

    Devolve None quando ainda não há um (instalação a meio) ou quando o
    servidor não o sabe dizer — nesse caso o pódio fica como estava.
    """
    from ...config import load_or_create_config

    admin_id = normalize_user_id(load_or_create_config().get('ADMIN_USER_ID'))
    if not admin_id:
        return None

    thumb = None
    try:
        conta = media_server.get_owner_account()
        # `thumb_para_interface` é idempotente e sabe o formato de cada
        # servidor: no Plex traduz o URL do plex.tv para o proxy do painel.
        thumb = media_server.thumb_para_interface(getattr(conta, 'thumb', None))
    except Exception as e:
        logger.debug(f"Não foi possível obter o avatar do administrador: {e}")

    return {'id': admin_id, 'thumb': thumb}


def _obfuscate_username(username):
    if not username or len(username) <= 2: return '***'
    return f"{username[0]}{'*' * (len(username) - 2)}{username[-1]}"

@stats_api_bp.route('/')
@login_required
def get_statistics_data():
    days = request.args.get('days', 7, type=int)
    
    from ...services.media_server.listagem import FalhaListagem
    try:
        plex_users = media_server.get_all_users() or []
    except FalhaListagem:
        plex_users = []
    plex_users_info = {u['id']: u['thumb'] for u in plex_users}

    # 🐛 O DONO do servidor não está na lista de utilizadores — no Plex nunca
    # esteve (a API só lista os amigos). Como ele agora aparece no pódio como
    # toda a gente, a linha dele ficava com o avatar "?" para quem a visse.
    dono = _dono_do_servidor()
    if dono:
        plex_users_info.setdefault(dono['id'], dono['thumb'])

    tautulli_data = stats_manager.get_watch_stats(days=days, plex_users_info=plex_users_info)

    if not tautulli_data.get("success"):
        return jsonify(tautulli_data)

    tautulli_user_ids = {user_stat['user_id'] for user_stat in tautulli_data.get("stats", [])}
    media_user_ids = {u['id'] for u in plex_users}
    all_user_ids = list(tautulli_user_ids.union(media_user_ids))

    all_profiles = data_manager.get_user_profiles_by_id(all_user_ids)
    
    processed_stats = []
    for user_stat in tautulli_data.get("stats", []):
        # A projeção de privacidade é por visitante, a resposta em cache é compartilhada.
        user_stat = user_stat.copy()
        user_id = normalize_user_id(user_stat["user_id"])
        profile = all_profiles.get(user_id, {})
        
        is_private = profile.get('hide_from_leaderboard', False)
        user_stat["is_private"] = is_private
        user_stat["original_username"] = user_stat["username"]
        # Quem administra o painel aparece no pódio como os outros; dizer quem
        # é evita a pergunta "quem é este que vê tudo e não tem plano".
        user_stat["is_admin"] = bool(dono and same_user(user_id, dono['id']))

        if not current_user.is_admin() and is_private and current_user.id != str(user_id):
            user_stat["username"] = _obfuscate_username(user_stat["username"])
            user_stat.pop("original_username", None)
            user_stat["thumb"] = None
            user_stat["level_info"] = None

        processed_stats.append(user_stat)
    
    return jsonify({**tautulli_data, "stats": processed_stats})

@stats_api_bp.route('/user/<media_user_id>')
@login_required
def get_user_statistics(media_user_id):
    """
    Obtém as estatísticas detalhadas de um utilizador, respeitando as configurações de privacidade.
    """
    # 🐛 Um perfil em falta rebentava aqui com um AttributeError: o
    # ADMINISTRADOR não tem perfil local (por desenho) e bastava-lhe abrir as
    # suas próprias estatísticas para levar com um 500. Quem não tem perfil
    # também não pediu privacidade — não há nada a esconder.
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', media_user_id):
        abort(400)
    profile = data_manager.get_user_profile(media_user_id) or {}
    config = _check_server(media_user_id, profile)
    is_private = profile.get('hide_from_leaderboard', False)

    if not is_private or current_user.is_admin() or current_user.id == str(media_user_id):
        days = request.args.get('days', 7, type=int)
        result = stats_manager.get_user_watch_details(media_user_id=media_user_id, days=days)
        if result.get('success') and not current_user.is_admin() and not same_user(current_user.id, media_user_id):
            # O modal público só mostra os indicadores, o nível e as conquistas.
            public = {'plays', 'movie_count', 'episode_count', 'total_duration', 'total_movie_duration',
                      'total_episode_duration', 'favorite_genre', 'level_info', 'achievements'}
            result = {**result, 'details': {k: v for k, v in result.get('details', {}).items() if k in public}}
            details = result['details']
            if not config.get('ACHIEVEMENT_PUBLIC', True) or not config.get('ACHIEVEMENT_ENABLED', True):
                details.pop('achievements', None)
            if 'achievements' in details:
                # O cache dos gráficos pode ser anterior a uma revogação.
                from ...services.achievements.progress import public_medals, read
                medals = read(media_user_id, config, data_manager)['achievements']
                details['achievements'] = public_medals(medals)
        return jsonify(result)
    else:
        logger.warning(f"Acesso negado para '{current_user.username}' ao tentar ver as estatísticas privadas do utilizador ID '{media_user_id}'.")
        return jsonify({"success": False, "message": _("Este usuário prefere manter suas estatísticas privadas.")}), 403

@stats_api_bp.route('/user/history')
@login_required
def get_user_watch_history_route():
    """Endpoint para obter o histórico de visualização paginado do utilizador logado."""
    try:
        page = max(1, request.args.get('page', 1, type=int))
        length = min(100, max(1, request.args.get('length', 15, type=int)))
        # Pesquisa em texto simples. Escapar HTML aqui trocava "&" por "&amp;".
        search = request.args.get('search', '', type=str).strip()

        # Pela fachada: o Plex vai ao Tautulli, o Jellyfin ao próprio servidor.
        history_data = media_server.get_watch_history(
            user_id=normalize_user_id(current_user.id),
            page=page,
            length=length,
            search=search
        )
        return jsonify(history_data)
    except Exception as e:
        logger.error(f"Erro ao obter o histórico de visualização para {current_user.username}: {e}", exc_info=True)
        return jsonify({"success": False, "message": "Falha ao obter histórico de visualização."}), 500

@stats_api_bp.route('/recently-added')
@login_required
def get_recently_added_route():
    days = request.args.get('days', 7, type=int)
    return jsonify(stats_manager.get_recently_added(days=days))

@stats_api_bp.route('/recommendations')
@login_required
def get_recommendations_route():
    """
    Secções "Porque assistiu X, pode gostar de Y" do utilizador autenticado.

    As recomendações são sempre as do próprio: cruzar o histórico de terceiros
    para MOSTRAR a terceiros seria uma fuga de privacidade. O administrador pode
    pedir as de outro utilizador (para diagnosticar a funcionalidade) através do
    parâmetro 'user_id'.
    """
    target_user_id = current_user.id
    requested_id = request.args.get('user_id', type=int)
    if requested_id and current_user.is_admin():
        target_user_id = requested_id

    # Normalizado para texto: sem isto, o ID do utilizador autenticado (string)
    # e o pedido pelo administrador (int) criariam duas entradas de cache
    # distintas para exactamente o mesmo resultado.
    result = stats_manager.get_recommendations(str(target_user_id))
    if not result.get("success"):
        return jsonify(result), 502

    def _link(rating_key):
        # Quem sabe montar o endereço é o backend: no Plex é uma página do
        # plex.tv, no Jellyfin é a interface web do próprio servidor. Sem
        # ligação não há link, e o cartão aparece à mesma — só sem o botão.
        try:
            return media_server.link_para_item(rating_key)
        except Exception:
            logger.debug("Servidor indisponível: as recomendações seguem sem links profundos.")
            return None

    for item in result.get("trending", []):
        item["item_url"] = _link(item.get("rating_key"))

    for section in result.get("sections", []):
        section["seed"]["item_url"] = _link(section["seed"].get("rating_key"))
        for item in section.get("items", []):
            item["item_url"] = _link(item.get("rating_key"))

    return jsonify(result)


@stats_api_bp.route('/wrapped/<media_user_id>')
@login_required
def get_wrapped_data_route(media_user_id):
    """O histórico anual detalhado pertence à conta e à administração."""
    if not current_user.is_admin() and not same_user(current_user.id, media_user_id):
        return jsonify({"success": False, "message": _("Acesso negado.")}), 403

    year = request.args.get('year', type=int)
    if 'year' in request.args and not year:
        return jsonify({"success": False, "message": _("Ano inválido.")}), 400
    return jsonify(stats_manager.get_wrapped_data(media_user_id=media_user_id, year=year))



@stats_api_bp.get('/achievements/rarity')
@login_required
def achievement_rarity():
    from ...config import load_or_create_config
    response = jsonify(rarity.report(load_or_create_config()))
    response.headers['Cache-Control'] = 'private, no-store'
    return response


@stats_api_bp.route('/achievements/preferences', methods=['GET', 'POST'])
@login_required
def achievement_preferences():
    uid = str(current_user.id)
    profile = data_manager.get_user_profile(uid)
    if not profile:
        abort(404)
    _check_server(uid, profile)
    prefs = dict(internal=True, whatsapp=False, webhook=False)
    prefs.update(profile.get('achievement_preferences') or {})
    if request.method == 'POST':
        if not request.is_json or request.headers.get('Sec-Fetch-Site') == 'cross-site':
            abort(403)
        changes = request.get_json()
        if not isinstance(changes, dict) or any(k not in prefs or type(v) is not bool for k, v in changes.items()):
            abort(400)
        prefs.update(changes)
        data_manager.set_user_profile(uid, dict(achievement_preferences=prefs))
    response = jsonify(preferences=prefs)
    response.headers['Cache-Control'] = 'private, no-store'
    return response
