"""Seleção semanal do catálogo e das reproduções públicas dos assinantes."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta, timezone
from hashlib import sha256
from io import BytesIO
from itertools import chain

import requests
from PIL import Image, ImageOps

from .boletim_card import TAMANHO_POSTER, renderizar
from .boletim_log import LogBoletim, motivo
from .media_server.jellyfin.identity import chave_de
from ..utils.identity import normalize_user_id

TITULOS_POR_SECAO = 10
POSTERES_POR_SECAO = 3
TAMANHO_PAGINA = 250
MAX_PAGINAS = 8


def bibliotecas_disponiveis(config):
    """A autorização é específica do servidor, da seção e do nome exibido ao administrador."""
    from .. import extensions

    servidor = config.get('MEDIA_SERVER_TYPE', 'plex')
    origem = config.get('JELLYFIN_URL' if servidor == 'jellyfin' else 'PLEX_URL', '')
    fonte = config.get('TAUTULLI_URL', '') if servidor == 'plex' else ''
    identificador = extensions.media_server.get_server_identifier() or ''
    resultado = {}
    for pasta in extensions.media_server.get_libraries() or []:
        nome = pasta.get('title')
        chave = str(pasta.get('key') or '').strip()
        if not nome or not chave:
            continue
        identidade = '\0'.join((servidor, identificador, origem or '', fonte or '', chave, nome))
        token = sha256(identidade.encode()).hexdigest()
        resultado[token] = (chave, nome)
    return resultado


def _biblioteca(item):
    return str(item.get('section_id') or item.get('library_section_id') or '').strip()


def _novidades(api, servidor, permitidas, janela):
    # No Jellyfin o ParentId delimita a consulta. Plex e Tautulli identificam a seção na linha.
    linhas = []
    for pasta in sorted(permitidas) if servidor == 'jellyfin' else [None]:
        inicio_pasta = len(linhas)
        for pagina in range(MAX_PAGINAS):
            params = dict(count=TAMANHO_PAGINA, start=pagina * TAMANHO_PAGINA)
            if pasta:
                params['parent_id'] = pasta
            resposta = api.get_recently_added(**params)
            lote = resposta['recently_added']
            linhas.extend(item for item in lote if _biblioteca(item) in permitidas)
            if resposta.get('page_size', len(lote)) < TAMANHO_PAGINA:
                break
            if len(_selecionar(linhas[inicio_pasta:], *janela)) >= TITULOS_POR_SECAO:
                break
    return _selecionar(linhas, *janela)


@dataclass
class Obra:
    titulo: str
    tipo: str
    chave: str
    capa: str
    sinopse: str
    reproducoes: int = 0
    poster: Image.Image | None = None


def _obra(item):
    tipo = item.get('media_type')
    if tipo not in ('movie', 'episode', 'season', 'show', 'series'):
        return None
    prefixo = {'episode': 'grandparent_', 'season': 'parent_'}.get(tipo, '')
    titulo = ' '.join((item.get(prefixo + 'title') or '').split())
    if not titulo:
        return None
    return Obra(
        titulo, 'Filme' if tipo == 'movie' else 'Série',
        str(item.get(prefixo + 'rating_key') or ''),
        item.get(prefixo + 'thumb') or item.get('thumb') or '',
        item.get(prefixo + 'summary') or '',
    )


def _selecionar(linhas, inicio, fim, assinantes=None, normalizar=normalize_user_id, *,
                minimo=3, autorizada=None):
    ranking = assinantes is not None
    obras, datas, contagem = {}, {}, Counter()
    espectadores = defaultdict(set)
    for item in linhas:
        try:
            data = int(item.get('date' if ranking else 'added_at') or 0)
        except (ValueError, TypeError, OverflowError):
            continue
        if not inicio <= data < fim:
            continue
        uid = normalizar(item.get('user_id')) if ranking else None
        if ranking and (not uid or uid not in assinantes):
            continue
        obra = _obra(item)
        if obra is None or (autorizada is not None and autorizada(item) is not True):
            continue
        # Edições duplicadas do mesmo título ocupam uma vaga nas novidades.
        # No ranking, manter obras homônimas separadas para não somar espectadores.
        if ranking:
            chave = (obra.tipo, obra.chave or (_biblioteca(item), obra.titulo.casefold()))
        else:
            chave = (obra.tipo, obra.titulo.casefold())
        if data > datas.get(chave, 0):
            obras[chave], datas[chave] = obra, data
        if ranking:
            contagem[chave] += 1
            espectadores[chave].add(uid)

    elegiveis = (k for k in obras if not ranking or len(espectadores[k]) >= minimo)
    ordem = sorted(elegiveis, key=lambda k: (len(espectadores[k]), datas[k]), reverse=True)
    resultado = []
    for chave in ordem[:TITULOS_POR_SECAO]:
        obras[chave].reproducoes = contagem[chave]
        resultado.append(obras[chave])
    return resultado


def _poster(api, caminho):
    """Somente caminhos de capas do servidor configurado, inclusive na rede local."""
    from ..blueprints.image import build_final_url

    if not caminho.startswith(('/library/metadata/', '/Items/')) or '..' in caminho:
        return None
    origem, caminho = api.image_payload(caminho, *TAMANHO_POSTER).split(':', 1)
    if origem not in ('plex', 'jellyfin', 'tautulli'):
        return None
    url, params = build_final_url(origem, caminho)
    if not url:
        return None
    with requests.get(url, params=params, stream=True, timeout=(3, 8), allow_redirects=False) as resposta:
        if resposta.status_code != 200:
            raise requests.HTTPError('Pôster indisponível', response=resposta)
        dados = BytesIO()
        for bloco in resposta.iter_content(65536):
            if dados.tell() + len(bloco) > 8 * 1024 * 1024:
                return None
            dados.write(bloco)
    with Image.open(dados) as imagem:
        if imagem.width * imagem.height > 16_000_000:
            return None
        return ImageOps.fit(imagem.convert('RGB'), TAMANHO_POSTER, Image.Resampling.LANCZOS)


def gerar_boletim(stats, config, agora, *, log=None):
    """Devolve o JPEG e a legenda. Uma seção indisponível não impede a outra."""
    log = log or LogBoletim('geração')
    api = stats.api_client
    if not api.is_configured:
        log.error("Geração cancelada. Confira a configuração da fonte de estatísticas.")
        return None
    minimo = config.get('WEEKLY_MIN_VIEWERS', 3)
    if type(minimo) is not int or minimo < 2:
        log.error("Mínimo de espectadores inválido. Confira as configurações do boletim.")
        return None
    selecao = set(config.get('WEEKLY_LIBRARIES', '').split())
    if not selecao:
        log.warning("Nenhuma biblioteca autorizada. Selecione as bibliotecas do boletim.")
        return None
    disponiveis = bibliotecas_disponiveis(config)
    permitidas = {disponiveis[token][0] for token in selecao if token in disponiveis}
    if len(permitidas) != len(selecao):
        log.warning("Biblioteca indisponível ou alterada. Confira a seleção do boletim.")
    if not permitidas:
        return None
    fim = agora.astimezone(timezone.utc)
    inicio = fim - timedelta(days=7)
    janela = int(inicio.timestamp()), int(fim.timestamp())
    servidor = config.get('MEDIA_SERVER_TYPE', 'plex')
    log.info("Consultando %s de %s a %s (UTC).", "Jellyfin" if servidor == "jellyfin" else "Plex",
             inicio.strftime("%d/%m/%Y %H:%M"), fim.strftime("%d/%m/%Y %H:%M"))
    novidades, populares = [], []
    falha = False
    try:
        novidades = _novidades(api, servidor, permitidas, janela)
    except Exception as erro:
        falha = True
        log.warning("Falha ao consultar o catálogo (%s).", motivo(erro))
    etapa = "assinantes"
    try:
        normalizar = chave_de if servidor == 'jellyfin' else normalize_user_id
        perfis = stats.data_manager.assinantes_do_boletim(servidor, config=config, agora=agora)
        assinantes = {normalizar(uid) for uid in perfis if uid}
        assinantes.discard(normalizar(config.get('ADMIN_USER_ID')))
        if not assinantes:
            log.info("Ranking sem assinantes elegíveis.")
        else:
            etapa = "histórico de reproduções"
            # O Tautulli filtra por dia local. Incluímos uma margem e cortamos por segundo.
            historico = api.get_history(after=(inicio - timedelta(days=1)).date().isoformat())['data']
            if servidor == 'jellyfin':
                ids = {item.get('rating_key') for item in historico if normalizar(item.get('user_id')) in assinantes}
                autorizada = api.filtro_bibliotecas_boletim(permitidas, ids)
            else:
                def autorizada(item):
                    return _biblioteca(item) in permitidas
            populares = _selecionar(historico, *janela, assinantes, normalizar,
                                    minimo=minimo, autorizada=autorizada)
    except Exception as erro:
        falha = True
        log.warning("Falha na consulta de %s (%s).", etapa, motivo(erro))
    if not novidades and not populares:
        if falha:
            log.error("Sem títulos após falha de consulta. Nenhum boletim gerado.")
        else:
            log.info("Nenhum título elegível nos últimos sete dias. Nenhum boletim gerado.")
        return None

    secoes = [('Novidades da Semana', novidades), ('Os mais assistidos pelos assinantes', populares)]
    secoes = [(titulo, obras) for titulo, obras in secoes if obras]
    mosaico = [(titulo, obras[:POSTERES_POR_SECAO]) for titulo, obras in secoes]

    # Só os destaques visuais precisam de pôster e sinopse.
    carregadas = {}
    for obra in chain.from_iterable(obras for _, obras in mosaico):
        chave = (obra.tipo, obra.chave or obra.titulo.casefold())
        if chave in carregadas:
            obra.sinopse, obra.poster = carregadas[chave]
            continue
        if obra.chave and (not obra.sinopse or not obra.capa):
            try:
                detalhes = api.get_metadata(obra.chave) or {}
                obra.sinopse = detalhes.get('summary') or obra.sinopse
                obra.capa = detalhes.get('thumb') or obra.capa
            except Exception as erro:
                log.warning("Falha ao consultar os detalhes de um destaque (%s).", motivo(erro))
        if obra.capa:
            try:
                obra.poster = _poster(api, obra.capa)
            except Exception as erro:
                log.warning("Falha ao carregar um pôster (%s).", motivo(erro))
        carregadas[chave] = obra.sinopse, obra.poster

    marca = ' '.join((config.get('APP_TITLE') or 'Painel Plex').split())
    legenda = [f'{marca[:80]} • {agora:%d/%m/%Y}']
    for titulo, obras in secoes:
        legenda.append(titulo + '\n' + '\n'.join(f'• {o.titulo}' for o in obras))
    imagem = renderizar(marca, agora, mosaico)
    sem_capa = sum(poster is None for _, poster in carregadas.values())
    sem_sinopse = sum(not sinopse for sinopse, _ in carregadas.values())
    log.info("Mosaico gerado. Novidades na legenda (%d) · Mais assistidos na legenda (%d) · "
             "Destaques sem pôster (%d) · Sem sinopse (%d).", len(novidades), len(populares), sem_capa, sem_sinopse)
    return imagem, '\n\n'.join(legenda)
