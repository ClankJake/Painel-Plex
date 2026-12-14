import { channelChanged } from './changes.js';
import { fetchAPI, showToast, setButtonLoading, restoreButton } from '../utils.js';

async function carregarBibliotecas() {
    const campo = document.getElementById('WEEKLY_LIBRARIES');
    const lista = document.getElementById('boletim-bibliotecas');
    const estado = document.getElementById('boletim-bibliotecas-estado');
    const repetir = document.getElementById('boletim-recarregar');
    repetir.hidden = true;
    estado.textContent = 'Carregando bibliotecas…';
    try {
        const { bibliotecas } = await fetchAPI(lista.dataset.url);
        const salvas = new Set(campo.value.split(/\s+/).filter(Boolean));
        lista.replaceChildren();
        for (const { id, nome } of bibliotecas) {
            const label = document.createElement('label');
            label.className = 'flex gap-2 items-center p-2 rounded-lg text-sm bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 cursor-pointer break-all';
            const check = document.createElement('input');
            check.type = 'checkbox';
            check.className = 'w-4 h-4 shrink-0 rounded';
            check.checked = salvas.delete(id);
            check.value = id;
            label.append(check, nome);
            lista.append(label);
        }
        lista.onchange = () => {
            campo.value = Array.from(lista.querySelectorAll('input:checked'), el => el.value).join('\n');
            campo.dispatchEvent(new Event('input', { bubbles: true }));
            estado.textContent = '';
        };
        estado.textContent = salvas.size ? 'Há bibliotecas removidas ou alteradas. Confira a seleção.' : '';
    } catch {
        estado.textContent = 'Não foi possível consultar as bibliotecas. A seleção salva foi preservada.';
        repetir.hidden = false;
        repetir.onclick = carregarBibliotecas;
    }
}

export function iniciarBoletim() {
    const campo = document.getElementById('WEEKLY_WHATSAPP_GROUPS');
    if (!campo) return;
    const atualizar = document.getElementById('boletim-atualizar');
    const lista = document.getElementById('boletim-grupos');
    const estado = document.getElementById('boletim-estado');
    const resumo = document.getElementById('boletim-selecao');
    const teste = document.getElementById('boletim-teste');
    const telefone = document.getElementById('boletim-telefone');
    const grupos = new Map();

    // Os IDs salvos ou digitados continuam selecionados se a API estiver fora do ar.
    const selecionados = () => new Set(campo.value.split(/[,;\s]+/).filter(Boolean));
    function renderizar() {
        const ids = selecionados();
        const opcoes = new Map(grupos);
        for (const id of ids) {
            if (!opcoes.has(id)) opcoes.set(id, id);
        }
        resumo.textContent = ids.size === 1 ? '1 destino selecionado' : `${ids.size} destinos selecionados`;
        const itens = document.createDocumentFragment();
        for (const [id, nome] of opcoes) {
            const label = document.createElement('label');
            label.className = 'flex gap-2 items-center p-2 rounded-lg text-sm bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 cursor-pointer';
            const check = document.createElement('input');
            check.type = 'checkbox';
            check.className = 'w-4 h-4 shrink-0 rounded';
            check.value = id;
            check.checked = ids.has(id);
            const texto = document.createElement('span');
            texto.className = 'min-w-0 break-all text-gray-800 dark:text-gray-200';
            texto.textContent = nome;
            if (id !== nome) {
                const detalhe = document.createElement('small');
                detalhe.className = 'block text-gray-500 dark:text-gray-400';
                detalhe.textContent = id;
                texto.append(detalhe);
            }
            label.append(check, texto);
            itens.append(label);
        }
        lista.replaceChildren(itens);
    }

    lista.addEventListener('change', ({ target }) => {
        const ids = selecionados();
        if (target.checked) ids.add(target.value);
        else ids.delete(target.value);
        campo.value = [...ids].join(', ');
        campo.dispatchEvent(new Event('input', { bubbles: true }));
        [...lista.querySelectorAll('input')].find(el => el.value === target.value)?.focus({ preventScroll: true });
    });
    campo.addEventListener('input', renderizar);

    async function carregar() {
        if (atualizar.disabled) return;
        renderizar();
        if (channelChanged('WHATSAPP_')) {
            estado.textContent = 'Salve as configurações do WhatsApp antes de atualizar os grupos.';
            return;
        }
        if (!document.getElementById('WHATSAPP_ENABLED')?.checked) {
            estado.textContent = 'Ative o WhatsApp em Notificações para listar os grupos.';
            return;
        }
        atualizar.disabled = true;
        estado.textContent = 'Buscando grupos do WhatsApp…';
        try {
            const resposta = await fetchAPI(atualizar.dataset.url);
            grupos.clear();
            for (const grupo of resposta.grupos) grupos.set(grupo.id, grupo.nome);
            estado.textContent = grupos.size ? 'Marque os grupos que devem receber o boletim.' : 'Nenhum grupo encontrado.';
        } catch (erro) {
            grupos.clear();
            estado.textContent = erro.message;
        } finally {
            atualizar.disabled = false;
            renderizar();
        }
    }

    atualizar.addEventListener('click', carregar);
    const observador = new IntersectionObserver(([item]) => {
        if (!item.isIntersecting) return;
        observador.disconnect();
        carregarBibliotecas();
        carregar();
    });
    observador.observe(document.getElementById('tab-tarefas'));

    teste.addEventListener('click', async () => {
        if (channelChanged('WHATSAPP_')) return showToast('Salve as configurações do WhatsApp antes de testar.', 'info');
        if (channelChanged('WEEKLY_LIBRARIES') || channelChanged('WEEKLY_MIN_VIEWERS')) {
            return showToast('Salve a seleção de conteúdo antes de testar.', 'info');
        }
        const numero = telefone.value.trim();
        if (!numero) {
            telefone.focus();
            return showToast('Informe seu número de WhatsApp com DDD.', 'info');
        }
        setButtonLoading(teste, 'Enviando…');
        try {
            const resultado = await fetchAPI(teste.dataset.url, 'POST', { telefone: numero });
            showToast(resultado.message, resultado.success ? 'success' : 'error');
        } catch (erro) {
            showToast(erro.message, 'error');
        } finally {
            restoreButton(teste);
        }
    });
}
