import { renderRecommendationCard, setupRecommendations } from './recommendations.js';
import { fetchAPI, showToast, createModal, escapeHTML, lerConfiguracaoDoScript } from './utils.js';

document.addEventListener('DOMContentLoaded', () => {
    // ==========================================
    // GLOBAIS E CONFIGURAÇÃO
    // ==========================================
    // ⚠️ Esta página era a única a cortar o SUFIXO `Url` da chave: `data-stats-url`
    // dava uma chave sem ele. Com o carregador único a chave fica como o template
    // a escreve, e é por isso que os consumidores abaixo passaram a pedir
    // `statsUrl`, `userStatsUrl`, `recentlyAddedUrl` e `recommendationsUrl`.
    // Nenhum `data-*` do template mexeu.
    const { urls, i18n, dataset } = lerConfiguracaoDoScript('statistics-script');
    const currentUser = JSON.parse(dataset.currentUser);
    
    Chart.defaults.font.family = "'Inter', sans-serif";

    // ==========================================
    // ELEMENTOS DOM ESTÁTICOS
    // ==========================================
    const dom = {
        daysFilter: document.getElementById('daysFilter'),
        loadingIndicator: document.getElementById('loadingIndicator'),
        statsContainer: document.getElementById('statsContainer'),
        errorContainer: document.getElementById('errorContainer'),
        errorMessage: document.getElementById('errorMessage'),
        newlyAddedSection: document.getElementById('newly-added-section'),
        newlyAddedContainer: document.getElementById('newly-added-container'),
        scrollLeftBtn: document.getElementById('scroll-left-btn'),
        scrollRightBtn: document.getElementById('scroll-right-btn'),
        adminSummaryCards: document.getElementById('admin-summary-cards'),
        rankingMetric: document.getElementById('rankingMetric'),
        rankingCriteria: document.getElementById('rankingCriteria'),
        rankTime: document.getElementById('rankTime'),
        rankPlays: document.getElementById('rankPlays'),
        rankingSearch: document.getElementById('rankingSearch'),
        rankingCount: document.getElementById('rankingCount'),
        rankingPage: document.getElementById('rankingPage'),
        prevPage: document.getElementById('prevPage'),
        nextPage: document.getElementById('nextPage'),
        podiumContainer: document.getElementById('podiumContainer'),
        userListBody: document.getElementById('userList'),
        paginationControls: document.getElementById('paginationControls'),
        itemsPerPageSelect: document.getElementById('itemsPerPage'),
        mainBarChartCanvas: document.getElementById('mainBarChart'),
        otherUsersSection: document.getElementById('otherUsersSection'),
        personalAnalysis: document.getElementById('personal-analysis'),
        recommendationsSection: document.getElementById('recommendations-section'),
        recommendationsContainer: document.getElementById('recommendations-container'),
        leaderboardList: document.getElementById('leaderboard-list'),
        userDetailsModal: document.getElementById('userDetailsModal')
    };

    // ==========================================
    // ESTADO DA APLICAÇÃO
    // ==========================================
    /**
     * Um sítio com gráficos e carrosséis próprios.
     *
     * 🐛 **Havia UM espaço para os gráficos e UM para os observadores, e o
     * modal desenha a MESMA análise que a página.** Duas consequências, e as
     * duas eram silenciosas:
     *
     * - abrir a análise de outra pessoa destruía os gráficos da análise da
     *   página (`state.charts.activity` e `.contentType` eram os mesmos), e
     *   fechar o modal rematava: os dois canvas da página ficavam em branco
     *   até alguém mexer no filtro de dias;
     * - o `closeModal` desligava TODOS os `ResizeObserver` registados —
     *   incluindo os das "Novidades", os de cada faixa de recomendações e o da
     *   fila de itens recentes. Os botões das setas deixavam de se atualizar
     *   ao redimensionar, em carrosséis que nada tinham a ver com o modal.
     *
     * Quem abre um sítio destes é dono do que lá está, e é só isso que
     * `destruirContexto` leva.
     */
    const novoContexto = () => ({ charts: {}, observers: [] });

    const destruirContexto = (contexto) => {
        if (!contexto) return;
        Object.values(contexto.charts).forEach(chart => chart?.destroy());
        contexto.charts = {};
        contexto.observers.forEach(observer => observer.disconnect());
        contexto.observers = [];
    };

    const state = {
        allUsersData: [],
        currentPage: 1,
        metric: 'total_duration',
        ranking: [],
        statsRequest: 0,
        contextos: {
            pagina: novoContexto(),        // o gráfico de barras do administrador
            novidades: novoContexto(),
            recomendacoes: novoContexto(),
            analise: novoContexto(),       // a análise pessoal, na página
            modal: novoContexto()          // a análise de outra pessoa, no modal
        }
    };

    // ==========================================
    // FORMATADORES E HELPERS
    // ==========================================
    
    const getChartColors = () => {
        const isDark = document.documentElement.classList.contains('dark');
        return {
            textColor: isDark ? '#E5E7EB' : '#1F2937',
            gridColor: isDark ? 'rgba(255, 255, 255, 0.1)' : 'rgba(0, 0, 0, 0.1)',
            tooltipBg: isDark ? '#1F2937' : '#FFFFFF',
            doughnutColors: ['#3B82F6', '#8B5CF6'] // Azul e Roxo
        };
    };

    const formatDuration = (totalSeconds) => {
        if (totalSeconds < 60) return `${Math.round(totalSeconds)}s`;
        const hours = Math.floor(totalSeconds / 3600);
        const minutes = Math.floor((totalSeconds % 3600) / 60);
        return hours === 0 ? `${minutes}m` : `${hours}h ${minutes}m`;
    };

    const formatTimeAgo = (dateString) => {
        if (!dateString) return '';
        const timestamp = Number(dateString);
        const millis = Number.isFinite(timestamp)
            ? timestamp * (timestamp < 1e12 ? 1000 : 1)
            : Date.parse(dateString);
        if (!Number.isFinite(millis)) return '';
        const seconds = Math.floor((Date.now() - millis) / 1000);
        const intervals = [
            { label: i18n.yearsAgo, seconds: 31536000 },
            { label: i18n.monthsAgo, seconds: 2592000 },
            { label: i18n.daysAgo, seconds: 86400 },
            { label: i18n.hoursAgo, seconds: 3600 },
            { label: i18n.minutesAgo, seconds: 60 }
        ];
        for (const interval of intervals) {
            const count = Math.floor(seconds / interval.seconds);
            if (count >= 1) return interval.label.replace('{count}', count);
        }
        return i18n.justNow;
    };

    const createStatCard = (icon, label, value, colorClass) => {
        const valueClass = value.toString().length > 12 ? 'text-xl' : 'text-2xl';
        return `
            <div class="p-4 rounded-xl flex items-center gap-4 transition-all duration-300 ${colorClass}">
                <div class="p-3 bg-white/20 rounded-lg">${icon}</div>
                <div class="min-w-0 flex-1">
                    <p class="text-sm font-medium opacity-80">${escapeHTML(label)}</p>
                    <p class="${valueClass} font-bold break-words" title="${escapeHTML(value)}">${escapeHTML(value)}</p>
                </div>
            </div>
        `;
    };

    const setupHorizontalScroll = (container, leftBtn, rightBtn, contexto) => {
        if (!container || !leftBtn || !rightBtn) return;
        
        const updateScrollButtons = () => {
            leftBtn.disabled = container.scrollLeft <= 0;
            rightBtn.disabled = container.scrollLeft + container.clientWidth >= container.scrollWidth - 2;
        };

        leftBtn.onclick = () => container.scrollBy({ left: -container.clientWidth * 0.8, behavior: 'smooth' });
        rightBtn.onclick = () => container.scrollBy({ left: container.clientWidth * 0.8, behavior: 'smooth' });

        container.onscroll = updateScrollButtons;
        
        const observer = new ResizeObserver(updateScrollButtons);
        observer.observe(container);
        contexto.observers.push(observer); // Desligado com o contexto de quem o pediu
        
        updateScrollButtons();
    };

    // ==========================================
    // RENDERIZADORES DE UI (ADMIN E USER)
    // ==========================================

    document.addEventListener('error', event => {
        if (event.target.matches?.('img[data-stat-image]')) event.target.remove();
    }, true);

    const poster = url => `
        <div class="relative grid place-items-center w-full h-full bg-gray-200 dark:bg-gray-700 text-sm rounded-lg overflow-hidden">
            ${escapeHTML(i18n.noArt)}
            ${url ? `<img data-stat-image loading="lazy" src="${escapeHTML(url)}" alt="" class="absolute inset-0 w-full h-full object-cover">` : ''}
        </div>`;

    const filters = document.getElementById('new-media-filters');
    let recentMedia = [];
    filters?.addEventListener('click', event => {
        const filter = event.target.closest('button[data-kind]');
        if (filter) renderNewlyAdded(recentMedia, filter.dataset.kind);
    });

    const renderNewlyAdded = (media, kind = 'all') => {
        if (!dom.newlyAddedSection || !dom.newlyAddedContainer) return;

        // O que se desenhou da vez anterior sai antes de ser substituído: sem
        // isto, cada mudança de filtro deixava mais um `ResizeObserver` preso
        // a uma fila que já não está na página.
        destruirContexto(state.contextos.novidades);

        if (!media || media.length === 0) {
            dom.newlyAddedSection.classList.add('hidden');
            return;
        }

        recentMedia = media;
        const groups = {
            all: media,
            movie: media.filter(item => item.media_type === 'movie'),
            series: media.filter(item => ['show', 'season', 'episode', 'series'].includes(item.media_type))
        };
        filters?.querySelectorAll('button').forEach(button => {
            const count = groups[button.dataset.kind].length;
            button.disabled = !count;
            button.setAttribute('aria-pressed', String(button.dataset.kind === kind));
            button.querySelector('span').textContent = count;
        });
        dom.newlyAddedContainer.scrollLeft = 0;
        dom.newlyAddedContainer.innerHTML = groups[kind].map(item => {
            const addedAgo = formatTimeAgo(item.added_at);
            let title = item.title;
            let subtitle = item.year || '';

            if (item.media_type === 'episode') {
                title = item.grandparent_title || item.title;
                if (item.parent_media_index > 0 && item.media_index > 0) {
                    subtitle = `S${String(item.parent_media_index).padStart(2, '0')} · E${String(item.media_index).padStart(2, '0')}`;
                } else {
                    subtitle = item.title;
                }
            } else if (item.media_type === 'season') {
                title = item.parent_title || item.title;
                subtitle = item.title;
            }

            return `
                <div class="flex-shrink-0 w-36 group snap-start">
                    <div class="relative h-52 group-hover:shadow-lg rounded-lg transition-shadow">
                        ${poster(item.poster_url)}
                        <div class="absolute bottom-0 left-0 right-0 bg-gradient-to-t from-black/80 to-transparent p-2 rounded-b-lg">
                            <p class="text-white text-xs font-semibold truncate">${addedAgo ? escapeHTML(i18n.added + ' ' + addedAgo) : ''}</p>
                        </div>
                    </div>
                    <p class="text-sm font-semibold text-gray-800 dark:text-gray-200 mt-2 truncate" title="${escapeHTML(title)}">${escapeHTML(title)}</p>
                    <p class="text-xs text-gray-500 dark:text-gray-400 truncate">${escapeHTML(subtitle)}</p>
                </div>
            `;
        }).join('');
        
        dom.newlyAddedSection.classList.remove('hidden');
        setupHorizontalScroll(dom.newlyAddedContainer, dom.scrollLeftBtn, dom.scrollRightBtn, state.contextos.novidades);
    };

    // ------------------------------------------
    // RECOMENDAÇÕES ("Porque assistiu X, pode gostar de Y")
    // ------------------------------------------

    /**
     * O lugar das faixas enquanto elas não chegam.
     *
     * ⚡ A secção era pedida dentro do `Promise.all` do fluxo principal e
     * SEGURAVA a página inteira: as estatísticas já tinham chegado e ninguém as
     * via, porque o `statsContainer` só deixava de estar escondido depois de o
     * motor de recomendações — a chamada mais cara do painel — responder.
     * Agora carrega sozinha, e o que se mostra entretanto é isto.
     *
     * ⚠️ As classes são escritas por extenso: o Tailwind procura nomes LITERAIS
     * nos ficheiros, e uma classe montada em tempo de execução nunca chega ao
     * CSS.
     */
    const esqueletoDeRecomendacoes = () => {
        const cartao = `
            <div class="flex-shrink-0 w-36">
                <div class="w-36 h-52 rounded-lg bg-gray-200 dark:bg-gray-700/60"></div>
                <div class="h-3 mt-2 rounded bg-gray-200 dark:bg-gray-700/60"></div>
                <div class="h-3 mt-1.5 w-2/3 rounded bg-gray-200 dark:bg-gray-700/60"></div>
            </div>`;

        return `
            <div class="animate-pulse" aria-hidden="true">
                <div class="h-4 w-64 max-w-full rounded bg-gray-200 dark:bg-gray-700/60 mb-4"></div>
                <div class="flex space-x-4 overflow-hidden">${cartao.repeat(6)}</div>
            </div>`;
    };

    /**
     * O lugar da análise pessoal enquanto ela não chega.
     *
     * Espelha a forma do que vem a seguir — quatro cartões e dois gráficos —
     * para a página não saltar quando a resposta entrar.
     */
    const esqueletoDaAnalisePessoal = () => {
        const cartao = `<div class="h-24 rounded-xl bg-gray-200 dark:bg-gray-700/60"></div>`;

        return `
            <div class="animate-pulse bg-white dark:bg-gray-800/50 p-6 rounded-xl shadow-lg border border-gray-200 dark:border-gray-700 space-y-6" aria-hidden="true">
                <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">${cartao.repeat(4)}</div>
                <div class="grid grid-cols-1 lg:grid-cols-5 gap-6 pt-6 border-t border-gray-200 dark:border-gray-700">
                    <div class="lg:col-span-3 h-80 rounded-xl bg-gray-200 dark:bg-gray-700/60"></div>
                    <div class="lg:col-span-2 h-80 rounded-xl bg-gray-200 dark:bg-gray-700/60"></div>
                </div>
            </div>`;
    };

    const renderRecommendations = (sections, reason) => {
        if (!dom.recommendationsSection || !dom.recommendationsContainer) return;

        destruirContexto(state.contextos.recomendacoes);

        if (!sections || sections.length === 0) {
            // Quem já assistiu alguma coisa merece saber PORQUE não há sugestões
            // (o servidor ainda não tem cruzamentos suficientes). Sem histórico
            // — ou com a funcionalidade desligada — a secção não faz sentido de
            // todo e desaparece.
            if (reason === 'not_enough_data') {
                dom.recommendationsContainer.innerHTML = `<p class="text-sm text-gray-500 dark:text-gray-400">${escapeHTML(i18n.recommendationsEmpty || '')}</p>`;
                dom.recommendationsSection.classList.remove('hidden');
            } else {
                // Esvaziar antes de esconder: o que lá está é o esqueleto, e
                // deixá-lo pendurado faria a secção reaparecer a fingir que
                // ainda está a carregar se alguém voltar a mostrá-la.
                dom.recommendationsContainer.innerHTML = '';
                dom.recommendationsSection.classList.add('hidden');
            }
            return;
        }

        dom.recommendationsContainer.innerHTML = sections.map((section, index) => {
            const heading = section.source === 'trending'
                ? escapeHTML(i18n.trendingTitle)
                : `<span class="font-medium text-gray-600 dark:text-gray-300">${escapeHTML(i18n.becauseYouWatched)}</span>
                   <span class="text-purple-700 dark:text-purple-300">${escapeHTML(section.seed?.title)}</span>`;
            const rowId = `recommendation-row-${index}`;

            return `
                <div>
                    <div class="flex items-center justify-between gap-3 mb-3 group/container">
                        <h4 id="${rowId}-title" class="text-base font-bold text-gray-800 dark:text-gray-100 min-w-0 break-words">${heading}</h4>
                        <div class="flex items-center space-x-2 flex-shrink-0">
                            <button type="button" class="scroll-button" data-scroll="left" data-target="${rowId}" aria-label="${escapeHTML(i18n.previous || '')}">
                                <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" /></svg>
                            </button>
                            <button type="button" class="scroll-button" data-scroll="right" data-target="${rowId}" aria-label="${escapeHTML(i18n.next || '')}">
                                <svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" /></svg>
                            </button>
                        </div>
                    </div>
                    <div id="${rowId}" role="group" tabindex="0" aria-labelledby="${rowId}-title" class="flex space-x-4 overflow-x-auto pb-2 horizontal-scroll scroll-smooth snap-x">
                        ${section.items.map(item => renderRecommendationCard(item, i18n)).join('')}
                    </div>
                </div>
            `;
        }).join('');

        // As setas só existem depois de o HTML ser injetado: ligamos aqui.
        sections.forEach((_section, index) => {
            const row = document.getElementById(`recommendation-row-${index}`);
            const leftBtn = dom.recommendationsContainer.querySelector(`[data-scroll="left"][data-target="recommendation-row-${index}"]`);
            const rightBtn = dom.recommendationsContainer.querySelector(`[data-scroll="right"][data-target="recommendation-row-${index}"]`);
            setupHorizontalScroll(row, leftBtn, rightBtn, state.contextos.recomendacoes);
        });

        dom.recommendationsSection.classList.remove('hidden');
    };

    const renderAdminSummary = (stats) => {
        if (!dom.adminSummaryCards) return;
        const totalDuration = stats.reduce((sum, user) => sum + user.total_duration, 0);
        const totalPlays = stats.reduce((sum, user) => sum + user.plays, 0);
        const activeUsers = new Set(stats.map(user => user.user_id)).size;

        const champion = stats[0]?.username || '—';
        dom.adminSummaryCards.innerHTML = `
            ${createStatCard('<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 8v4l3 3m6-3a9 9 0 11-18 0 9 9 0 0118 0z" /></svg>', i18n.totalTimeWatched, formatDuration(totalDuration), 'bg-blue-500 text-white')}
            ${createStatCard('<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14.752 11.168l-3.197-2.132A1 1 0 0010 9.87v4.263a1 1 0 001.555.832l3.197-2.132a1 1 0 000-1.664z" /><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M21 12a9 9 0 11-18 0 9 9 0 0118 0z" /></svg>', i18n.totalPlays, totalPlays.toLocaleString(), 'bg-green-500 text-white')}
            ${createStatCard('<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M17 20h5v-2a3 3 0 00-5.356-1.857M17 20H7m10 0v-2c0-.656-.126-1.283-.356-1.857M7 20H2v-2a3 3 0 015.356-1.857M7 20v-2c0-.656.126-1.283.356-1.857m0 0a5.002 5.002 0 019.288 0M15 7a3 3 0 11-6 0 3 3 0 016 0zm6 3a2 2 0 11-4 0 2 2 0 014 0zM7 10a2 2 0 11-4 0 2 2 0 014 0z" /></svg>', i18n.activeUsers, activeUsers, 'bg-purple-500 text-white')}
            ${createStatCard('<svg class="h-6 w-6" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M13 10V3L4 14h7v7l9-11h-7z" /></svg>', i18n.periodChampion, champion, 'bg-yellow-500 text-white')}
            ${createStatCard('⏱️', i18n.perPlay, totalPlays ? formatDuration(totalDuration / totalPlays) : '—', 'bg-indigo-100 text-indigo-900 dark:bg-indigo-900/50 dark:text-indigo-100')}
            ${createStatCard('📊', i18n.perUser, activeUsers ? formatDuration(totalDuration / activeUsers) : '—', 'bg-teal-100 text-teal-900 dark:bg-teal-900/50 dark:text-teal-100')}
        `;
    };

    // O dono do servidor aparece no pódio como toda a gente. Dizer quem é
    // evita a pergunta "e este, que vê tudo e não tem plano?" — e o avatar dele
    // vem agora preenchido, que antes era o "?" (ele não está na lista de
    // utilizadores do servidor).
    const adminBadge = (user, classes = '') => user.is_admin
        ? `<span class="${classes} inline-flex items-center gap-1 text-[10px] font-bold uppercase tracking-wide px-1.5 py-0.5 rounded bg-yellow-100 text-yellow-800 dark:bg-yellow-900/40 dark:text-yellow-300" title="${escapeHTML(i18n.administrator || 'Administrador')}">
             <svg class="w-3 h-3" viewBox="0 0 20 20" fill="currentColor"><path d="M2.5 5.5l2.6 2.2L8 4l2.9 3.7 2.6-2.2.9 8.5H1.6l.9-8.5z"/></svg>
             ${escapeHTML(i18n.administrator || 'Administrador')}
           </span>`
        : '';

    const medals = [
        { badge: 'bg-amber-300 text-amber-950', card: 'sm:order-2 sm:pt-10 from-amber-100/90 border-amber-300 dark:from-amber-500/20 dark:border-amber-400/50', ring: 'ring-amber-400' },
        { badge: 'bg-slate-200 text-slate-800', card: 'sm:order-1 sm:mt-4 sm:pt-6 from-slate-100 border-slate-300 dark:from-slate-500/25 dark:border-slate-500/60', ring: 'ring-slate-400' },
        { badge: 'bg-orange-200 text-orange-950', card: 'sm:order-3 sm:mt-6 sm:pt-4 from-orange-100/80 border-orange-200 dark:from-orange-500/15 dark:border-orange-500/40', ring: 'ring-orange-400' }
    ];

    const avatar = (user, classes) => `
        <span aria-hidden="true" class="relative shrink-0 place-items-center rounded-full overflow-hidden bg-gray-200 dark:bg-gray-700 font-bold ${classes}">
            ${escapeHTML(Array.from(user.username || '?')[0].toUpperCase())}
            ${user.thumb ? `<img src="${escapeHTML(user.thumb)}" class="absolute inset-0 w-full h-full object-cover" alt="" data-stat-image>` : ''}
        </span>`;

    const playsLabel = count => count === 1 ? i18n.onePlay : i18n.playCount.replace('{count}', count.toLocaleString());
    const normalizeName = name => (name || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
    const percent = new Intl.NumberFormat(document.documentElement.lang || 'pt-BR', { style: 'percent', maximumFractionDigits: 1 });

    const renderPodium = (ranking) => {
        if (!dom.podiumContainer) return;
        if (!ranking.length) {
            dom.podiumContainer.innerHTML = `<p class="py-8 text-center text-gray-500 dark:text-gray-400">${i18n.noOneWatched}</p>`;
            return;
        }

        const byTime = state.metric === 'total_duration';
        const winners = ranking.slice(0, 3);
        const hasAdmin = winners.some(({ user }) => user.is_admin);
        dom.podiumContainer.innerHTML = winners.map(({ user, rank, share }, index) => {
            const medal = medals[index];
            const duration = formatDuration(user.total_duration);
            const plays = playsLabel(user.plays);
            const fraction = (byTime ? i18n.shareTime : i18n.sharePlays).replace('{share}', percent.format(share));
            return `
                <button type="button" aria-haspopup="dialog" data-username="${escapeHTML(user.original_username)}" data-plex-user-id="${escapeHTML(user.user_id)}"
                    class="flex sm:flex-col items-center gap-3 p-3 sm:pb-5 sm:justify-end sm:w-1/3 sm:max-w-xs min-w-0 border rounded-2xl bg-gradient-to-b to-transparent text-gray-900 dark:text-white transition-shadow hover:shadow-md focus-visible:ring-2 focus-visible:ring-amber-500 ${medal.card}">
                    <span class="relative shrink-0 sm:mb-1">
                        ${avatar(user, `grid w-12 h-12 sm:w-16 sm:h-16 ring-2 ring-offset-2 dark:ring-offset-gray-800 ${medal.ring}`)}
                        <span class="absolute -bottom-2 left-1/2 -translate-x-1/2 text-xs px-2.5 py-0.5 rounded-full font-extrabold shadow-sm ${medal.badge}">${rank}º</span>
                    </span>
                    <span class="min-w-0 w-full text-left sm:text-center">
                        <span class="block font-bold truncate sm:text-lg" title="${escapeHTML(user.username)}">${escapeHTML(user.username)}</span>
                        ${hasAdmin ? `<span class="sm:flex sm:justify-center sm:h-6">${adminBadge(user, 'mt-1')}</span>` : ''}
                        <span class="block text-sm sm:text-lg font-bold tabular-nums mt-1">${byTime ? duration : plays}</span>
                        <span class="block text-xs lg:text-sm text-gray-600 dark:text-gray-300">${byTime ? plays : duration}<span class="hidden lg:inline"> · </span><span class="block lg:inline">${fraction}</span></span>
                    </span>
                </button>`;
        }).join('');
    };

    // As posições e a participação são do período inteiro, mesmo durante a busca.
    const renderRanking = () => {
        const metric = state.metric;
        const byTime = metric === 'total_duration';
        const total = state.allUsersData.reduce((sum, user) => sum + user[metric], 0);
        const secondary = byTime ? 'plays' : 'total_duration';
        const sorted = [...state.allUsersData].sort((a, b) => b[metric] - a[metric] ||
            b[secondary] - a[secondary] || (a.username || '').localeCompare(b.username || ''));
        state.ranking = sorted.map((user, index) => ({
            user, rank: index + 1, share: total ? user[metric] / total : 0, name: normalizeName(user.username)
        }));
        state.currentPage = 1;
        dom.rankingMetric.querySelectorAll('button').forEach(button => {
            button.setAttribute('aria-pressed', String(button.dataset.metric === metric));
        });
        dom.rankingCriteria.textContent = byTime ? i18n.byTime : i18n.byPlays;
        dom.rankTime.setAttribute('aria-sort', byTime ? 'descending' : 'none');
        dom.rankPlays.setAttribute('aria-sort', byTime ? 'none' : 'descending');
        renderAdminSummary(sorted);
        renderPodium(state.ranking);
        dom.otherUsersSection.classList.toggle('hidden', !sorted.length);
        renderUsersTable();
    };

    const renderUsersTable = () => {
        const query = normalizeName(dom.rankingSearch.value.trim());
        const matches = query ? state.ranking.filter(entry => entry.name.includes(query)) : state.ranking;
        const perPage = Number(dom.itemsPerPageSelect.value);
        const totalPages = Math.ceil(matches.length / perPage) || 1;
        state.currentPage = Math.max(1, Math.min(state.currentPage, totalPages));
        const start = (state.currentPage - 1) * perPage;
        const page = matches.slice(start, start + perPage);
        const byTime = state.metric === 'total_duration';

        dom.userListBody.innerHTML = page.map(({ user, rank, share }) => {
            const duration = formatDuration(user.total_duration);
            const plays = playsLabel(user.plays);
            return `
                <tr class="hover:bg-amber-50/60 dark:hover:bg-gray-700/50 cursor-pointer" data-username="${escapeHTML(user.original_username)}" data-plex-user-id="${escapeHTML(user.user_id)}">
                    <td class="text-center"><span class="inline-block min-w-7 rounded-lg py-1 text-xs font-bold ${medals[rank - 1]?.badge || ''}">${rank}º</span></td>
                    <td class="py-3">
                        <button type="button" aria-haspopup="dialog" class="flex items-center w-full gap-2 sm:gap-3 rounded-lg text-left focus-visible:ring-2 focus-visible:ring-amber-500">
                            ${avatar(user, 'hidden sm:grid w-10 h-10')}
                            <span class="min-w-0">
                                <span class="block font-semibold truncate text-gray-900 dark:text-white" title="${escapeHTML(user.username)}">${escapeHTML(user.username)}</span>
                                ${adminBadge(user)}
                                <span class="block md:hidden text-xs mt-1">${byTime ? duration : plays} · ${byTime ? plays : duration}</span>
                            </span>
                        </button>
                    </td>
                    <td class="hidden md:table-cell text-right tabular-nums ${byTime ? 'font-bold' : ''}">${duration}</td>
                    <td class="hidden md:table-cell text-right tabular-nums ${byTime ? '' : 'font-bold'}">${user.plays.toLocaleString()}</td>
                    <td class="pr-3 sm:pr-5">
                        <div class="flex flex-col-reverse md:flex-row items-end md:items-center md:pl-6 gap-1 md:gap-3">
                            <div class="w-full h-1.5 rounded-full bg-gray-100 dark:bg-gray-700 overflow-hidden" aria-hidden="true">
                                <div class="h-full rounded-full bg-amber-400" style="width: ${share * 100}%"></div>
                            </div>
                            <span class="text-right text-xs font-semibold tabular-nums min-w-12">${percent.format(share)}</span>
                        </div>
                    </td>
                </tr>`;
        }).join('') || `<tr><td colspan="5" class="text-center py-8 px-4">${i18n.noMatch}</td></tr>`;

        dom.rankingCount.textContent = i18n.rankingCount.replace('{start}', page.length ? start + 1 : 0)
            .replace('{end}', start + page.length).replace('{total}', matches.length);
        dom.paginationControls.classList.toggle('hidden', totalPages <= 1);
        dom.rankingPage.textContent = i18n.pageOf.replace('{currentPage}', state.currentPage).replace('{totalPages}', totalPages);
        dom.prevPage.disabled = state.currentPage === 1;
        dom.nextPage.disabled = state.currentPage === totalPages;
    };

    // ==========================================
    // RENDERIZADORES DE GRÁFICOS
    // ==========================================

    const renderMainChart = (stats) => {
        if (!dom.mainBarChartCanvas) return;
        const contexto = state.contextos.pagina;
        contexto.charts.mainBar?.destroy();
        
        const colors = getChartColors();
        const top15Users = stats.slice(0, 15);
        dom.mainBarChartCanvas.parentElement.style.height = `${Math.max(165, top15Users.length * 34 + 56)}px`;
        
        contexto.charts.mainBar = new Chart(dom.mainBarChartCanvas.getContext('2d'), {
            type: 'bar',
            data: { 
                labels: top15Users.map(u => u.username), 
                datasets: [{ 
                    label: i18n.hoursWatched, 
                    data: top15Users.map(u => (u.total_duration / 3600).toFixed(2)), 
                    backgroundColor: 'rgba(251, 191, 36, 0.6)', 
                    borderColor: 'rgba(251, 191, 36, 1)', 
                    borderWidth: 1, 
                    borderRadius: 4 
                }] 
            },
            options: {
                indexAxis: 'y',
                responsive: true, maintainAspectRatio: false,
                plugins: {
                    legend: { display: false },
                    tooltip: { callbacks: { label: c => formatDuration(top15Users[c.dataIndex].total_duration) } }
                },
                scales: {
                    x: { beginAtZero: true, title: { display: true, text: i18n.hours, color: colors.textColor },
                        ticks: { color: colors.textColor }, grid: { color: colors.gridColor } },
                    y: { ticks: { color: colors.textColor, autoSkip: false, callback(value) {
                        const name = this.getLabelForValue(value) || '';
                        const limit = this.chart.width < 480 ? 11 : 30;
                        return name.length > limit ? name.slice(0, limit) + '…' : name;
                    } }, grid: { display: false } }
                }
            }
        });
    };

    const renderUserActivityChart = (canvas, weeklyDataArray, contexto) => {
        if (!canvas) return;
        contexto.charts.activity?.destroy();
        
        const colors = getChartColors();
        contexto.charts.activity = new Chart(canvas.getContext('2d'), {
            type: 'bar',
            data: { 
                labels: [i18n.sun, i18n.mon, i18n.tue, i18n.wed, i18n.thu, i18n.fri, i18n.sat], 
                datasets: [{ 
                    label: i18n.hoursWatched, 
                    data: weeklyDataArray, 
                    backgroundColor: 'rgba(59, 130, 246, 0.6)', 
                    borderColor: 'rgba(59, 130, 246, 1)', 
                    borderWidth: 1, 
                    borderRadius: 4 
                }] 
            },
            options: { 
                responsive: true, maintainAspectRatio: false, 
                plugins: { legend: { display: false }, tooltip: { backgroundColor: colors.tooltipBg, titleColor: colors.textColor, bodyColor: colors.textColor, callbacks: { label: (c) => `${i18n.duration}: ${c.parsed.y} ${i18n.hours}` } } }, 
                scales: { y: { beginAtZero: true, title: { display: true, text: i18n.hoursWatched, color: colors.textColor }, ticks: { color: colors.textColor }, grid: { color: colors.gridColor } }, x: { ticks: { color: colors.textColor }, grid: { display: false } } } 
            }
        });
    };

    const renderUserContentTypeChart = (canvas, contentDataArray, contexto) => {
        if (!canvas) return;
        contexto.charts.contentType?.destroy();
        
        const colors = getChartColors();
        contexto.charts.contentType = new Chart(canvas.getContext('2d'), {
            type: 'doughnut',
            data: {
                labels: [i18n.movies, i18n.episodes],
                datasets: [{ data: contentDataArray, backgroundColor: colors.doughnutColors, borderColor: colors.tooltipBg, borderWidth: 4 }]
            },
            options: {
                responsive: true, maintainAspectRatio: false,
                plugins: {
                    legend: { position: 'bottom', labels: { color: colors.textColor, font: { size: 14 } } },
                    tooltip: { backgroundColor: colors.tooltipBg, titleColor: colors.textColor, bodyColor: colors.textColor, callbacks: { label: (c) => `${c.label}: ${c.parsed}` } }
                }
            }
        });
    };

    // ==========================================
    // RENDERIZADOR DE ESTATÍSTICAS PESSOAIS (COMPLETO)
    // ==========================================

    const renderUserAnalysis = async (userId, username, days, containerElement, contexto) => {
        try {
            const url = urls.userStatsUrl.replace('/0', `/${userId}`);
            const data = await fetchAPI(`${url}?days=${days}`);
            if (!data.success || !data.details) throw new Error(data.message || i18n.loadingFailed);
            const details = data.details;
            
            const isOwnerViewing = String(userId) === String(currentUser.id);
            const isAdminViewing = currentUser.role === 'admin';
            
            // Renderização de Histórico Recente
            let recentHtml = `<p class="text-gray-500 dark:text-gray-400 text-center w-full">${i18n.noRecentActivity}</p>`;
            if (details.recent && details.recent.length > 0) {
                recentHtml = details.recent.map(item => {
                    const title = item.series || item.title;
                    const info = [item.series && item.title, item.play_date].filter(Boolean).join(' · ');
                    return `<div class="text-center flex-shrink-0 w-32 snap-start" title="${escapeHTML(title)} · ${escapeHTML(info)}">
                        <div class="h-48">${poster(item.poster_url)}</div>
                        <p class="text-sm font-semibold mt-2 truncate">${escapeHTML(title)}</p>
                        <p class="text-xs text-gray-500 dark:text-gray-400 line-clamp-2">${escapeHTML(info)}</p>
                    </div>`;
                }).join('');
            }
            
            // Renderização de Conquistas
            let achievementsHtmlForContainer = '';
            if (details.achievements && details.achievements.length > 0) {
                const achievementsTitle = isOwnerViewing ? i18n.myAchievements : i18n.userAchievements.replace('{username}', `<strong>${escapeHTML(username)}</strong>`);
                achievementsHtmlForContainer = `
                    <div class="pt-6 border-t border-gray-200 dark:border-gray-700">
                        <h4 class="text-xl font-semibold mb-4 text-gray-900 dark:text-gray-100">${achievementsTitle}</h4>
                        <div class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4" role="list">
                            ${details.achievements.map(ach => `
                                <div class="achievement-badge unlocked-${escapeHTML(ach.level)}" role="listitem" tabindex="0">
                                    <span class="icon" aria-hidden="true">${escapeHTML(ach.icon)}</span><span class="title">${escapeHTML(ach.title)}</span>
                                    <div class="tooltip" role="tooltip">${escapeHTML(ach.description)}</div>
                                </div>
                            `).join('')}
                        </div>
                    </div>
                `;
            }

            // Renderização do Nível / Barra de XP
            let levelHtmlForContainer = '';
            if (details.level_info) {
                const lvl = details.level_info;
                const levelTitle = isOwnerViewing ? (i18n.myLevel || 'O Meu Nível') : (i18n.userLevel || 'Nível de {username}').replace('{username}', `<strong>${escapeHTML(username)}</strong>`);
                const nextLevelText = lvl.is_max_level
                    ? (i18n.maxLevelReached || 'Nível máximo atingido! 🎉')
                    : (i18n.xpToNextLevel || '{xp} XP para o próximo nível').replace('{xp}', Number(lvl.xp_for_next_level).toLocaleString());

                levelHtmlForContainer = `
                    <div class="pt-6 border-t border-gray-200 dark:border-gray-700">
                        <h4 class="text-xl font-semibold mb-4 text-gray-900 dark:text-gray-100">${levelTitle}</h4>
                        <div class="bg-gradient-to-br from-indigo-50 to-purple-50 dark:from-indigo-900/20 dark:to-purple-900/20 rounded-2xl p-5 border border-indigo-100 dark:border-indigo-800/30">
                            <div class="flex items-center justify-between mb-3">
                                <div class="flex items-center gap-3">
                                    <span class="text-4xl">${escapeHTML(lvl.level_icon)}</span>
                                    <div>
                                        <p class="text-xs font-semibold text-indigo-500 dark:text-indigo-400 uppercase tracking-wide">${i18n.level || 'Nível'} ${escapeHTML(lvl.level_number)}</p>
                                        <p class="text-lg font-bold text-gray-900 dark:text-white leading-tight">${escapeHTML(lvl.level_name)}</p>
                                    </div>
                                </div>
                                <div class="text-right">
                                    <p class="text-2xl font-extrabold text-indigo-600 dark:text-indigo-400">${Number(lvl.xp).toLocaleString()}</p>
                                    <p class="text-xs text-gray-500 dark:text-gray-400">XP</p>
                                </div>
                            </div>
                            <div class="w-full bg-white/60 dark:bg-black/20 rounded-full h-3 overflow-hidden">
                                <div class="bg-gradient-to-r from-indigo-500 to-purple-500 h-3 rounded-full transition-all duration-700" style="width: ${Math.min(100, Math.max(0, Number(lvl.progress_percent) || 0))}%"></div>
                            </div>
                            <p class="text-xs text-gray-500 dark:text-gray-400 mt-2 text-right">${nextLevelText}</p>
                        </div>
                    </div>
                `;
            }

            const totalDuration = Number(details.total_duration) || Number(details.total_movie_duration || 0) + Number(details.total_episode_duration || 0);
            const plays = Number(details.plays) || Number(details.movie_count || 0) + Number(details.episode_count || 0);
            const week = (details.weekly_activity_js || []).map(Number);
            const peak = Math.max(0, ...week);
            const weekday = [i18n.sun, i18n.mon, i18n.tue, i18n.wed, i18n.thu, i18n.fri, i18n.sat][week.indexOf(peak)];

            // Container Base
            let chartsAndRecentHtml = '';
            if (isOwnerViewing || isAdminViewing) {
                chartsAndRecentHtml = `
                    <div class="grid grid-cols-1 lg:grid-cols-5 gap-6 pt-6 border-t border-gray-200 dark:border-gray-700">
                        <div class="lg:col-span-3">
                            <h4 class="text-xl font-semibold mb-4 text-gray-900 dark:text-gray-100 text-center">${i18n.activityByWeekday}</h4>
                            <div class="w-full h-80 p-2"><canvas id="activityBarChart"></canvas></div>
                        </div>
                        <div class="lg:col-span-2">
                            <h4 class="text-xl font-semibold mb-4 text-gray-900 dark:text-gray-100 text-center">${i18n.consumedContent}</h4>
                            <div class="w-full h-80 p-2 flex items-center justify-center"><canvas id="contentTypeChart"></canvas></div>
                        </div>
                    </div>
                    <div class="pt-6 border-t border-gray-200 dark:border-gray-700 group/container relative">
                        <div class="flex justify-between items-center mb-2">
                             <h4 class="text-xl font-semibold text-gray-900 dark:text-gray-100">${i18n.mostRecentItems}</h4>
                             <div class="flex items-center space-x-2">
                                <button id="scroll-left-recent-btn" class="scroll-button"><svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" /></svg></button>
                                <button id="scroll-right-recent-btn" class="scroll-button"><svg class="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" /></svg></button>
                            </div>
                        </div>
                        <div id="recent-items-container" class="flex space-x-4 overflow-x-auto py-2 horizontal-scroll scroll-smooth">${recentHtml}</div>
                    </div>
                `;
            } else {
                 chartsAndRecentHtml = `
                 <div class="pt-6 border-t border-gray-200 dark:border-gray-700">
                    <h4 class="text-xl font-semibold mb-4 text-gray-900 dark:text-gray-100 text-center">${i18n.consumedContent}</h4>
                    <div class="w-full h-80 p-2 flex items-center justify-center"><canvas id="contentTypeChart"></canvas></div>
                 </div>`;
            }

            containerElement.innerHTML = `
                <div class="bg-white dark:bg-gray-800/50 p-6 rounded-xl shadow-lg border border-gray-200 dark:border-gray-700 space-y-6">
                    <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-3 gap-4">
                        ${createStatCard('🎬', i18n.movies, (details.movie_count || 0).toLocaleString(), 'bg-blue-100 dark:bg-blue-900/30 text-blue-800 dark:text-blue-200')}
                        ${createStatCard('📺', i18n.episodes, (details.episode_count || 0).toLocaleString(), 'bg-purple-100 dark:bg-purple-900/30 text-purple-800 dark:text-purple-200')}
                        ${createStatCard('⏱️', i18n.totalTime, formatDuration(totalDuration), 'bg-green-100 dark:bg-green-900/30 text-green-800 dark:text-green-200')}
                        ${createStatCard('🎭', i18n.favoriteGenre, details.favorite_genre || i18n.notAvailable, 'bg-red-100 dark:bg-red-900/30 text-red-800 dark:text-red-200')}
                        ${createStatCard('⏳', i18n.perPlay, plays ? formatDuration(totalDuration / plays) : '—', 'bg-indigo-100 dark:bg-indigo-900/30 text-indigo-800 dark:text-indigo-200')}
                        ${isOwnerViewing || isAdminViewing
                            ? createStatCard('📅', i18n.peakDay, peak ? `${weekday} · ${formatDuration(peak)}` : '—', 'bg-teal-100 dark:bg-teal-900/30 text-teal-800 dark:text-teal-200')
                            : createStatCard('▶️', i18n.totalPlays, plays.toLocaleString(), 'bg-teal-100 dark:bg-teal-900/30 text-teal-800 dark:text-teal-200')}
                    </div>
                    ${chartsAndRecentHtml}
                    ${levelHtmlForContainer}
                    ${achievementsHtmlForContainer}
                </div>
            `;

            const canvasContent = containerElement.querySelector('#contentTypeChart');
            renderUserContentTypeChart(canvasContent, [details.movie_count || 0, details.episode_count || 0], contexto);
            
            if(isOwnerViewing || isAdminViewing) {
                const canvasActivity = containerElement.querySelector('#activityBarChart');
                const weeklyData = (details.weekly_activity_js || []).map(s => (s / 3600).toFixed(2));
                renderUserActivityChart(canvasActivity, weeklyData, contexto);

                setupHorizontalScroll(
                    containerElement.querySelector('#recent-items-container'),
                    containerElement.querySelector('#scroll-left-recent-btn'),
                    containerElement.querySelector('#scroll-right-recent-btn'),
                    contexto
                );
            }

        } catch (error) {
            containerElement.innerHTML = `<p class="text-center text-red-500 dark:text-red-400">${i18n.userAnalysisError} ${escapeHTML(error.message)}</p>`;
        }
    };

    // ==========================================
    // GESTÃO DE MODAL
    // ==========================================

    const showUserDetailsModal = async (userId, username, days) => {
        if (!dom.userDetailsModal) return;
        
        dom.userDetailsModal.innerHTML = `
            <div class="w-full max-w-4xl mx-auto my-4 bg-white dark:bg-gray-800 rounded-xl">
                <div class="flex gap-3 justify-between items-center pt-4 px-4 sm:px-6">
                    <h3 class="text-xl font-bold break-all">${escapeHTML(i18n.analysisOf)} ${escapeHTML(username)}</h3>
                    <button type="button" id="modalCloseBtn" aria-label="${escapeHTML(i18n.close)}" class="shrink-0 w-11 h-11 rounded-full hover:bg-gray-100 dark:hover:bg-gray-700 text-3xl">&times;</button>
                </div>
                <div id="modalBody" class="modal-body dark:bg-gray-800 bg-white p-4 sm:p-6 rounded-lg">
                    <div class="text-center py-20 flex flex-col items-center justify-center">
                        <svg class="animate-spin h-8 w-8 text-yellow-500 mx-auto" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24"><circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle><path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path></svg>
                        <p class="mt-4">${i18n.analyzingHistory}</p>
                    </div>
                </div>
            </div>`;
        dom.userDetailsModal.classList.remove('hidden');
        dom.userDetailsModal.querySelector('#modalCloseBtn').onclick = closeModal;
        dom.userDetailsModal.showModal();
        
        const analysisContainer = document.createElement('div');
        // O modal anterior pode não ter chegado a ser fechado (clicar noutra
        // linha com ele aberto); o que ficou para trás sai agora.
        destruirContexto(state.contextos.modal);
        state.contextos.modal = novoContexto();
        const contexto = state.contextos.modal;
        await renderUserAnalysis(userId, username, days, analysisContainer, contexto);
        if (contexto !== state.contextos.modal) {
            destruirContexto(contexto);
            return;
        }
        dom.userDetailsModal.querySelector('#modalBody').replaceChildren(analysisContainer);
    };

    const closeModal = () => {
        if (!dom.userDetailsModal) return;

        // 🐛 Só o que o MODAL desenhou. Isto destruía os gráficos e desligava
        // os observadores de toda a página — ver `novoContexto`.
        destruirContexto(state.contextos.modal);

        state.contextos.modal = novoContexto();
        dom.userDetailsModal.close();
        dom.userDetailsModal.classList.add('hidden');
        dom.userDetailsModal.innerHTML = ''; 
    };

    // ==========================================
    // FLUXO PRINCIPAL (MAIN FETCH)
    // ==========================================

    // ------------------------------------------
    // SECÇÕES QUE CARREGAM SOZINHAS
    // ------------------------------------------
    // ⚡ Estas duas eram pedidas no mesmo `Promise.all` das estatísticas, e o
    // `Promise.all` só resolve com a mais LENTA: a página ficava no spinner até
    // o motor de recomendações responder — e ele lê o histórico do servidor
    // inteiro. São informação a mais, não a espinha da página: cada uma pede o
    // que é seu e aparece quando chegar.

    // ⚠️ **Soltar um pedido do fluxo principal abre uma corrida.** Mexer no
    // filtro de dias depressa (30 → 90 → 30) deixa dois em voo, e o mais LENTO
    // pode chegar em ÚLTIMO: a página ficava com os números de um período que
    // já não é o escolhido, sem erro nenhum e sem nada que o denunciasse.
    // Cada carregamento tira a sua vez e só escreve se ainda for o mais
    // recente a ter sido pedido.
    const ultimoPedido = { novidades: 0, analise: 0 };

    const carregarNovidades = async (days) => {
        if (!dom.newlyAddedSection) return;
        const aMinhaVez = ++ultimoPedido.novidades;

        try {
            const resposta = await fetchAPI(`${urls.recentlyAddedUrl}?days=${days}`);
            if (aMinhaVez !== ultimoPedido.novidades) return;
            if (resposta.success) renderNewlyAdded(resposta.media);
            else dom.newlyAddedSection.classList.add('hidden');
        } catch (error) {
            // Uma falha aqui esconde a secção e mais nada: as estatísticas —
            // que são o que a pessoa veio ver — já estão na página.
            if (aMinhaVez !== ultimoPedido.novidades) return;
            dom.newlyAddedSection.classList.add('hidden');
        }
    };

    /**
     * A análise pessoal (cartões, gráficos, nível e conquistas) do próprio.
     *
     * ⚡ Era a SEGUNDA chamada a segurar a página: o `mainFetch` esperava por
     * ela antes de mostrar o `statsContainer`, por isso o pódio e o ranking —
     * que já tinham chegado na primeira — ficavam à espera de um pedido que
     * não é deles.
     *
     * ⚠️ Escreve num elemento SOLTO e só o troca no fim, como o modal já fazia.
     * É o que permite descartar uma resposta que chegou tarde sem deixar a
     * página meio escrita: enquanto ela não chega, o que está na página é o
     * esqueleto, e não uma análise a ser montada por partes.
     */
    const carregarAnalisePessoal = async (days) => {
        if (!dom.personalAnalysis) return;
        const aMinhaVez = ++ultimoPedido.analise;

        dom.personalAnalysis.innerHTML = esqueletoDaAnalisePessoal();

        const destino = document.createElement('div');
        const contexto = novoContexto();
        // `renderUserAnalysis` trata dos erros dele: uma falha aqui escreve a
        // sua própria mensagem no lugar da análise, e não no `errorContainer`
        // que apagaria a página inteira.
        await renderUserAnalysis(currentUser.id, currentUser.username, days, destino, contexto);

        if (aMinhaVez !== ultimoPedido.analise) {
            // Chegou tarde e não vai para a página: os gráficos que ela criou
            // ficariam vivos sobre um elemento que ninguém vai ver.
            destruirContexto(contexto);
            return;
        }

        destruirContexto(state.contextos.analise);
        state.contextos.analise = contexto;
        dom.personalAnalysis.replaceChildren(destino);
    };

    const carregarRecomendacoes = async () => {
        if (!dom.recommendationsSection || !dom.recommendationsContainer) return;

        dom.recommendationsContainer.innerHTML = esqueletoDeRecomendacoes();
        dom.recommendationsContainer.setAttribute('aria-busy', 'true');
        dom.recommendationsSection.classList.remove('hidden');

        try {
            const resposta = await fetchAPI(urls.recommendationsUrl);
            if (resposta?.success) {
                setupRecommendations(resposta, i18n, renderRecommendations);
            } else {
                dom.recommendationsContainer.innerHTML = '';
                dom.recommendationsSection.classList.add('hidden');
            }
        } catch (error) {
            // Silenciosa de propósito: recomendações são um extra, e um erro
            // vermelho por causa delas dizia à pessoa que a página falhou
            // quando ela está inteira.
            dom.recommendationsContainer.innerHTML = '';
            dom.recommendationsSection.classList.add('hidden');
        } finally {
            dom.recommendationsContainer.removeAttribute('aria-busy');
        }
    };

    const mainFetch = async (days) => {
        const request = ++state.statsRequest;
        // 🛡️ CORREÇÃO DE LAYOUT: Forçar display Flex e classes de centralização Tailwind para o spinner
        dom.loadingIndicator.style.display = 'flex';
        dom.loadingIndicator.classList.add('justify-center', 'items-center', 'flex-col', 'w-full', 'py-12');
        
        dom.statsContainer.classList.add('hidden');
        dom.errorContainer.classList.add('hidden');
        
        try {
            const data = await fetchAPI(`${urls.statsUrl}?days=${days}`);
            if (request !== state.statsRequest) return;
            if (!Array.isArray(data?.stats)) throw new Error(data?.message || i18n.noData);
            state.allUsersData = data.stats;

            if (currentUser.role === 'admin') {
                renderRanking();
                renderMainChart(state.allUsersData);
            } else {
                if (dom.leaderboardList) {
                    if (state.allUsersData.length === 0) {
                        dom.leaderboardList.innerHTML = `<p class="text-center text-gray-500 dark:text-gray-400">${i18n.noOneWatched}</p>`;
                    } else {
                        dom.leaderboardList.innerHTML = state.allUsersData.map((user, index) => {
                            const isCurrentUser = String(user.user_id) === String(currentUser.id);
                            const isPrivate = user.is_private && !isCurrentUser && !currentUser.is_admin;
                            
                            const clickableAttrs = isPrivate ? '' : `role="button" tabindex="0" data-username="${escapeHTML(user.original_username)}" data-plex-user-id="${escapeHTML(user.user_id)}"`;
                            const cursorClass = isPrivate ? 'cursor-default' : 'cursor-pointer hover:bg-gray-100 dark:hover:bg-gray-700/50';
                            const highlightClass = isCurrentUser ? 'bg-yellow-100 dark:bg-yellow-500/20 ring-2 ring-yellow-500' : cursorClass;
                            const levelBadge = (user.level_info && !isPrivate)
                                ? `<span class="text-sm" title="${escapeHTML(user.level_info.level_name)} (${i18n.level || 'Nível'} ${escapeHTML(user.level_info.level_number)})">${escapeHTML(user.level_info.level_icon)}</span>`
                                : '';
                            
                            return `
                            <div class="flex items-center justify-between gap-2 p-2 sm:p-3 rounded-lg ${highlightClass}" ${clickableAttrs}>
                                <div class="flex min-w-0 items-center gap-2">
                                    <span class="font-bold w-5 text-gray-500 dark:text-gray-400 text-lg">${index + 1}</span>
                                    ${avatar(user, 'grid w-10 h-10')}
                                    <span class="font-semibold break-all">${levelBadge} ${escapeHTML(user.username)} ${isCurrentUser ? `(${i18n.you})` : ''}</span>
                                </div>
                                <span class="font-mono text-sm">${formatDuration(user.total_duration)}</span>
                            </div>`;
                        }).join('');
                    }
                }
            }
            dom.statsContainer.classList.remove('hidden');
        } catch (error) {
            if (request !== state.statsRequest) return;
            dom.errorMessage.textContent = error.message;
            dom.errorContainer.classList.remove('hidden');
            dom.statsContainer.classList.add('hidden');
        } finally {
            // Volta a esconder garantindo que não estraga outros layouts
            if (request === state.statsRequest) dom.loadingIndicator.style.display = 'none';
        }
    };

    // ==========================================
    // EVENT LISTENERS GLOBAIS
    // ==========================================

    dom.daysFilter?.addEventListener('change', () => {
        mainFetch(dom.daysFilter.value);
        // 🎯 As novidades são do período escolhido; as recomendações NÃO — elas
        // usam a janela longa que o administrador configurou e ignoram este
        // filtro. Voltar a pedi-las a cada mudança era pagar a chamada mais
        // cara do painel para receber exatamente a mesma resposta.
        if (currentUser.role !== 'admin') {
            carregarNovidades(dom.daysFilter.value);
            carregarAnalisePessoal(dom.daysFilter.value);
        }
    });

    dom.leaderboardList?.addEventListener('keydown', event => {
        if (event.target.matches('[role="button"]') && ['Enter', ' '].includes(event.key)) {
            event.preventDefault();
            event.target.click();
        }
    });

    document.body.addEventListener('click', (e) => { 
        const clickable = e.target.closest('[data-plex-user-id]'); 
        if (clickable) {
            showUserDetailsModal(clickable.dataset.plexUserId, clickable.dataset.username, dom.daysFilter.value); 
        } 
    });
    
    dom.userDetailsModal?.addEventListener('cancel', event => {
        event.preventDefault();
        closeModal();
    });

    dom.userDetailsModal?.addEventListener('click', e => { 
        if (e.target.id === 'userDetailsModal') closeModal(); 
    });

    dom.rankingMetric?.addEventListener('click', event => {
        const button = event.target.closest('button[data-metric]');
        if (!button || button.dataset.metric === state.metric) return;
        state.metric = button.dataset.metric;
        renderRanking();
    });

    const resetPage = () => {
        state.currentPage = 1;
        renderUsersTable();
    };
    dom.rankingSearch?.addEventListener('input', resetPage);
    dom.itemsPerPageSelect?.addEventListener('change', resetPage);
    dom.prevPage?.addEventListener('click', () => { state.currentPage--; renderUsersTable(); });
    dom.nextPage?.addEventListener('click', () => { state.currentPage++; renderUsersTable(); });

    window.addEventListener('themeChanged', () => {
       if(dom.statsContainer.classList.contains('hidden')) return;
       
       const colors = getChartColors();
       const todosOsGraficos = Object.values(state.contextos)
           .flatMap(contexto => Object.values(contexto.charts));

       todosOsGraficos.forEach(chart => {
           if (chart) {
               if(chart.options.scales && chart.options.scales.x) {
                   chart.options.scales.x.ticks.color = colors.textColor;
                   chart.options.scales.y.ticks.color = colors.textColor;
                   const axis = chart.options.indexAxis === 'y' ? chart.options.scales.x : chart.options.scales.y;
                   axis.grid.color = colors.gridColor;
                   axis.title.color = colors.textColor;
               }
               if(chart.options.plugins && chart.options.plugins.tooltip) {
                   chart.options.plugins.tooltip.backgroundColor = colors.tooltipBg;
                   chart.options.plugins.tooltip.titleColor = colors.textColor;
                   chart.options.plugins.tooltip.bodyColor = colors.textColor;
               }
               if(chart.options.plugins && chart.options.plugins.legend && chart.options.plugins.legend.labels) {
                    chart.options.plugins.legend.labels.color = colors.textColor;
               }
               chart.update(); 
           }
       });
    });

    if (dom.daysFilter) {
        mainFetch(dom.daysFilter.value);

        // 🎯 As recomendações são de QUEM ESTÁ A VER, e o dono do servidor
        // também assiste: a rota devolve sempre as do próprio. Ficavam de fora
        // só porque a secção vivia dentro da visão do utilizador comum.
        carregarRecomendacoes();

        if (currentUser.role !== 'admin') {
            carregarNovidades(dom.daysFilter.value);
            carregarAnalisePessoal(dom.daysFilter.value);
        }
    }
});
