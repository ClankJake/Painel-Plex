# app/services/media_server/plex/user_manager.py

import logging
import json
import time
import requests
from datetime import datetime, timedelta

from flask_babel import gettext as _
from plexapi.exceptions import NotFound, Unauthorized
from plexapi.myplex import MyPlexAccount, MyPlexUser
from apscheduler.jobstores.base import JobLookupError

from ....extensions import cache
from ..administracao import alvos_do_diretorio, executar_lote
from ..listagem import FalhaListagem, classificar, lista_opcional, validar_lista
from ..reativacao import alterar_acesso, serializar_seerr

logger = logging.getLogger(__name__)

class PlexUserManager:
    """
    Gere todas as operações relacionadas com os utilizadores do Plex.
    """
    def __init__(self, connection, data_manager, stats_manager, overseerr_manager):
        self.conn = connection
        self.data_manager = data_manager
        self.stats_manager = stats_manager
        self.overseerr_manager = overseerr_manager
        self.stream_manager = None

    def invalidate_user_cache(self):
        """Invalida a cache de utilizadores."""
        cache.delete_memoized(self.list_users)
        logger.info(_("Cache de usuários do Plex invalidado."))

    def get_user_by_id(self, media_user_id):
        """Busca um único utilizador pelo seu ID do Plex, utilizando a cache."""
        all_users = lista_opcional(self)
        if not all_users:
            return None
        return next((u for u in all_users if str(u['id']) == str(media_user_id)), None)

    def _process_single_user(self, user, server_identifier):
        if not str(user.id).isdecimal() or any(not s.machineIdentifier for s in user.servers):
            raise FalhaListagem('parcial')
        if any(s.machineIdentifier == server_identifier for s in user.servers):
            return {
                'username': user.username or user.title,
                'email': user.email, 
                'id': user.id, 
                'thumb': user.thumb, 
                'servers': [s.name for s in user.servers]
            }
        return None

    @cache.memoize(timeout=300)
    def list_users(self, force_refresh_signal=None):
        conta, servidor = self.conn.account, self.conn.plex
        if not conta or not servidor:
            raise FalhaListagem('comunicacao')
        try:
            conta._users = None
            identificador = servidor.machineIdentifier
            if isinstance(conta, MyPlexAccount):
                # users() transforma até uma página HTML com HTTP 200 em [].
                raiz = conta.query(MyPlexUser.key)
                if raiz is None or raiz.tag != 'MediaContainer' or any(f.tag != 'User' for f in raiz):
                    raise FalhaListagem('invalida')
                if len(raiz) == 0 and raiz.get('size') != '0':
                    raise FalhaListagem('parcial')
                amigos = conta.findItems(raiz, cls=MyPlexUser)
                if len(amigos) != len(raiz):
                    raise FalhaListagem('parcial')
            else:
                amigos = conta.users()
            if not identificador or not isinstance(amigos, list):
                raise FalhaListagem('invalida')
            # A plexapi pode omitir itens que não conseguiu converter do XML.
            if getattr(amigos, 'offset', 0) or any(
                getattr(amigos, campo, None) not in (None, len(amigos)) for campo in ('size', 'totalSize')
            ):
                raise FalhaListagem('parcial')

            # Só lemos atributos já carregados pela plexapi. Uma falha individual
            # invalida toda a leitura antes que o memoize receba um resultado.
            usuarios = []
            for amigo in amigos:
                try:
                    usuario = self._process_single_user(amigo, identificador)
                except Exception:
                    raise FalhaListagem('processamento') from None
                if usuario is not None:
                    usuario['is_admin'] = str(usuario['id']) == str(conta.id)
                    usuarios.append(usuario)
            if not any(u['is_admin'] for u in usuarios):
                usuarios.append(dict(username=conta.username, email=conta.email, id=conta.id,
                                     thumb=conta.thumb, servers=[servidor.friendlyName], is_admin=True))
            return validar_lista(usuarios)
        except Unauthorized:
            raise FalhaListagem('autenticacao') from None
        except Exception as erro:
            raise classificar(erro) from None

    def get_user_libraries(self, media_user_id):
        """Busca as bibliotecas e permissão de Downloads diretamente da Plex.tv."""
        if not self.conn.account or not self.conn.plex:
            return {"success": False, "message": _("Plex não configurado.")}

        if str(self.conn.account.id) == str(media_user_id):
            return {"success": True, "libraries": [sec.title for sec in self.conn.plex.library.sections()], "allow_sync": True}

        profile = self.data_manager.get_user_profile(media_user_id)

        try:
            self.conn.account._users = None 
            all_friends = self.conn.account.users()
            plex_user_obj = next((u for u in all_friends if str(u.id) == str(media_user_id)), None)
            
            if not plex_user_obj:
                raise ValueError(f"Utilizador não encontrado na Plex.tv")

            server_resource = next((s for s in plex_user_obj.servers if s.machineIdentifier == self.conn.plex.machineIdentifier), None)
            
            if not server_resource:
                raise ValueError("Compartilhamento indisponível.")
            library_titles = []

            allow_sync = getattr(server_resource, 'allowSync', None)
            if allow_sync is None:
                allow_sync = getattr(plex_user_obj, 'allowSync', None)
            if type(allow_sync) is not bool:
                raise ValueError("Permissão indisponível.")

            # Resolve automaticamente o problema de "Tudo marcado"
            if getattr(server_resource, 'allLibraries', False):
                library_titles = [sec.title for sec in self.conn.plex.library.sections()]
            else:
                sections_attr = getattr(server_resource, 'sections', None)
                sections_list = sections_attr() if callable(sections_attr) else sections_attr

                if not isinstance(sections_list, (list, tuple)):
                    raise ValueError("Seções incompletas.")
                for section in sections_list:
                    title = getattr(section, "title", None)
                    if title:
                        is_shared = getattr(section, "shared", True)
                        if is_shared is not False:
                            library_titles.append(title)
                    elif isinstance(section, dict) and 'title' in section:
                        is_shared = section.get("shared", True)
                        if is_shared is not False:
                            library_titles.append(section['title'])
                    else:
                        raise ValueError("Seção incompleta.")
            # O modal e Minha Conta são leitores. Uma resposta atrasada
            # não é autorização para mudar os acessos usados na reativação.
            return {"success": True, "libraries": library_titles, "allow_sync": allow_sync}

        except Exception as e:
            logger.warning("Não foi possível consultar as bibliotecas no Plex.")
            if profile and profile.get('libraries'):
                # ⚠️ O `except:` nu que aqui estava apanhava o GreenletExit (é assim
                # que um greenlet é morto, sob gevent) e o KeyboardInterrupt. O que
                # se quer apanhar é só um JSON ilegível na cache local.
                try:
                    return {"success": True, "libraries": json.loads(profile['libraries']), "allow_sync": profile.get('allow_downloads'), 'stale': True}
                except (ValueError, TypeError):
                    logger.warning(
                        f"A cache local de bibliotecas do ID {media_user_id} está "
                        f"ilegível; não dá para usar como alternativa."
                    )
            return {"success": False, "message": _("Falha ao sincronizar com o Plex.")}

    # =========================================================================
    # LÓGICA AVANÇADA DA API V2 DIRETA (Bypass aos Bugs da Biblioteca Python)
    # Baseado na arquitetura documentada para a API V2 Oficial da Plex
    # =========================================================================

    def _get_all_library_global_ids(self) -> dict:
        """Obtém o mapeamento de todas as bibliotecas (Título -> ID Global)."""
        try:
            url = f"https://plex.tv/api/v2/servers/{self.conn.plex.machineIdentifier}"
            params = {
                "X-Plex-Product": "PlexPanel",
                "X-Plex-Version": "1.0",
                "X-Plex-Client-Identifier": getattr(self.conn.account, 'uuid', 'PlexPanel'),
                "X-Plex-Token": self.conn.account.authToken,
                "X-Plex-Platform": "Web",
                "X-Plex-Features": "external-media,indirect-media,hub-style-list",
                "X-Plex-Language": "pt",
            }
            headers = {"Accept": "application/json"}
            session = getattr(self.conn.account, '_session', None) or requests.Session()
            
            # PROTEÇÃO: Adicionado timeout=15 para evitar que a thread congele se a API Plex.tv cair
            resp = session.get(url, params=params, headers=headers, timeout=15)
            resp.raise_for_status()
            if resp.status_code == 206:
                raise ValueError("Resposta parcial.")
            server_data = resp.json()
            
            libraries = server_data.get("librarySections", [])
            library_map = {}
            for lib in libraries:
                title = lib.get("title")
                lib_id = lib.get("id")
                if title and lib_id:
                    if title in library_map:
                        return {}
                    library_map[title] = lib_id
            return library_map
        except Exception as e:
            logger.error("Falha ao obter os IDs das bibliotecas.")
            return {}

    def _partilhas(self) -> dict:
        """Obtém o objeto completo de partilha da API Oficial da Plex."""
        try:
            url = "https://clients.plex.tv/api/v2/shared_servers/owned/accepted"
            params = {
                "X-Plex-Product": "PlexPanel",
                "X-Plex-Version": "1.0",
                "X-Plex-Client-Identifier": getattr(self.conn.account, 'uuid', 'PlexPanel'),
                "X-Plex-Token": self.conn.account.authToken,
                "X-Plex-Platform": "Web",
                "X-Plex-Features": "external-media,indirect-media,hub-style-list",
                "X-Plex-Language": "pt",
            }
            headers = {"Accept": "application/json"}
            session = getattr(self.conn.account, '_session', None) or requests.Session()
            
            # PROTEÇÃO: Adicionado timeout=15
            resp = session.get(url, params=params, headers=headers, timeout=15)
            resp.raise_for_status()
            if resp.status_code == 206:
                raise ValueError("Resposta parcial.")
            shared_servers = resp.json()
            
            return {str(s['invitedId']): s for s in shared_servers
                    if s.get("machineIdentifier") == self.conn.plex.machineIdentifier}
        except Exception:
            logger.warning("Falha ao consultar compartilhamentos do Plex.")
            return {}

    def _get_share_data(self, media_user_id):
        return self._partilhas().get(str(media_user_id))

    def update_user_libraries(self, media_user_id, library_titles, allow_sync=None, bulk_mode=False, *, mapa=None, partilhas=None):
        """Atualiza as bibliotecas e Downloads usando a API V2 Nativa (Método POST rigoroso)."""
        if not self.conn.account or not self.conn.plex:
            return {"success": False, "message": _("Plex não configurado.")}

        if str(self.conn.account.id) == str(media_user_id):
            return {"success": True, "message": _("O administrador tem acesso total por defeito.")}
            
        try:
            # 1. Obtém o ID da partilha e configurações atuais usando o endpoint V2
            share_data = self._get_share_data(media_user_id) if partilhas is None else partilhas.get(str(media_user_id))
            if not share_data:
                raise ValueError("Compartilhamento não encontrado na API da Plex. O usuário já aceitou o convite?")
                
            shared_server_id = share_data.get("id")
            
            # 2. Configura as permissões, mantendo o que não queremos alterar
            if allow_sync is None:
                allow_sync = share_data.get("allowSync")
            if type(allow_sync) is not bool or not shared_server_id:
                return {"success": False, "message": _("Permissões indisponíveis.")}
                
            settings = {
                "allowSync": allow_sync,
                "allowChannels": share_data.get("allowChannels", False),
                "allowCameraUpload": share_data.get("allowCameraUpload", False),
                "filterMovies": share_data.get("filterMovies", ""),
                "filterMusic": share_data.get("filterMusic", ""),
                "filterPhotos": share_data.get("filterPhotos", None),
                "filterTelevision": share_data.get("filterTelevision", ""),
                "filterAll": share_data.get("filterAll", None),
                "allowSubtitleAdmin": share_data.get("allowSubtitleAdmin", False),
                "allowTuners": share_data.get("allowTuners", 0),
            }
            
            # 3. Converte os Títulos das Bibliotecas para os IDs Globais
            if mapa is None:
                mapa = self._get_all_library_global_ids()
            if not mapa or not library_titles or any(t not in mapa for t in library_titles):
                return {"success": False, "message": _("Bibliotecas indisponíveis.")}
            section_ids = [int(mapa[t]) for t in library_titles]

            # 4. Envia o pedido usando POST (Como exigido pela API v2) com Payload JSON estrito
            url = f"https://clients.plex.tv/api/v2/shared_servers/{shared_server_id}"
            
            params = {
                "X-Plex-Product": "PlexPanel",
                "X-Plex-Version": "1.0",
                "X-Plex-Client-Identifier": getattr(self.conn.account, 'uuid', 'PlexPanel'),
                "X-Plex-Token": self.conn.account.authToken,
                "X-Plex-Platform": "Web",
                "X-Plex-Platform-Version": "1.0",
                "X-Plex-Features": "external-media,indirect-media,hub-style-list",
                "X-Plex-Language": "pt",
            }
            headers = {"Accept": "application/json", "Content-Type": "application/json"}
            
            payload = {
                "settings": settings,
                "librarySectionIds": section_ids,
            }
            
            session = getattr(self.conn.account, '_session', None) or requests.Session()

            # PROTEÇÃO: Adicionado timeout=15
            resp = session.post(url, params=params, headers=headers, json=payload, timeout=15)
            resp.raise_for_status()
            if resp.status_code == 206:
                raise ValueError("Resposta parcial.")
            
            # 6. Registo na Base de Dados Local (Movido para antes da limpeza de cache)
            profile = self.data_manager.get_user_profile(media_user_id)
            if profile:
                salvo = self.data_manager.set_user_profile(media_user_id, {
                    'libraries': json.dumps(library_titles), 'allow_downloads': allow_sync,
                })
                if not salvo:
                    return dict(success=False, reason='persistence')

            # 5. Otimização Bulk: Evita sobrecarga de API (sleep) e invalidações de cache constantes
            if not bulk_mode:
                time.sleep(1.0)
                self.conn.account._users = None
                self.invalidate_user_cache()
                
            return {"success": True, "message": _("Bibliotecas e permissões de download atualizadas com sucesso!")}
            
        except Exception:
            logger.warning("Falha ao atualizar bibliotecas do Plex.")
            return {"success": False, "message": _("Falha ao atualizar bibliotecas.")}

    def update_all_users_libraries(self, library_titles, *, ids=None, ignorados=0, versoes=None):
        if ids is None:
            versoes, ignorados = alvos_do_diretorio(self, 'plex')
            ids = list(versoes)
        mapa = self._get_all_library_global_ids() if ids else {}
        partilhas = self._partilhas() if mapa else {}

        def aplicar(uid):
            return self.update_user_libraries(uid, library_titles, bulk_mode=True, mapa=mapa, partilhas=partilhas)

        resultado = executar_lote(ids, ignorados, self.data_manager, 'plex', aplicar,
                                   versoes=versoes, bibliotecas=True)
        self.invalidate_user_cache()
        return resultado

    def block_user(self, media_user_id, reason='manual'):
        user_to_block = self.get_user_by_id(media_user_id)
        profile = self.data_manager.get_user_profile(media_user_id)
        if profile and profile.get('is_admin'):
            return {"success": False, "message": "Contas de Administrador não podem ser bloqueadas."}

        username = user_to_block['username'] if user_to_block else str(media_user_id)
        try:
            self.data_manager.add_blocked_user(media_user_id, username, reason=reason)
            if self.stream_manager:
                self.stream_manager.block_user_sessions(media_user_id, reason="O seu acesso ao servidor foi bloqueado pelo administrador.")
            return {"success": True, "message": _("Usuário bloqueado.")}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def unblock_user(self, media_user_id):
        # ⚡ Aqui fazia-se um `get_user_by_id()` — uma chamada de rede ao Plex — só
        # para montar um `username` que nada lia a seguir. Quem regista quem foi
        # desbloqueado é a auditoria, na rota (`utilizador.desbloquear`), que já
        # tem o nome. O `block_user` precisa mesmo do dele: vai para a tabela.
        try:
            self.data_manager.remove_blocked_user(media_user_id)
            logger.info(f"Utilizador {media_user_id} desbloqueado.")
            return {"success": True, "message": _("Usuário desbloqueado.")}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @serializar_seerr
    def remove_user(self, media_user_id):
        profile = self.data_manager.get_user_profile(media_user_id)
        if not profile: return {"success": False, "message": _("Usuário não encontrado.")}
        if not self.conn.account: return {"success": False, "message": _("O Plex não está configurado.")}

        username, email = profile.get('username'), profile.get('email')
        try:
            if self.stream_manager: self.stream_manager.block_user_sessions(media_user_id, "A sua conta está a ser removida.")
            if profile.get('overseerr_access') and (email or profile.get('username')):
                self.overseerr_manager.remove_user(email, username=profile.get('username'))
            self._remove_plex_friend(media_user_id, email, username)
            self._deactivate_user_profile(media_user_id, profile)
            return {"success": True, "message": _("Usuário desativado."), "username": username}
        except Exception as e:
            return {"success": False, "message": str(e)}

    def _remove_plex_friend(self, media_user_id, email, username):
        user_removed = False
        try:
            self.conn.account._users = None 
            friend_to_remove = next((u for u in self.conn.account.users() if str(u.id) == str(media_user_id)), None)
            if friend_to_remove:
                self.conn.account.removeFriend(friend_to_remove)
                user_removed = True
        except Exception as e: 
            logger.debug(f"Não foi possível remover amigo Plex pelo objeto de amigo: {e}")

        if not user_removed and (email or username):
            try:
                self.conn.account._users = None 
                self.conn.account.removeFriend(email or username)
            except Exception as e: 
                logger.debug(f"Não foi possível remover amigo Plex por email/username: {e}")

    def _deactivate_user_profile(self, media_user_id, profile):
        from app.extensions import scheduler
        profile['status'], profile['expiration_date'] = 'inactive', None
        for job_key in ['trial_job_id', 'expiration_job_id']:
            if profile.get(job_key):
                try: scheduler.remove_job(profile[job_key])
                except JobLookupError: pass
                profile[job_key] = None
        self.data_manager.set_user_profile(media_user_id, profile)
        self.data_manager.remove_blocked_user(media_user_id)
        self.invalidate_user_cache()

    @serializar_seerr
    def toggle_overseerr_access(self, media_user_id, access: bool):
        user_info = self.get_user_by_id(media_user_id)
        if not user_info: return {"success": False, "message": _("Usuário não encontrado.")}
        result = alterar_acesso(self.data_manager, self.overseerr_manager, media_user_id,
                                access, user_info, 'plex')
        if result.get("success"):
            return {"success": True, "message": "Sucesso."}
        return {"success": False, "message": "Erro."}
