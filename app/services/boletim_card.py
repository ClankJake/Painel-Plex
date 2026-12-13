"""Mosaico vertical para leitura no celular, gerado inteiramente em memória."""
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

TAMANHO_POSTER = (324, 486)


def _fonte(tamanho, negrito=False):
    try:
        return ImageFont.truetype('DejaVuSans-Bold.ttf' if negrito else 'DejaVuSans.ttf', tamanho)
    except OSError:
        return ImageFont.load_default(size=tamanho)


def _linhas(texto, fonte, largura, limite):
    texto = ' '.join(texto[:600].split())
    linhas = []
    while texto and len(linhas) < limite:
        if fonte.getlength(texto) <= largura:
            linhas.append(texto)
            break
        ultimo = len(linhas) == limite - 1
        espaco = largura - (fonte.getlength('…') if ultimo else 0)
        i = 1
        while i < len(texto) and fonte.getlength(texto[:i+1]) <= espaco:
            i += 1
        corte = texto.rfind(' ', 0, i + 1)
        if corte < 1:
            corte = i
        linhas.append(texto[:corte] + ('…' if ultimo else ''))
        texto = texto[corte:].lstrip()
    return '\n'.join(linhas)


def renderizar(marca, agora, secoes):
    largura, altura = TAMANHO_POSTER
    card = Image.new('RGB', (1080, 112 + 794 * len(secoes)), '#0c1424')
    desenho = ImageDraw.Draw(card)
    titulo, corpo = _fonte(26, True), _fonte(23)
    rotulo = _fonte(21, True)
    desenho.text((36, 34), _linhas(marca, titulo, 730, 1), '#f8fafc', font=titulo)
    desenho.text((1044, 34), agora.strftime('%d / %m / %Y'), '#b5c2d6', font=corpo, anchor='ra')
    desenho.line((36, 88, 1044, 88), '#304059', 2)
    mascara = Image.new('L', TAMANHO_POSTER)
    ImageDraw.Draw(mascara).rounded_rectangle((0, 0, largura-1, altura-1), 18, fill=255)

    for linha, (nome, obras) in enumerate(secoes):
        y = 112 + linha * 794
        ranking = bool(obras[0].reproducoes)
        cor = '#ffc467' if ranking else '#58e4c2'
        desenho.rounded_rectangle((36, y+6, 44, y+43), 4, cor)
        desenho.text((62, y), nome, '#ffffff', font=_fonte(40, True))
        y += 72
        for i, obra in enumerate(obras):
            x = (1080 - len(obras) * (largura + 18) + 18) // 2 + i * (largura + 18)
            if obra.poster:
                card.paste(obra.poster, (x, y), mascara)
            else:
                desenho.rounded_rectangle((x, y, x+largura, y+altura), 18, '#1c2d47')
                desenho.polygon([(x+134, y+203), (x+134, y+283), (x+204, y+243)], cor)
            etiqueta = obra.tipo.upper()
            if ranking:
                n = obra.reproducoes
                etiqueta += f"   /   {n} " + ('EXIBIÇÃO' if n == 1 else 'EXIBIÇÕES')
                desenho.rounded_rectangle((x+14, y+14, x+76, y+76), 12, cor)
                desenho.text((x+45, y+44), str(i+1), '#0c1424', font=_fonte(36, True), anchor='mm')
            base = y + altura + 16
            desenho.text((x, base), etiqueta, cor, font=rotulo)
            texto = _linhas(obra.titulo, titulo, largura, 2)
            desenho.multiline_text((x, base+31), texto, '#ffffff', font=titulo, spacing=5)
            sinopse = _linhas(obra.sinopse or 'Sinopse indisponível.', corpo, largura, 3)
            desenho.multiline_text((x, base+103), sinopse, '#c4cfe0', font=corpo, spacing=6)
    arquivo = BytesIO()
    card.save(arquivo, format='JPEG', quality=90, optimize=True)
    return arquivo.getvalue()
