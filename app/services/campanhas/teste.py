"""Destinos administrativos. Não derive nenhum contato do público da campanha."""
import base64
import hashlib
import hmac
import json
import re

from cryptography.fernet import Fernet
from flask import current_app
from flask_babel import gettext as _

from ..boletim_whatsapp import telefone
from .privacidade import Invalida
from .telegram import chat_privado


def cofre():
    # Só a tarefa pendente precisa recuperar o telefone. O encerramento
    # elimina este campo junto com os demais parâmetros temporários.
    chave = hmac.digest(current_app.secret_key.encode(), b'bulk/test/phone', hashlib.sha256)
    return Fernet(base64.urlsafe_b64encode(chave))


def mascarar(valor):
    return '••••' + valor[-min(4, len(valor)//2):] if len(valor) > 1 else '••••'


def webhook_seguro(catalogo):
    # Não há destinatário individual administrativo autorizado na configuração.
    # Restrinja o teste compartilhado a uma mensagem, sem ações ou roteamento.
    if catalogo.config.get('BULK_WEBHOOK_INDIVIDUAL'):
        return False
    try:
        modelo = json.loads(catalogo.modelos['webhook'])
    except (TypeError, ValueError):
        return False
    if not isinstance(modelo, dict) or len(modelo) != 1:
        return False
    campo, valor = next(iter(modelo.items()))
    return campo in ('text', 'message', 'content') and isinstance(valor, str) and '{message}' in valor


def catalogo_teste(catalogo):
    motivos = catalogo.motivos
    for canal in catalogo.invalidos:
        motivos[canal] = motivos[canal] or _('Confira o campo de destino individual nas configurações.')
    chat = chat_privado(catalogo.config.get('TELEGRAM_CHAT_ID'))
    if not chat:
        motivos['telegram'] = motivos['telegram'] or _('Configure uma conversa privada no Chat ID de Administração do Telegram.')
    if not motivos['webhook'] and not webhook_seguro(catalogo):
        motivos['webhook'] = _('Sem destino de teste seguro. Use um webhook compartilhado somente de texto.')
    dispositivos = [dict(id=a['id'], label=_('Dispositivo nº %(id)s', id=a['id']))
                    for a in catalogo.aparelhos.get('admin', ())]
    if not dispositivos:
        motivos['push'] = motivos['push'] or _('Nenhum dispositivo inscrito pelo administrador.')
    compartilhado = _('Destino compartilhado configurado')
    destinos = dict(telegram=mascarar(chat or ''), discord=compartilhado, webhook=compartilhado)
    return dict(channels=motivos, devices=dispositivos, destinations=destinos)


def configurar(plano, dados):
    canais = plano.dados.get('channels')
    if not canais or plano.dados['target_audience'] != 'test':
        raise Invalida(_('Selecione pelo menos um canal disponível.'))
    for canal in canais:
        if plano.motivos[canal]:
            raise Invalida(plano.motivos[canal])
    if ('phone' in dados and 'whatsapp' not in canais) or ('device_id' in dados and 'push' not in canais):
        raise Invalida(_('Destino incompatível com o canal de teste.'))
    plano.dados['test'] = True
    plano.usuarios = {'admin': dict(username='Ana')}
    plano.perfis = {'admin': dict(telegram_user=chat_privado(plano.config.get('TELEGRAM_CHAT_ID')),
                                  discord_user_id='456')}
    destinos = plano.opcoes['destinations']
    if 'whatsapp' in canais:
        bruto = dados.get('phone')
        if 'sealed_phone' in dados:
            bruto = cofre().decrypt(dados['sealed_phone']).decode()
        numero = telefone(bruto, plano.config) if isinstance(bruto, str) and len(bruto) <= 32 else None
        if not numero:
            raise Invalida(_('Informe um telefone de teste válido.'))
        plano.perfis['admin']['phone_number'] = bruto
        plano.dados['sealed_phone'] = cofre().encrypt(bruto.encode()).decode()
        destinos['whatsapp'] = mascarar(numero)
    if 'push' in canais:
        codigo = dados.get('device_id')
        aparelho = next((a for a in plano.aparelhos['admin'] if a['id'] == codigo), None)
        if type(codigo) is not int or not aparelho:
            raise Invalida(_('Selecione um dispositivo do administrador.'))
        plano.aparelhos = {'admin': [aparelho]}
        plano.dados['device_id'] = codigo
        destinos['push'] = _('Dispositivo nº %(id)s', id=codigo)
    plano.mascaras = {c: destinos[c] for c in canais}


def sem_mencoes(valor):
    if isinstance(valor, dict):
        return {k: sem_mencoes(v) for k, v in valor.items()}
    if isinstance(valor, list):
        return [sem_mencoes(v) for v in valor]
    if isinstance(valor, str):
        return re.sub(r'<@(?:!|&)?\d+>|@everyone|@here', '[…]', valor, flags=re.I)
    return valor
