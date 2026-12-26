"""Regressões da segunda rodada, com perfis persistidos e rede simulada."""
from xml.etree import ElementTree
from html import escape
from unittest.mock import Mock

import pytest
import requests

from app.models import UserProfile
from app.services.campanhas.telegram import fragmentos, contato
from tests.test_campanhas import API, DADOS, GUID, lote, enviar, confirmar  # noqa: F401

pytestmark = pytest.mark.integration


def test_telegram_vinculo_real(lote):
    UserProfile.query.update(dict(telegram_user=' 98765 '))
    lote.db.commit()
    assert enviar(lote, dict(DADOS, message='{telegram_id} / {telegram_user}'))['status'] == 'completed'
    chamada = lote.bot.send_message.call_args.kwargs
    assert chamada['chat_id'] == '98765' and '98765 / 98765' in chamada['text']
    assert contato(dict(telegram_id='123', telegram_user='@perfil')) == ('123', '@perfil')


@pytest.mark.parametrize('chat', ['@perfil', '-100123456789', '0', '', '123.45', '1'*20])
def test_sem_conversa_privada(lote, chat):
    UserProfile.query.update(dict(telegram_user=chat))
    lote.db.commit()
    assert lote.client.get(API+'/contacts').json['users'] == []
    lote.bot.send_message.assert_not_called()


@pytest.mark.parametrize('tag', ['b', 'i', 'code', 'a href="https://example.org"'])
def test_fragmentos_telegram(tag):
    original = 'a'*4094 + '<&💡>' + ' ação ☀️ 👩‍💻\n\n' * 900
    partes = fragmentos('<' + tag + '>' + escape(original) + '</' + tag.split()[0] + '>')
    textos = []
    for parte in partes:
        raiz = ElementTree.fromstring('<r>' + parte + '</r>')
        assert raiz[0].tag == tag.split()[0]
        textos.append(''.join(raiz.itertext()))
        assert len(textos[-1].encode('utf-16-le')) <= 8192
    assert ''.join(textos) == original
