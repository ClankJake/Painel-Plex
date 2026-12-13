"""Seleção semanal do catálogo e das reproduções públicas dos assinantes."""
from collections import Counter
from dataclasses import dataclass
from datetime import timedelta, timezone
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


def _selecionar(linhas, inicio, fim, assinantes=None, normalizar=normalize_user_id):
    ranking = assinantes is not None
    obras, datas, contagem = {}, {}, Counter()
    for item in linhas:
        try:
            data = int(item.get('date' if ranking else 'added_at') or 0)
        except (ValueError, TypeError, OverflowError):
            continue
        if not inicio <= data < fim:
            continue
        if ranking and normalizar(item.get('user_id')) not in assinantes:
            continue
        obra = _obra(item)
        if obra is None:
            continue
        chave = (obra.tipo, obra.chave or obra.titulo.casefold())
        if data > datas.get(chave, 0):
            obras[chave], datas[chave] = obra, data
        if ranking:
            contagem[chave] += 1

    ordem = sorted(obras, key=lambda k: (contagem[k], datas[k]), reverse=True)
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
    fim = agora.astimezone(timezone.utc)
    inicio = fim - timedelta(days=7)
    janela = int(inicio.timestamp()), int(fim.timestamp())
    servidor = config.get('MEDIA_SERVER_TYPE', 'plex')
    log.info("Consultando %s de %s a %s (UTC).", "Jellyfin" if servidor == "jellyfin" else "Plex",
             inicio.strftime("%d/%m/%Y %H:%M"), fim.strftime("%d/%m/%Y %H:%M"))
    novidades, populares = [], []
    falha = False
    try:
        recentes = api.get_recently_added(count=250)['recently_added']
        novidades = _selecionar(recentes, *janela)
    except Exception as erro:
        falha = True
        log.warning("Falha ao consultar o catálogo (%s).", motivo(erro))
    etapa = "assinantes"
    try:
        normalizar = chave_de if servidor == 'jellyfin' else normalize_user_id
        assinantes = {normalizar(uid) for uid in stats.data_manager.assinantes_do_boletim(servidor)}
        assinantes.discard(normalizar(config.get('ADMIN_USER_ID')))
        if not assinantes:
            log.info("Ranking sem assinantes elegíveis.")
        else:
            etapa = "histórico de reproduções"
            # O Tautulli filtra por dia local. Incluímos uma margem e cortamos por segundo.
            historico = api.get_history(after=(inicio - timedelta(days=1)).date().isoformat())['data']
            populares = _selecionar(historico, *janela, assinantes, normalizar)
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
