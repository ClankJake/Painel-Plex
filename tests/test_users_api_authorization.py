# tests/test_users_api_authorization.py
"""
Testes de autorização das rotas de utilizadores.

O painel guarda o histórico de pagamentos de cada pessoa (datas, valores,
provedor). Só o próprio e o administrador o podem ver — e é isso que estes
testes garantem, para que uma regressão na condição de acesso não volte a
expor os dados de uns aos outros.
"""

import pytest

pytestmark = pytest.mark.integration


@pytest.fixture()
def configurada(config_file):
    """Marca a aplicação como já configurada (sai do assistente de instalação)."""
    return config_file(IS_CONFIGURED=True, ADMIN_USER="dono", ADMIN_USER_ID="1")


def _criar_perfil(media_user_id):
    """
    Cria o perfil local do utilizador.

    A aplicação encerra a sessão de quem não tem perfil na base de dados
    (`auth.before_request`), por isso um utilizador comum só chega às rotas da
    API se existir mesmo.
    """
    from app.extensions import db
    from app.models import UserProfile

    perfil = UserProfile(
        media_user_id=media_user_id,
        username=f"utilizador-{media_user_id}",
        email=f"utilizador-{media_user_id}@exemplo.test",
        status="active",
    )
    db.session.add(perfil)
    db.session.commit()
    return perfil


def _autenticar(client, media_user_id, role):
    """
    Coloca o cliente de teste autenticado como um utilizador concreto.

    O `user_loader` da aplicação reconstrói o utilizador a partir de
    `session['user_details']`, por isso basta semear a sessão — não é preciso
    percorrer todo o fluxo de PIN do Plex.
    """
    with client.session_transaction() as sessao:
        sessao["user_details"] = {
            "id": str(media_user_id),
            "username": f"utilizador-{media_user_id}",
            "email": f"utilizador-{media_user_id}@exemplo.test",
            "role": role,
        }
        sessao["_user_id"] = str(media_user_id)
        sessao["_fresh"] = True


class TestHistoricoDePagamentos:
    """
    🐛 Regressão: a verificação era `not current_user.is_admin`. Como `is_admin`
    é um MÉTODO, a expressão avaliava o objeto do método (sempre verdadeiro) e a
    condição nunca se cumpria. Qualquer pessoa autenticada conseguia ler o
    histórico de pagamentos de qualquer outra.
    """

    def test_recusa_ver_o_historico_de_outro_utilizador(self, client, configurada, db_session):
        _criar_perfil(111)
        _autenticar(client, media_user_id=111, role="user")

        resposta = client.get("/api/users/payments/222")

        assert resposta.status_code == 403
        assert resposta.get_json()["success"] is False

    def test_permite_ver_o_proprio_historico(self, client, configurada, db_session):
        _criar_perfil(111)
        _autenticar(client, media_user_id=111, role="user")

        resposta = client.get("/api/users/payments/111")

        assert resposta.status_code == 200
        assert resposta.get_json()["success"] is True

    def test_o_administrador_ve_o_historico_de_qualquer_um(self, client, configurada, db_session):
        _autenticar(client, media_user_id=1, role="admin")

        resposta = client.get("/api/users/payments/222")

        assert resposta.status_code == 200
        assert resposta.get_json()["success"] is True

    def test_exige_autenticacao(self, client, configurada, db_session):
        resposta = client.get("/api/users/payments/222")

        assert resposta.status_code in (302, 401)


class TestPaginaDeUtilizadores:
    """
    A página injeta a configuração no `<script id="users-script">` através de
    atributos `data-*`. Se um deles deixar de ser renderizado, o JavaScript
    passa a usar um valor de reserva em silêncio — foi exatamente o que
    aconteceu com o `data-app-base-url`.
    """

    def test_injeta_a_url_base_configurada(self, client, config_file, db_session):
        config_file(
            IS_CONFIGURED=True,
            ADMIN_USER="dono",
            ADMIN_USER_ID="1",
            APP_BASE_URL="https://painel.exemplo.test/",
        )
        _autenticar(client, media_user_id=1, role="admin")

        pagina = client.get("/users").get_data(as_text=True)

        assert 'data-app-base-url="https://painel.exemplo.test/"' in pagina

    def test_renderiza_as_chaves_de_traducao_usadas_pelo_javascript(self, client, configurada, db_session):
        """
        🐛 Regressão: `i18n.exhausted` era lido pelo `ui.js` para o crachá
        "Esgotado" de um convite, mas a chave nunca era renderizada — o texto
        ficava sempre na versão de reserva, em português, mesmo noutro idioma.
        """
        _autenticar(client, media_user_id=1, role="admin")

        pagina = client.get("/users").get_data(as_text=True)

        for chave in ("data-i18n-exhausted", "data-i18n-expired-on", "data-i18n-created-at"):
            assert chave in pagina, f"Falta o atributo {chave} na página de utilizadores."


class TestLimiteDeTelas:
    """
    🐛 REGRESSÃO: estas rotas escreviam `profile['screen_limit']` diretamente na
    base de dados, sem passar pela fachada. Nos servidores que sabem impor o
    limite (o `MaxActiveSessions` do Jellyfin), o servidor ficava com o valor da
    data do convite para sempre — e essa é a ÚNICA defesa que um reprodutor não
    pode ignorar. Quem mudasse de plano continuava limitado (ou ilimitado) pelo
    valor antigo do lado do servidor.
    """

    class FachadaEspia:
        def __init__(self, utilizadores=None):
            self.limites = []
            self._utilizadores = utilizadores or []

        def update_screen_limit(self, user_id, screens):
            self.limites.append((str(user_id), screens))
            from app import extensions
            extensions.data_manager.set_user_profile(user_id, {"screen_limit": screens})

        def get_all_users(self, force_refresh=False):
            return list(self._utilizadores)

        def get_user_by_id(self, user_id):
            return next((u for u in self._utilizadores if str(u['id']) == str(user_id)), None)

    @pytest.fixture()
    def espia(self, monkeypatch):
        from app import extensions
        extensions.limiter.reset()  # Cada cenário de prévia representa uma sessão independente.
        from app.blueprints.api import decorators as decorators_module

        def instalar(utilizadores=None):
            fachada = self.FachadaEspia(utilizadores)
            # O `user_lookup_by_id` guarda o backend POR VALOR (`from
            # ...extensions import media_server`): sem o substituir também lá, o
            # decorador continua a perguntar ao backend real e a rota nem chega
            # a correr. É a mesma armadilha que obriga a reiniciar o painel ao
            # trocar de servidor.
            monkeypatch.setattr(extensions, "media_server", fachada)
            monkeypatch.setattr(decorators_module, "media_server", fachada)
            return fachada

        return instalar

    def test_alterar_o_limite_de_um_utilizador_passa_pela_fachada(self, client, configurada, db_session, espia):
        _criar_perfil(111)
        fachada = espia([{"id": "111", "username": "utilizador-111"}])
        _autenticar(client, media_user_id=1, role="admin")

        resposta = client.post("/api/users/update-limit", json=dict(media_user_id="111", screens=3,
                               version=client.get('/api/users/profile/111').json['limit_version']))

        assert resposta.status_code == 200
        assert fachada.limites == [("111", 3)]

    def _confirmar(self, client, **corpo):
        rota = '/api/users/update-all-limits'
        previa = client.post(rota, json=dict(preview=True, **corpo)).json
        return client.post(rota, json=dict(scope=previa['scope'], **corpo))

    def test_o_limite_global_passa_pela_fachada_para_cada_um(self, client, configurada, db_session, espia):
        _criar_perfil(111)
        _criar_perfil(222)
        fachada = espia([
            {"id": "111", "username": "utilizador-111"},
            {"id": "222", "username": "utilizador-222"},
        ])
        _autenticar(client, media_user_id=1, role="admin")

        resposta = self._confirmar(client, screens=2)

        assert resposta.status_code == 200
        assert sorted(fachada.limites) == [("111", 2), ("222", 2)]

    def test_o_limite_global_nao_se_aplica_ao_proprio_administrador(self, client, configurada, db_session, espia):
        _criar_perfil(1)
        _criar_perfil(111)
        fachada = espia([
            {"id": "1", "username": "dono"},
            {"id": "111", "username": "utilizador-111"},
        ])
        _autenticar(client, media_user_id=1, role="admin")

        self._confirmar(client, screens=2)

        assert fachada.limites == [("111", 2)]


    @pytest.mark.parametrize('valor', [None, True, False, 1.5, 2.0, '2', 'erro', -2, 7, {}, []])
    @pytest.mark.parametrize('rota', ['update-limit', 'update-all-limits'])
    def test_limite_invalido_nao_grava(self, valor, rota, client, configurada, db_session, espia):
        fachada = espia([dict(id='111', username='ana')])
        _autenticar(client, media_user_id=1, role='admin')
        corpo = dict(media_user_id='111', screens=valor)
        assert client.post('/api/users/' + rota, json=corpo).status_code == 400
        assert fachada.limites == []

    def test_remocao_global_precisa_ser_explicita(self, client, configurada, db_session, espia):
        _criar_perfil(111)
        fachada = espia([dict(id='111', username='ana')])
        _autenticar(client, media_user_id=1, role='admin')
        rota = '/api/users/update-all-limits'
        assert client.post(rota, json={}).status_code == 400
        assert client.post('/api/users/update-limit', json=dict(media_user_id='111', screens=-1)).status_code == 400
        assert self._confirmar(client, screens=-1).json['updated'] == 1
        assert fachada.limites == [('111', 0)]

    def test_previa_falhas_e_repeticao(self, client, configurada, db_session, espia, monkeypatch):
        from unittest.mock import Mock
        from app.services import audit
        registrar = Mock()
        monkeypatch.setattr(audit, 'registar', registrar)
        for uid in (1, 111, 222, 333):
            _criar_perfil(uid)
        usuarios = [dict(id=str(uid), username=str(uid), is_admin=uid == 333)
                    for uid in (1, 111, 222, 333, 444)]
        fachada = espia(usuarios)
        _autenticar(client, media_user_id=1, role='admin')

        def aplicar(uid, telas):
            fachada.limites.append(uid)
            if uid == '111':
                raise RuntimeError('segredo')
            return dict(success=True)

        fachada.update_screen_limit = aplicar
        rota = '/api/users/update-all-limits'
        previa = client.post(rota, json=dict(screens=2, preview=True)).json
        assert previa['eligible'] == 2 and not fachada.limites
        resumo = client.post(rota, json=dict(screens=2, scope=previa['scope'])).json
        assert resumo['partial'] and not resumo['success']
        assert resumo['processed'] == 2 and resumo['skipped'] == 3
        assert resumo['updated'] == resumo['failed'] == 1
        assert resumo['failures'] == [dict(id='111', reason='failed')]
        assert registrar.call_args.kwargs['detalhes']['failed'] == 1
        tentativa = dict(screens=2, retry_ids=['111', '333'], retry_ref=resumo['retry_ref'])
        assert client.post(rota, json=dict(preview=True, **tentativa)).status_code == 409
        tentativa['retry_ids'] = ['111']
        total = self._confirmar(client, **tentativa).json
        assert not total['success'] and not total['partial'] and total['failed'] == 1
        assert fachada.limites.count('222') == 1
        usuarios[1]['is_disabled'] = True
        assert client.post(rota, json=dict(screens=2, scope=previa['scope'])).status_code == 409
        tentativa['retry_ref'] = total['retry_ref']
        assert client.post(rota, json=dict(preview=True, **tentativa)).json['eligible'] == 0
        assert client.post(rota, json=dict(screens=2, retry_ids=[])).status_code == 400

    @pytest.mark.parametrize('mudanca', [
        {'screen_limit': 4}, {'expiration_date': '2032-05-12'}, {'last_reactivation_time': 123.0}
    ])
    def test_lote_preserva_plano_recente(self, client, configurada, db_session, espia, data_manager, mudanca):
        _criar_perfil(111)
        _criar_perfil(222)
        data_manager.set_user_profile('111', {'screen_limit': 1})
        fachada = espia([dict(id=str(uid), username=str(uid)) for uid in (111, 222)])
        _autenticar(client, media_user_id=1, role="admin")
        rota = '/api/users/update-all-limits'
        previa = client.post(rota, json=dict(screens=2, preview=True)).json
        data_manager.set_user_profile('111', mudanca)
        resumo = client.post(rota, json=dict(screens=2, scope=previa['scope'])).json
        assert fachada.limites == [('222', 2)]
        assert data_manager.get_user_profile('111')['screen_limit'] == mudanca.get('screen_limit', 1)
        assert resumo['conflicts'] == 1 and resumo['failed'] == 0
        assert resumo['issues'] == [dict(id='111', reason='profile_changed')]

    def test_pagamento_confirmado_posterior_a_previa(self, client, configurada, db_session, espia, data_manager):
        from app.services import pendencias
        from app.locks import trava_por_chave

        _criar_perfil(111)
        espia([dict(id='111', username='ana')])
        _autenticar(client, media_user_id=1, role='admin')
        dados = data_manager
        dados.set_user_profile('111', dict(screen_limit=1))
        rota = '/api/users/update-all-limits'
        previa = client.post(rota, json=dict(screens=2, preview=True)).json
        dados.create_pix_payment('teste', '111', 'ana', 10, 'EFI', 4, 'ref', is_proration=True)
        dados.update_pix_payment_status('teste', 'PROCESSANDO')
        with trava_por_chave('acesso', '111'):
            assert dados.concluir_upgrade_pix('teste', '111', 4)
        resultado = client.post(rota, json=dict(screens=2, scope=previa['scope'])).json
        assert not resultado['success'] and resultado['conflicts'] == 1 and not resultado['retry_ids']
        assert dados.get_user_profile('111')['screen_limit'] == 4
        assert dados.get_pix_payment('teste')['status'] == 'CONCLUIDA'
        assert pendencias.existe('telas', '111')

    @pytest.mark.parametrize('motivo', ['ausente', 'usada', 'expirada', 'valor', 'servidor', 'operador',
                                       'alvos', 'repeticao', 'padrao'])
    def test_confirmacao_obrigatoria(self, client, configurada, db_session, espia, motivo, monkeypatch, config_file):
        from app.extensions import cache
        _criar_perfil(111)
        usuarios = [dict(id='111', username='ana')]
        fachada = espia(usuarios)
        fachada.get_server_identifier = lambda: 'servidor-1'
        fachada.informar_limites = lambda _: dict(plugin=True, default=2)
        _autenticar(client, media_user_id=1, role='admin')
        rota = '/api/users/update-all-limits'
        if motivo == 'expirada':
            original = cache.set
            def expirar(k, v, timeout=None, **kw):
                if k.startswith('previa:'):
                    assert 0 < timeout <= 180
                    timeout = -1
                return original(k, v, timeout=timeout, **kw)
            monkeypatch.setattr(cache, 'set', expirar)
        corpo = {'screens': -1}
        previa = client.post(rota, json=dict(preview=True, **corpo)).json
        assert previa['stream_policy']['default'] == 2
        if motivo != 'ausente':
            corpo['scope'] = previa['scope']
        if motivo == 'usada':
            assert client.post(rota, json=corpo).json['updated'] == 1
            fachada.limites.clear()
        elif motivo == 'valor':
            corpo['screens'] = 2
        elif motivo == 'servidor':
            fachada.get_server_identifier = lambda: 'outro'
        elif motivo == 'operador':
            from flask import g
            g.pop('_login_user', None)  # O contexto de app da fixture atravessa os dois pedidos.
            config_file(IS_CONFIGURED=True, ADMIN_USER='utilizador-55', ADMIN_USER_ID='55')
            _autenticar(client, media_user_id=55, role='admin')
        elif motivo == 'alvos':
            usuarios[0]['is_disabled'] = True
        elif motivo == 'repeticao':
            corpo['retry_ids'] = ['111']
        elif motivo == 'padrao':
            fachada.informar_limites = lambda _: dict(plugin=True, default=3)
        assert client.post(rota, json=corpo).status_code == 409
        assert not fachada.limites

    @pytest.mark.parametrize('momento', ['antes', 'depois', 'encadeada'])
    def test_pagamento_entre_falha_e_repeticao(self, client, configurada, db_session, espia, data_manager, momento):
        from app.locks import trava_por_chave
        from app.services import pendencias
        _criar_perfil(111)
        fachada = espia([dict(id='111', username='ana')])
        _autenticar(client, media_user_id=1, role='admin')
        data_manager.set_user_profile('111', dict(screen_limit=1))
        aplicar = fachada.update_screen_limit
        fachada.update_screen_limit = lambda *a: dict(success=False, reason='persistence')
        rota = '/api/users/update-all-limits'
        corpo = dict(screens=2)
        for _ in range(3 if momento == 'encadeada' else 1):
            falha = self._confirmar(client, **corpo).json
            assert falha['retry_ids'] == ['111']
            corpo.update(retry_ids=['111'], retry_ref=falha.get('retry_ref'))
        fachada.update_screen_limit = aplicar
        if momento == 'depois':
            previa = client.post(rota, json=dict(preview=True, **corpo)).json
        data_manager.create_pix_payment('teste', '111', 'ana', 10, 'EFI', 4, 'ref', is_proration=True)
        data_manager.update_pix_payment_status('teste', 'PROCESSANDO')
        with trava_por_chave('acesso', '111'):
            assert data_manager.concluir_upgrade_pix('teste', '111', 4)
        if momento != 'depois':
            previa = client.post(rota, json=dict(preview=True, **corpo)).json
        resultado = client.post(rota, json=dict(scope=previa['scope'], **corpo)).json if previa['eligible'] else previa
        assert data_manager.get_user_profile('111')['screen_limit'] == 4
        assert data_manager.get_pix_payment('teste')['status'] == 'CONCLUIDA'
        assert pendencias.existe('telas', '111')
        assert resultado['conflicts'] == 1 and not resultado.get('retry_ids')
        assert resultado['issues'] == [dict(id='111', reason='profile_changed')]
        if momento != 'depois':
            assert previa['eligible'] == 0 and not previa.get('scope')

    def test_repeticao_depois_de_edicao_individual(self, client, configurada, db_session, espia, data_manager):
        _criar_perfil(111)
        fachada = espia([dict(id='111', username='ana')])
        _autenticar(client, media_user_id=1, role='admin')
        aplicar = fachada.update_screen_limit
        fachada.update_screen_limit = lambda *args: dict(success=False, reason='persistence')
        resumo = self._confirmar(client, screens=2).json
        falhas = resumo['retry_ids']
        assert falhas == ['111']
        fachada.update_screen_limit = aplicar
        rota = '/api/users/update-all-limits'
        corpo = dict(screens=2, retry_ids=falhas, retry_ref=resumo['retry_ref'])
        previa = client.post(rota, json=dict(preview=True, **corpo)).json
        versao = client.get('/api/users/profile/111').json['limit_version']
        edicao = dict(media_user_id='111', screens=4, version=versao)
        assert client.post('/api/users/update-limit', json=edicao).status_code == 200
        conflito = client.post(rota, json=dict(scope=previa['scope'], **corpo)).json
        assert conflito['conflicts'] == 1 and not conflito['retry_ids']
        assert data_manager.get_user_profile('111')['screen_limit'] == 4
        assert client.post(rota, json=dict(preview=True, **corpo)).status_code == 409
        assert self._confirmar(client, screens=2).json['updated'] == 1

    def test_reconciliar_exige_que_o_servidor_ainda_confirme(self, client, configurada, db_session,
                                                             espia, data_manager):
        _criar_perfil(111)
        fachada = espia([dict(id='111', username='ana')])
        fachada.get_libraries = lambda: [dict(title='Filmes')]
        _autenticar(client, media_user_id=1, role='admin')
        rota = '/api/users/update-libraries'
        atual = dict(success=True, libraries=['Filmes'], allow_sync=False)
        fachada.get_user_libraries = lambda uid: atual
        corpo = dict(media_user_id='111', libraries=['Filmes'], allow_sync=True,
                     version=client.get('/api/users/libraries/111').json['version'])
        fachada.update_user_libraries = lambda *a, **kw: dict(success=False, reason='local_pending')
        resposta = client.post(rota, json=corpo)
        assert resposta.status_code == 202 and resposta.json['pending']
        fachada.update_user_libraries = lambda *a, **kw: pytest.fail('Não repetir o POST')
        corpo['reconcile'] = True
        assert client.post(rota, json=corpo).status_code == 409
        atual['allow_sync'] = True
        assert client.post(rota, json=corpo).status_code == 409
        corpo['version'] = client.get('/api/users/libraries/111').json['version']
        assert client.post(rota, json=corpo).json['success']
        assert data_manager.get_user_profile('111')['allow_downloads'] is True

    @pytest.mark.parametrize('motivo', ['ausente', 'expirada', 'inexistente', 'consumida', 'servidor',
                                       'operador', 'valor', 'duplicada', 'outra_acao'])
    def test_referencia_de_repeticao(self, client, configurada, db_session, espia, motivo, config_file, monkeypatch):
        from app.extensions import cache
        _criar_perfil(111)
        fachada = espia([dict(id='111', username='ana')])
        fachada.get_server_identifier = lambda: 'servidor'
        aplicar = fachada.update_screen_limit
        fachada.update_screen_limit = lambda *a: dict(success=False, reason='timeout')
        _autenticar(client, media_user_id=1, role='admin')
        gravar = cache.set

        def expirar(chave, valor, timeout=None, **opcoes):
            if chave.startswith('repeticao:'):
                assert 0 < timeout <= 600
                if motivo == 'expirada':
                    timeout = -1
            return gravar(chave, valor, timeout=timeout, **opcoes)

        monkeypatch.setattr(cache, 'set', expirar)
        r = self._confirmar(client, screens=2).json
        fachada.update_screen_limit = aplicar
        rota = '/api/users/update-all-limits'
        corpo = dict(preview=True, screens=2, retry_ids=['111'], retry_ref=r['retry_ref'])
        if motivo == 'ausente':
            del corpo['retry_ref']
        elif motivo == 'inexistente':
            corpo['retry_ref'] = 'x' * 43
        elif motivo == 'duplicada':
            corpo['retry_ids'].append(111)
        elif motivo == 'servidor':
            fachada.get_server_identifier = lambda: 'novo'
        elif motivo == 'valor':
            corpo['screens'] = 5
        elif motivo == 'outra_acao':
            fachada.get_libraries = lambda: [dict(title='Filmes')]
            rota = '/api/users/update-all-libraries'
            corpo['libraries'] = ['Filmes']
        elif motivo == 'operador':
            from flask import g
            g.pop('_login_user', None)
            config_file(IS_CONFIGURED=True, ADMIN_USER='utilizador-55', ADMIN_USER_ID='55')
            _autenticar(client, media_user_id=55, role='admin')
        elif motivo == 'consumida':
            aba1, aba2 = [client.post(rota, json=corpo).json['scope'] for _ in range(2)]
            del corpo['preview']
            assert client.post(rota, json=dict(scope=aba1, **corpo)).json['updated'] == 1
            corpo['scope'] = aba2
        resposta = client.post(rota, json=corpo)
        assert resposta.status_code == 409 and resposta.json['reason'] == 'invalid_retry'
        assert fachada.limites == ([('111', 2)] if motivo == 'consumida' else [])

    @pytest.mark.parametrize('mudanca,bibliotecas', [
        ({'expiration_date': '2035-01-01'}, False), ({'trial_end_date': '2035-02-10'}, False),
        ({'screen_limit': 4}, False), ({'pending_invite_link': 'pendente'}, False),
        ({'libraries': '["4K"]'}, True), ({'allow_downloads': True}, True),
        ({'last_reactivation_time': 100.0}, True), ({'status': 'inactive'}, True),
        ({'media_server_type': 'jellyfin'}, True),
    ])
    def test_repeticao_separa_conflitos(self, client, configurada, db_session, data_manager, espia,
                                        mudanca, bibliotecas):
        from app.services.media_server.administracao import executar_lote
        for uid in (111, 222):
            _criar_perfil(uid)
            data_manager.set_user_profile(uid, dict(screen_limit=1, allow_downloads=False, media_server_type='plex'))
        fachada = espia([dict(id=str(uid), username=str(uid)) for uid in (111, 222)])
        _autenticar(client, media_user_id=1, role='admin')
        aplicados = []

        def atualizar(titulos, *, ids, ignorados, versoes):
            def aplicar(uid):
                aplicados.append(uid)
                return dict(success=True)
            return executar_lote(ids, ignorados, data_manager, 'plex', aplicar, versoes=versoes, bibliotecas=True)

        fachada.get_libraries = lambda: [dict(title='Filmes')]
        fachada.update_all_users_libraries = atualizar
        if bibliotecas:
            rota, corpo = '/api/users/update-all-libraries', dict(libraries=['Filmes'])
        else:
            rota, corpo = '/api/users/update-all-limits', dict(screens=2)
        from app.locks import trava_por_chave
        previa = client.post(rota, json=dict(preview=True, **corpo)).json
        with trava_por_chave('acesso', '111'), trava_por_chave('acesso', '222'):
            r = client.post(rota, json=dict(scope=previa['scope'], **corpo)).json
        assert r['busy'] == 2
        corpo.update(retry_ref=r['retry_ref'], retry_ids=r['retry_ids'])
        salvo = data_manager.set_user_profile('111', mudanca)
        data_manager.set_user_profile('222', dict(screen_limit=3) if bibliotecas else dict(allow_downloads=True))
        previa = client.post(rota, json=dict(preview=True, **corpo)).json
        assert previa['original_failed'] == 2 and previa['eligible'] == previa['excluded'] == previa['conflicts'] == 1
        resultado = client.post(rota, json=dict(scope=previa['scope'], **corpo)).json
        assert resultado['issues'] == [dict(id='111', reason='profile_changed')]
        assert resultado['updated'] == resultado['conflicts'] == 1 and resultado['partial']
        assert resultado['total'] == 2 and not resultado['skipped'] and not resultado['retry_ids']
        assert data_manager.get_user_profile('111') == salvo
        assert aplicados == ['222'] if bibliotecas else fachada.limites == [('222', 2)]

    @pytest.mark.parametrize('mudanca', ['upgrade', 'outra_aba', 'renovacao', 'sem_versao', 'outro_usuario'])
    def test_limite_individual_exige_versao_atual(self, client, configurada, db_session, espia, data_manager, mudanca):
        _criar_perfil(111)
        _criar_perfil(222)
        fachada = espia([dict(id=str(uid), username=str(uid)) for uid in (111, 222)])
        _autenticar(client, media_user_id=1, role='admin')
        data_manager.set_user_profile('111', dict(screen_limit=2))
        rota = '/api/users/update-limit'
        corpo = dict(media_user_id='111', screens=1, version=client.get('/api/users/profile/111').json['limit_version'])
        if mudanca == 'outra_aba':
            assert client.post(rota, json={**corpo, 'screens': 4}).status_code == 200
        elif mudanca == 'upgrade':
            data_manager.set_user_profile('111', dict(screen_limit=4))
        elif mudanca == 'renovacao':
            data_manager.set_user_profile('111', dict(expiration_date='2036-01-02'))
        elif mudanca == 'sem_versao':
            del corpo['version']
        else:
            corpo['media_user_id'] = '222'
        antes = data_manager.get_all_user_profiles()
        resposta = client.post(rota, json=corpo)
        assert resposta.status_code == 409 and resposta.json['reason'] == 'profile_changed'
        assert data_manager.get_all_user_profiles() == antes
        assert fachada.limites == ([('111', 4)] if mudanca == 'outra_aba' else [])

    @pytest.mark.parametrize('mudanca', ['durante_leitura', 'downloads', 'remota', 'download_remoto', 'incompleta', 'nula'])
    def test_versao_de_acessos_inclui_leitura_remota(self, client, configurada, db_session, espia, data_manager, mudanca):
        _criar_perfil(111)
        fachada = espia([dict(id='111', username='ana')])
        fachada.get_libraries = lambda: [dict(title='Filmes'), dict(title='4K')]
        fachada.update_user_libraries = lambda *a, **kw: pytest.fail('Não deve gravar remotamente')
        _autenticar(client, media_user_id=1, role='admin')
        atual = dict(success=True, libraries=['Filmes'], allow_sync=False)
        data_manager.set_user_profile('111', dict(allow_downloads=False))

        def ler(uid):
            if mudanca == 'durante_leitura':
                data_manager.set_user_profile(uid, dict(libraries='["Filmes", "4K"]'))
                fachada.get_user_libraries = lambda uid: atual
            return atual

        fachada.get_user_libraries = ler
        versao = client.get('/api/users/libraries/111').json['version']
        if mudanca == 'downloads':
            data_manager.set_user_profile('111', dict(allow_downloads=True))
        elif mudanca == 'remota':
            atual['libraries'].append('4K')
        elif mudanca == 'download_remoto':
            atual['allow_sync'] = True
        elif mudanca == 'incompleta':
            atual['stale'] = True
        elif mudanca == 'nula':
            fachada.get_user_libraries = lambda uid: None
        antes = data_manager.get_user_profile('111')
        corpo = dict(media_user_id='111', libraries=['Filmes'], allow_sync=False, version=versao)
        resposta = client.post('/api/users/update-libraries', json=corpo)
        assert resposta.status_code == (503 if mudanca in ('incompleta', 'nula') else 409)
        assert data_manager.get_user_profile('111') == antes

    def test_bibliotecas_invalidas_nao_removem_acesso(self, client, configurada, db_session, espia):
        fachada = espia([dict(id='111', username='ana')])
        _autenticar(client, media_user_id=1, role='admin')
        fachada.get_libraries = lambda: [dict(title='Séries')]
        for libs in (None, [], ['Filmes'], ['Séries', 'erro'], ['Séries', 'Séries']):
            assert client.post('/api/users/update-all-libraries', json=dict(libraries=libs)).status_code == 400
        corpo = dict(libraries=['Séries'], media_user_id=111, allow_sync='false')
        assert client.post('/api/users/update-libraries', json=corpo).status_code == 400
        fachada.get_libraries = lambda: []
        assert client.post('/api/users/update-all-libraries', json=dict(libraries=['Séries'])).status_code == 400


class TestMinhaContaDoAdministrador:
    """
    🐛 REGRESSÃO REPORTADA (AttributeError em `_get_expiration_details`): o
    administrador abria a "Minha Conta" e a rota rebentava.

    O administrador NÃO TEM PERFIL LOCAL, por desenho: o login dele devolve na
    primeira ramificação de `_autorizar_e_iniciar_sessao`, antes da parte que
    cria perfis, e a sincronização da lista de utilizadores salta-o de
    propósito (`username != admin_username`). No Plex ele nem sequer aparece na
    lista de amigos do servidor. Estas rotas assumiam um dicionário.
    """

    @pytest.fixture(autouse=True)
    def sem_servicos_externos(self, monkeypatch):
        """O Tautulli e o servidor de média não são o que está a ser testado."""
        from app.blueprints.api import users as users_module

        class Vazio:
            def invalidate_recommendations_cache(self):
                pass

            def get_user_watch_details(self, **kwargs):
                return {"success": True, "details": {}}

            def get_user_libraries(self, user_id):
                return {"success": True, "libraries": []}

            def get_user_devices(self, user_id):
                return {"success": True, "devices": []}

            def get_watch_history(self, user_id, page=1, length=15, search=""):
                return {"success": True, "history": [],
                        "pagination": {"current_page": 1, "total_pages": 1, "total_records": 0}}

        monkeypatch.setattr(users_module.extensions, "stats_manager", Vazio(), raising=False)
        monkeypatch.setattr(users_module.extensions, "media_server", Vazio(), raising=False)

    def test_os_detalhes_da_conta_respondem_sem_perfil(self, client, configurada, db_session):
        _autenticar(client, media_user_id=1, role="admin")

        resposta = client.get("/api/users/account/details")

        assert resposta.status_code == 200
        assert resposta.get_json()["success"] is True

    def test_sem_perfil_o_limite_de_telas_e_ilimitado(self, client, configurada, db_session):
        _autenticar(client, media_user_id=1, role="admin")

        corpo = client.get("/api/users/account/details").get_json()

        assert corpo["expiration_info"]["date"] is None
        assert corpo["is_on_trial"] is False
        assert corpo["profile_details"]["name"] is None

    def test_gravar_o_perfil_cria_um_em_vez_de_rebentar(self, client, configurada, db_session):
        _autenticar(client, media_user_id=1, role="admin")

        resposta = client.post("/api/users/account/profile", json={"name": "Dono"})

        assert resposta.status_code == 200
        from app.extensions import db
        from app.models import UserProfile
        assert db.session.get(UserProfile, "1").name == "Dono"

    def test_a_privacidade_tambem_se_guarda_sem_perfil(self, client, configurada, db_session):
        _autenticar(client, media_user_id=1, role="admin")

        resposta = client.post("/api/users/account/privacy", json={"hide": True})

        assert resposta.status_code == 200
        from app.extensions import db
        from app.models import UserProfile
        assert db.session.get(UserProfile, "1").hide_from_leaderboard is True

    @pytest.mark.parametrize("rota", [
        "/api/users/account/details",
        "/api/payments/options",
        "/api/users/account/devices",
        "/api/users/payments/1",
        "/api/users/referral/me",
        "/api/statistics/user/history",
    ])
    def test_nenhum_pedido_da_pagina_rebenta(self, client, configurada, db_session, rota):
        """
        🐛 REGRESSÃO REPORTADA, segunda volta: corrigir só os `/account/*`
        não chegou. A página faz vários pedidos em paralelo e o `fetchAPI`
        levanta em qualquer resposta que não seja 2xx — um `Promise.all` com um
        deles a falhar derruba o carregamento INTEIRO. Por isso o que se testa é
        a página toda, e não uma rota de cada vez.
        """
        _autenticar(client, media_user_id=1, role="admin")

        resposta = client.get(rota)

        assert resposta.status_code == 200, f"{rota} devolveu {resposta.status_code}"

    def test_o_administrador_nao_tem_planos_para_renovar(self, client, configurada, db_session):
        # Sem assinatura não há nada a comprar — e isso não é um erro do pedido.
        _autenticar(client, media_user_id=1, role="admin")

        corpo = client.get("/api/payments/options").get_json()

        assert corpo["success"] is True
        assert corpo["prices"] == {}

    def test_um_token_de_pagamento_invalido_continua_a_ser_um_erro(self, client, configurada, db_session):
        # A correção não pode transformar um link de pagamento adulterado em
        # "sem planos": isso esconderia o problema de quem o recebeu.
        resposta = client.get("/api/payments/options?token=nao-existe")

        assert resposta.status_code == 400

    def test_quem_tem_perfil_continua_a_usa_lo(self, client, configurada, db_session):
        # A correção não pode passar a ignorar o perfil de quem o tem.
        perfil = _criar_perfil(111)
        perfil.name = "Ana Silva"
        from app.extensions import db
        db.session.commit()
        _autenticar(client, media_user_id=111, role="user")

        corpo = client.get("/api/users/account/details").get_json()

        assert corpo["profile_details"]["name"] == "Ana Silva"


class TestAvatarDaSessao:
    """
    🐛 REGRESSÃO REPORTADA: `GET /Users/<id>/Images/Primary 404` no painel, e um
    "?" no lugar do avatar do administrador.

    O avatar é uma CÓPIA guardada no cookie da sessão, tirada no momento do
    login. Daí saem dois problemas diferentes:

    1. quem já estava autenticado quando o formato mudou continuou a carregar o
       caminho cru do servidor — e o browser pede-o ao PAINEL, que dá 404;
    2. quem coloca a imagem de perfil DEPOIS de entrar nunca a vê, porque a
       sessão não se reescreve sozinha. Era o "?" do administrador.
    """

    class FachadaComAvatar:
        """Um servidor onde a pessoa tem (ou não) uma imagem de perfil."""

        def __init__(self, thumb=None):
            self.thumb = thumb

        def get_user_by_id(self, user_id):
            return {"id": str(user_id), "username": "dono", "thumb": self.thumb}

        def thumb_para_interface(self, thumb):
            # O que já é do proxy volta intacto; o caminho cru é convertido.
            if not thumb:
                return None
            return thumb if '/image/' in thumb else f"/image/?source=convertido"

        def get_user_libraries(self, user_id):
            return {"success": True, "libraries": []}

        def get_user_devices(self, user_id):
            return {"success": True, "devices": []}

    @pytest.fixture()
    def servidor(self, monkeypatch):
        from app import extensions
        from app.blueprints.api import users as users_module

        class TautulliVazio:
            def get_user_watch_details(self, **kwargs):
                return {"success": True, "details": {}}

        monkeypatch.setattr(users_module.extensions, "stats_manager", TautulliVazio(), raising=False)

        def instalar(thumb=None):
            fachada = self.FachadaComAvatar(thumb)
            monkeypatch.setattr(extensions, "media_server", fachada)
            monkeypatch.setattr(users_module.extensions, "media_server", fachada, raising=False)
            return fachada

        return instalar

    def _autenticar_com_thumb(self, client, thumb):
        with client.session_transaction() as sessao:
            sessao["user_details"] = {
                "id": "1", "username": "dono", "email": "d@e.test",
                "role": "admin", "thumb": thumb,
            }
            sessao["_user_id"] = "1"
            sessao["_fresh"] = True

    def test_uma_sessao_antiga_deixa_de_pedir_o_caminho_cru(self, client, configurada, db_session, servidor):
        # O sintoma exato reportado: o browser a pedir /Users/... ao painel.
        servidor()
        self._autenticar_com_thumb(client, "/Users/44874bdd/Images/Primary?tag=a2f1")

        pagina = client.get("/account").get_data(as_text=True)

        assert "/Users/44874bdd/Images/Primary" not in pagina

    def test_a_imagem_posta_depois_do_login_passa_a_aparecer(self, client, configurada, db_session, servidor):
        # O "?" do administrador: entrou sem imagem, pôs uma a seguir.
        servidor(thumb="/image/?source=nova")
        self._autenticar_com_thumb(client, None)

        corpo = client.get("/api/users/account/details").get_json()

        assert corpo["thumb"] == "/image/?source=nova"

    def test_a_imagem_nova_fica_na_sessao_para_o_cabecalho(self, client, configurada, db_session, servidor):
        # Sem isto, a "Minha Conta" mostrava a imagem nova e o resto do painel
        # continuava com a antiga.
        servidor(thumb="/image/?source=nova")
        self._autenticar_com_thumb(client, None)

        client.get("/api/users/account/details")

        with client.session_transaction() as sessao:
            assert sessao["user_details"]["thumb"] == "/image/?source=nova"

    def test_um_servidor_que_nao_responde_mantem_o_avatar_que_havia(self, client, configurada, db_session, servidor):
        # Melhor um avatar antigo do que nenhum.
        fachada = servidor()
        def rebenta(user_id):
            raise RuntimeError("servidor em baixo")
        fachada.get_user_by_id = rebenta
        self._autenticar_com_thumb(client, "/image/?source=antiga")

        corpo = client.get("/api/users/account/details").get_json()

        assert corpo["thumb"] == "/image/?source=antiga"

    def test_quem_nao_tem_avatar_em_lado_nenhum_continua_sem(self, client, configurada, db_session, servidor):
        servidor(thumb=None)
        self._autenticar_com_thumb(client, None)

        assert client.get("/api/users/account/details").get_json()["thumb"] is None


class TestCopiarLinkDePagamento:
    def test_renova_expirado_e_reutiliza_valido(self, client, configurada, db_session):
        from datetime import datetime
        from app.extensions import db, data_manager

        perfil = _criar_perfil(222)
        perfil.status = "inactive"
        perfil.payment_token = "antigo"
        perfil.payment_token_expires_at = datetime(2000, 1, 1)
        db.session.commit()
        _autenticar(client, media_user_id=1, role="admin")
        resposta = client.post("/api/users/payment-link/222")
        assert resposta.status_code == 200
        assert resposta.headers["Cache-Control"] == "no-store"
        token = resposta.get_json()["token"]
        assert token and token != "antigo"
        assert data_manager.perfil_por_payment_token(token).username == "utilizador-222"
        assert client.post("/api/users/payment-link/222").get_json()["token"] == token
        assert client.post("/api/users/payment-link/999").status_code == 404

    def test_somente_administrador_pode_emitir_link(self, client, configurada, db_session):
        _criar_perfil(111)
        _criar_perfil(222)
        _autenticar(client, media_user_id=111, role="user")
        resposta = client.post("/api/users/payment-link/222")
        assert resposta.status_code == 403
        assert "token" not in resposta.get_json()
