"""Contato histórico dos convites e fragmentação do HTML aceito pelo Telegram."""
from html import escape
from html.parser import HTMLParser
import re
import unicodedata


def chat_privado(valor):
    """O vínculo grava o chat numérico em telegram_user ao consumir telegram_id."""
    texto = str(valor or '').strip()
    if re.fullmatch(r'[1-9][0-9]{0,15}', texto) and int(texto) < 2**52:
        return texto


def contato(perfil):
    valor = str(perfil.get('telegram_user') or '').strip()
    chat = chat_privado(perfil.get('telegram_id')) or chat_privado(valor)
    nome = valor if re.fullmatch(r'@?[a-zA-Z][a-zA-Z0-9_]{3,31}', valor) else None
    return chat, nome or chat


class _Texto(HTMLParser):
    """Decodifica entidades antes de contar e mantém o estilo de cada caractere."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.pilha = ()
        self.letras = []
        self.invalido = False

    def handle_starttag(self, tag, attrs):
        if tag == 'a' and re.fullmatch(r'https?://[^\s"<>]+', dict(attrs).get('href') or ''):
            inicio = '<a href="' + escape(dict(attrs)['href']) + '">'
        elif tag in ('b', 'strong', 'i', 'em', 'code', 'pre', 'u', 's', 'del', 'ins', 'strike'):
            inicio = '<' + tag + '>'
        else:
            self.invalido = True
            return
        if len(self.pilha) >= 12 or any(t in ('code', 'pre') or t == tag for t, _ in self.pilha):
            self.invalido = True
            return
        if self.pilha and tag in ('code', 'pre'):
            self.invalido = True
        self.pilha += ((tag, inicio),)

    def handle_endtag(self, tag):
        if self.pilha and self.pilha[-1][0] == tag:
            self.pilha = self.pilha[:-1]
        else:
            self.invalido = True

    def handle_data(self, data):
        self.letras.extend((c, self.pilha) for c in data)


def _html(letras):
    antes = ()
    saida = []
    for c, pilha in letras + [('', ())]:
        if pilha != antes:
            comum = 0
            while comum < min(len(pilha), len(antes)) and pilha[comum] == antes[comum]:
                comum += 1
            saida.extend('</' + t + '>' for t, _ in reversed(antes[comum:]))
            saida.extend(inicio for _, inicio in pilha[comum:])
            antes = pilha
        saida.append(escape(c))
    return ''.join(saida)


def fragmentos(texto, limite=4096):
    if not texto:
        return []
    parser = _Texto()
    try:
        parser.feed(texto)
        parser.close()
        letras = parser.letras
        if parser.invalido or parser.pilha:
            letras = [(c, ()) for c, _ in letras]
    except (ValueError, AssertionError):
        letras = [(c, ()) for c in texto]
    partes = []
    inicio = 0
    while inicio < len(letras):
        fim = inicio
        tamanho = linha = palavra = 0
        while fim < len(letras):
            c = letras[fim][0]
            # Margem conservadora em unidades UTF-16, sem cortar um ponto de código.
            custo = 2 if ord(c) > 65535 else 1
            if tamanho + custo > limite:
                break
            tamanho += custo
            fim += 1
            if tamanho >= limite // 2:
                if c == '\n':
                    linha = fim
                if c.isspace():
                    palavra = fim
        if fim < len(letras):
            fim = linha or palavra or fim
            while fim > inicio and (unicodedata.combining(letras[fim][0]) or
                    letras[fim][0] in ('\u200d', '\ufe0f') or letras[fim-1][0] == '\u200d'):
                fim -= 1
        fim = max(inicio + 1, fim)
        partes.append(_html(letras[inicio:fim]))
        inicio = fim
    return partes
