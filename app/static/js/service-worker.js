// app/static/js/service-worker.js
//
// O service worker do painel. Faz duas coisas, e a segunda é a razão de ele
// existir: serve os ficheiros estáticos com cache, e RECEBE AS NOTIFICAÇÕES
// PUSH — que chegam com o painel fechado, e por isso não podem ser tratadas por
// nenhum script da página.
//
// ⚠️ **Ele é servido da RAIZ ('/service-worker.js'), não de '/static/js/'.** O
// alcance de um service worker é a pasta de onde ele vem: em '/static/js/' ele
// não controlava a 'start_url' do manifesto ('/'), o que fazia o Android não
// oferecer instalar o painel e impedia uma notificação clicada de encontrar a
// aba já aberta. A rota `serve_sw` existe precisamente para isto.

const CACHE_NAME = 'painel-estaticos-v4';

// ⚠️ **Só se trata do que está em '/static/'.** Quando o alcance passou a ser
// a raiz, a estratégia antiga — procurar TUDO no cache primeiro — passaria a
// servir páginas e respostas da API guardadas: o painel mostraria a lista de
// usuários de ontem, e um pagamento confirmado nunca apareceria. Tudo o que não
// for estático segue para a rede sem este ficheiro se meter.
function ehEstatico(url) {
    return url.origin === self.location.origin && url.pathname.startsWith('/static/');
}

self.addEventListener('install', (event) => {
    // Não há pré-carregamento: os nomes dos ficheiros mudam com o build e uma
    // lista escrita à mão fica desatualizada sem ninguém dar por isso (a antiga
    // pedia '/static/js/index.js', que não existe). O cache enche-se sozinho.
    event.waitUntil(self.skipWaiting());
});

self.addEventListener('activate', (event) => {
    event.waitUntil((async () => {
        const nomes = await caches.keys();
        await Promise.all(nomes.filter((n) => n.startsWith('painel-estaticos-') && n !== CACHE_NAME).map((n) => caches.delete(n)));
        // Assume o controlo das abas já abertas, para o push funcionar sem
        // obrigar a pessoa a recarregar a página.
        await self.clients.claim();
    })());
});

self.addEventListener('fetch', (event) => {
    if (event.request.method !== 'GET') return;

    let url;
    try {
        url = new URL(event.request.url);
    } catch (e) {
        return;
    }
    if (!ehEstatico(url)) return;

    // Devolve já o que está no cache e vai buscar a versão nova em silêncio:
    // o painel abre depressa e a próxima visita já tem o ficheiro atualizado.
    event.respondWith((async () => {
        const cache = await caches.open(CACHE_NAME);
        const guardado = await cache.match(event.request);
        const daRede = fetch(event.request).then((resposta) => {
            // Uma resposta de erro nunca entra no cache: guardá-la fixava um
            // 404 até alguém limpar os dados do navegador.
            if (resposta.ok && resposta.status === 200 && !resposta.redirected &&
                !/text\/html/i.test(resposta.headers.get('Content-Type')) &&
                !/no-store/i.test(resposta.headers.get('Cache-Control'))) {
                cache.put(event.request, resposta.clone()).catch(() => {});
            }
            return resposta;
        }).catch(() => guardado);
        return guardado || daRede;
    })());
});

// --- Notificações push -----------------------------------------------------

self.addEventListener('push', (event) => {
    let dados = {};
    try {
        dados = event.data ? event.data.json() : {};
    } catch (e) {
        // Uma notificação sem corpo JSON não é motivo para não mostrar nada: o
        // navegador exige que TODA a mensagem recebida seja mostrada, e não
        // mostrar nenhuma faz o Chrome cortar as notificações deste site.
        dados = { body: event.data ? event.data.text() : '' };
    }

    if (!dados || typeof dados !== 'object') dados = { body: String(dados ?? '') };
    const titulo = dados.title || 'Painel';
    const opcoes = {
        body: dados.body || '',
        icon: '/static/icons/icon-192x192.png',
        badge: '/static/icons/icon-192x192.png',
        data: { url: dados.url || '/', seerrOrigin: dados.seerr_origin },
    };
    if (dados.tag) {
        // Mesma etiqueta = substitui a anterior em vez de empilhar. O
        // `renotify` faz o aparelho avisar mesmo assim (som/vibração); sem ele,
        // a substituição era silenciosa e passava despercebida.
        opcoes.tag = dados.tag;
        opcoes.renotify = true;
    }

    event.waitUntil((async () => {
        try {
            await self.registration.showNotification(titulo, opcoes);
        } catch (error) {
            // Algumas implementações rejeitam as opções avançadas.
            if (error.name !== 'TypeError' && error.name !== 'NotSupportedError') throw error;
            await self.registration.showNotification(titulo, { body: opcoes.body, data: opcoes.data });
        }
    })());
});

self.addEventListener('notificationclick', (event) => {
    event.notification.close();
    const destino = (event.notification.data && event.notification.data.url) || '/';

    event.waitUntil((async () => {
        let alvo;
        try {
            alvo = new URL(destino, self.location.origin);
            const seerr = event.notification.data?.seerrOrigin;
            const permitido = alvo.origin === self.location.origin || (seerr && alvo.origin === new URL(seerr).origin);
            if (!permitido || !/^https?:$/.test(alvo.protocol) || alvo.username || alvo.password) {
                alvo = new URL('/', self.location.origin);
            }
        } catch (e) {
            alvo = new URL('/', self.location.origin);
        }

        // Priorize a aba do destino. Não substitua um formulário aberto em outra aba.
        const janelas = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
        const aberta = janelas.find(janela => janela.url === alvo.href);
        if (aberta) {
            try { return await aberta.focus(); } catch { /* A aba já fechou. */ }
        }
        const inicio = janelas.find(janela => janela.url === self.location.origin + '/');
        if (inicio?.navigate && alvo.origin === self.location.origin) {
            try {
                const destinoAberto = await inicio.navigate(alvo.href);
                if (destinoAberto) return await destinoAberto.focus();
            } catch { /* Abre uma nova janela se o navegador não permite navegar. */ }
        }
        if (self.clients.openWindow) return self.clients.openWindow(alvo.href);
    })());
});

// Se a sessão expirou ou o aparelho está offline, a próxima visita autenticada
// sincroniza a inscrição atual. Nunca solicitar permissão em segundo plano.
self.addEventListener('pushsubscriptionchange', (event) => {
    event.waitUntil((async () => {
        const anterior = event.oldSubscription;
        const chave = anterior?.options?.applicationServerKey;
        try {
            let nova = event.newSubscription || await self.registration.pushManager.getSubscription();
            if (!nova && chave && self.Notification?.permission === 'granted') {
                nova = await self.registration.pushManager.subscribe({
                    userVisibleOnly: true, applicationServerKey: chave,
                });
            }
            if (!nova || !anterior?.endpoint) return;
            const dados = nova.toJSON?.();
            if (!dados?.keys?.auth || !dados.keys.p256dh) return;
            const resposta = await fetch('/api/notifications/push/subscribe', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'same-origin',
                redirect: 'error',
                body: JSON.stringify({
                    endpoint: nova.endpoint,
                    keys: dados.keys,
                    previous_endpoint: anterior.endpoint,
                    sync: true,
                }),
            });
            if (resposta.status === 409 && (await resposta.json()).code === 'account_changed') {
                await nova.unsubscribe();
            }
        } catch {
            // A inscrição permanece no navegador para a próxima sincronização.
        } finally {
            const abas = await self.clients.matchAll({ type: 'window' });
            for (const aba of abas) aba.postMessage({ type: 'push-subscription-changed' });
        }
    })());
});
