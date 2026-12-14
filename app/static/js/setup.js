import { showToast, buildPinCheckUrl, escapeHTML, lerConfiguracaoDoScript } from './utils.js';
import { aguardarReinicio } from './reinicio.js';

document.addEventListener('DOMContentLoaded', () => {
    // --- ESTADO E DADOS GLOBAIS ---
    const setupData = {
        media_server_type: 'plex',
        plex_url: null, plex_token: null, admin_user: null,
        jellyfin_url: null, jellyfin_api_key: null, admin_user_id: null,
    };

    const ehJellyfin = () => setupData.media_server_type === 'jellyfin';
    let conexao;
    let currentStep = 0;
    
    // --- ELEMENTOS DO DOM ---
    const progressBar = document.getElementById('progressBar');
    const stepIndicator = document.getElementById('step-indicator');
    const wizardSteps = document.querySelectorAll('.wizard-step');
    const wizardContainer = document.getElementById('wizardContainer');
    
    // --- DADOS DO BACKEND (URLs e Traduções) ---
    const { urls, i18n } = lerConfiguracaoDoScript('setup-script');
    const stepTitles = [i18n.step0Title, i18n.step1Title, i18n.step2Title, i18n.step3Title];
    // Passo especial, acessível a partir do ecrã de boas-vindas.
    const RESTORE_STEP = 4;
    let stepBeforeRestore = 0;
    let selectedRestoreFile = null;

    // --- LÓGICA DO WIZARD ---

    const themeButton = document.getElementById('setup-theme');
    themeButton.setAttribute('aria-pressed', String(document.documentElement.classList.contains('dark')));
    themeButton.addEventListener('click', () => {
        const dark = document.documentElement.classList.toggle('dark');
        themeButton.setAttribute('aria-pressed', String(dark));
        try { localStorage.setItem('theme', dark ? 'dark' : 'light'); } catch { /* Preferência temporária */ }
    });

    function navigateToStep(targetStep) {
        const target = wizardSteps[targetStep];
        if (!target || targetStep === currentStep) return;
        if (targetStep < currentStep && targetStep <= 1) conexao?.abort();
        if (targetStep === RESTORE_STEP) stepBeforeRestore = currentStep;
        wizardSteps[currentStep].classList.add('hidden');
        target.classList.remove('hidden');
        currentStep = targetStep;
        const restore = targetStep === RESTORE_STEP;
        progressBar.parentElement.hidden = restore;
        if (!restore) {
            progressBar.parentElement.setAttribute('aria-valuenow', String(currentStep + 1));
            progressBar.style.width = ((currentStep + 1) / stepTitles.length * 100) + '%';
        }
        stepIndicator.textContent = restore ? i18n.step4Title : stepTitles[currentStep];
        const heading = target.querySelector('h2');
        heading.tabIndex = -1;
        heading.focus({ preventScroll: true });
        if (wizardContainer.getBoundingClientRect().top < 0) wizardContainer.scrollIntoView();
    }

    // Voltar ou trocar de servidor invalida também as respostas ainda em trânsito.
    function iniciarConexao() {
        conexao?.abort();
        conexao = new AbortController();
        return conexao.signal;
    }

    // 🐛 CORREÇÃO: ao repor o botão de login usava-se `textContent = 'Login com Plex'`
    // — uma cadeia fixa em português, que ignorava o idioma escolhido e ainda
    // deitava fora o ícone do Plex que vem no HTML. Guardamos o conteúdo original
    // uma única vez e repomo-lo tal e qual.
    const loginButtonEl = document.getElementById('login-with-plex');
    const loginButtonOriginalHtml = loginButtonEl ? loginButtonEl.innerHTML : '';

    function resetLoginButton() {
        if (!loginButtonEl) return;
        loginButtonEl.disabled = false;
        loginButtonEl.innerHTML = loginButtonOriginalHtml;
    }

    async function loginWithPlex() {
        const signal = iniciarConexao();
        const loginButton = loginButtonEl;
        if (loginButton) {
            loginButton.disabled = true;
            loginButton.innerHTML = `<svg class="animate-spin h-5 w-5 mr-3" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg"><circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4" class="opacity-25"></circle><path d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" fill="currentColor" class="opacity-75"></path></svg> ${i18n.verifying}`;
        }
        
        // Abrir no próprio clique, antes que as consultas assíncronas percam a ativação do usuário.
        const authWindow = window.open('about:blank', 'plexAuth', 'width=800,height=700');
        if (!authWindow) {
            showToast(i18n.popupBlocked, 'error');
            resetLoginButton();
            return;
        }
        let timer;
        signal.addEventListener('abort', () => {
            clearTimeout(timer);
            if (!authWindow.closed) authWindow.close();
            resetLoginButton();
        }, { once: true });

        try {
            const contextResponse = await fetch(urls.getPlexAuthContext, { signal });
            if (!contextResponse.ok) throw new Error(i18n.errorGeneric);
            const contextData = await contextResponse.json();
            if (!contextData.success) throw new Error(contextData.message);
            
            const { product_name, client_id } = contextData;

            const plexHeaders = {
                'X-Plex-Product': product_name,
                'X-Plex-Client-Identifier': client_id,
                'Accept': 'application/json'
            };
            const plexResponse = await fetch("https://plex.tv/api/v2/pins?strong=true", {
                method: 'POST',
                headers: plexHeaders, signal
            });
            if (!plexResponse.ok) throw new Error('Falha ao criar PIN de autenticação com o Plex.');
            const pinData = await plexResponse.json();
            const { id: pin_id, code: pin_code } = pinData;

            const authUrlParams = new URLSearchParams({
                'clientID': client_id,
                'code': pin_code,
                'context[device][product]': product_name,
                'context[device][deviceName]': product_name,
                'context[device][platform]': 'Web',
            });
            const auth_url = `https://app.plex.tv/auth#?${authUrlParams.toString()}`;
            if (signal.aborted) return;
            if (authWindow.closed) throw new Error(i18n.loginEnded);
            authWindow.location.replace(auth_url);
            const pollDeadline = Date.now() + 15 * 60 * 1000;
            let checksAfterClose = 0;
            const checkUrl = buildPinCheckUrl(urls.checkPlexPin, client_id, pin_id);

            // Uma consulta por vez. O login pode terminar pouco depois do fechamento da janela.
            async function verificarPin() {
                if (signal.aborted) return;
                if (authWindow.closed) checksAfterClose++;
                if (Date.now() > pollDeadline || checksAfterClose > 3) {
                    showToast(i18n.loginEnded, 'error');
                    conexao.abort();
                    return;
                }
                try {
                    const response = await fetch(checkUrl, { signal });
                    const data = await response.json();
                    if (signal.aborted) return;
                    if (data.success) {
                        if (!authWindow.closed) authWindow.close();
                        resetLoginButton();
                        showToast(i18n.authenticated, 'success');
                        await initializeSetup(signal);
                    } else if (!response.ok || data.message === 'auth_denied') {
                        showToast(data.error || data.message || i18n.unknownError, 'error');
                        conexao.abort();
                    } else {
                        timer = setTimeout(verificarPin, 3000);
                    }
                } catch (error) {
                    if (signal.aborted) return;
                    showToast(`${i18n.verificationError} ${error.message}`, 'error');
                    conexao.abort();
                }
            }
            timer = setTimeout(verificarPin, 3000);
        } catch (error) {
            if (signal.aborted) return;
            showToast(error.message, 'error');
            conexao.abort();
        }
    }
    
    async function initializeSetup(signal) {
        navigateToStep(2);
        const serverListDiv = document.getElementById('server-list');
        serverListDiv.innerHTML = `<p class="text-center p-8 text-gray-600 dark:text-gray-400">${i18n.fetchingServers}</p>`;

        // 🐛 CORREÇÃO: ao voltar atrás e autenticar de novo, a lista de servidores é
        // reconstruída (nenhum rádio fica marcado) mas o botão "Próximo" continuava
        // ativo com a escolha ANTERIOR ainda em `setupData` — dava para avançar e
        // instalar o painel apontado a um servidor que já não estava selecionado.
        setupData.plex_url = null;
        const nextButton = document.getElementById('next-2');
        if (nextButton) nextButton.disabled = true;
        
        try {
            const response = await fetch(urls.getPlexServers, { signal });
            const data = await response.json();

            if (signal.aborted) return;
            if (response.ok && data.success && data.servers.length > 0) {
                setupData.plex_token = data.token;
                setupData.admin_user = data.username;
                
                let serverHtml = `<p class="mb-4 text-gray-600 dark:text-gray-400">${i18n.selectServer}</p>`;
                
                data.servers.forEach((server, index) => {
                    serverHtml += `
                    <div class="p-4 bg-gray-100 dark:bg-gray-700/50 rounded-lg border-2 border-gray-300 dark:border-gray-600">
                        <h3 class="font-bold text-lg text-gray-900 dark:text-white break-words mb-2">${escapeHTML(server.name)}</h3>
                        <div class="space-y-2">
                            ${server.connections.map((conn, connIndex) => {
                                const isSsl = conn.uri.startsWith('https://');
                                return `
                                <label for="server-${index}-${connIndex}" class="flex flex-wrap items-center gap-y-2 p-2 rounded-md hover:bg-gray-200 dark:hover:bg-gray-600 cursor-pointer transition-colors duration-200">
                                    <input type="radio" id="server-${index}-${connIndex}" name="selected_server_uri" value="${escapeHTML(conn.uri)}" class="form-radio h-4 w-4 text-yellow-500 bg-gray-200 dark:bg-gray-900 border-gray-400 dark:border-gray-500 focus:ring-yellow-500 focus:ring-offset-gray-800">
                                    <span class="ml-3 min-w-0 flex-1 basis-32 text-sm text-gray-700 dark:text-gray-300 break-all">${escapeHTML(conn.uri)}</span>
                                    <span class="ml-auto flex items-center gap-2 flex-shrink-0">
                                        <span class="text-xs font-medium px-2 py-1 rounded-full ${isSsl ? 'bg-teal-200 text-teal-800 dark:bg-teal-900 dark:text-teal-200' : 'bg-orange-200 text-orange-800 dark:bg-orange-900 dark:text-orange-300'}">
                                            ${isSsl ? 'SSL' : 'HTTP'}
                                        </span>
                                        <span class="text-xs font-medium px-2 py-1 rounded-full ${conn.local ? 'bg-blue-200 text-blue-800 dark:bg-blue-900 dark:text-blue-200' : 'bg-green-200 text-green-800 dark:bg-green-900 dark:text-green-200'}">
                                            ${conn.local ? i18n.local : i18n.remote}
                                        </span>
                                    </span>
                                </label>
                                `
                            }).join('')}
                        </div>
                    </div>`;
                });

                serverListDiv.innerHTML = serverHtml;
                
                document.querySelectorAll('input[name="selected_server_uri"]').forEach(radio => {
                    radio.addEventListener('change', (e) => {
                        if (e.target.checked) {
                            setupData.plex_url = e.target.value;
                            document.getElementById('next-2').disabled = false;
                        }
                    });
                });
            } else {
                serverListDiv.innerHTML = `<p class="text-center p-8 text-yellow-600 dark:text-yellow-400">${escapeHTML(data.message || i18n.noServersFound)}</p>`;
            }
        } catch (error) {
            if (signal.aborted) return;
            navigateToStep(1);
            showToast(`${i18n.errorGeneric} ${error.message}`, 'error');
        }
    }
    
    // --- Escolha do servidor de média ---
    function selecionarTipoDeServidor(tipo) {
        const mudou = setupData.media_server_type !== tipo;
        setupData.media_server_type = tipo;

        // ⚠️ Trocar de servidor tem de APAGAR o que ficou do outro. É a mesma
        // armadilha do botão "Próximo" que ficava ativo com a escolha anterior
        // (ver `initializeSetup`): quem experimentasse um servidor e mudasse de
        // ideias levava consigo o nome do administrador do primeiro.
        if (mudou) {
            conexao?.abort();
            document.getElementById('jellyfin-connect-result').textContent = '';
            delete setupData.TAUTULLI_URL;
            delete setupData.TAUTULLI_API_KEY;
            setupData.plex_url = null;
            setupData.plex_token = null;
            setupData.jellyfin_url = null;
            setupData.jellyfin_api_key = null;
            setupData.admin_user = null;
            setupData.admin_user_id = null;
            const proximo = document.getElementById('next-2');
            if (proximo) proximo.disabled = true;
        }

        document.querySelectorAll('.server-type-option').forEach(botao => {
            const ativo = botao.dataset.serverType === tipo;
            botao.setAttribute('aria-pressed', String(ativo));
            botao.classList.toggle('dark:border-gray-600', !ativo);
            botao.classList.toggle('dark:bg-yellow-900/30', ativo && tipo === 'plex');
            botao.classList.toggle('dark:bg-purple-900/30', ativo && tipo === 'jellyfin');
            botao.classList.toggle('border-yellow-500', ativo && tipo === 'plex');
            botao.classList.toggle('bg-yellow-50', ativo && tipo === 'plex');
            botao.classList.toggle('border-purple-500', ativo && tipo === 'jellyfin');
            botao.classList.toggle('bg-purple-50', ativo && tipo === 'jellyfin');
            botao.classList.toggle('border-gray-300', !ativo);
        });

        document.getElementById('server-setup-plex')?.classList.toggle('hidden', tipo !== 'plex');
        document.getElementById('server-setup-jellyfin')?.classList.toggle('hidden', tipo !== 'jellyfin');

        // 🐛 O cartão do Tautulli aparecia sempre. Ele só fala com o Plex, por
        // isso num assistente de Jellyfin pedia credenciais de um serviço que
        // nunca ia ser usado — e quem as preenchesse ficava convencido de que
        // tinha ligado alguma coisa.
        document.getElementById('setup-card-tautulli')?.classList.toggle('hidden', tipo !== 'plex');

        // 🐛 E o passo 2 ficava com o texto do OUTRO servidor: quem
        // experimentasse o Jellyfin e voltasse ao Plex via "Conta de
        // Administrador" por cima de uma lista de servidores. O texto é
        // reposto a cada escolha, que é o único momento em que se sabe qual é.
        const titulo = document.getElementById('step2-title');
        const subtitulo = document.getElementById('step2-subtitle');
        if (titulo && tipo === 'plex') titulo.textContent = i18n.selectServerTitle || '';
        if (subtitulo && tipo === 'plex') subtitulo.textContent = i18n.selectServerSubtitle || '';
        if (titulo && tipo === 'jellyfin') titulo.textContent = i18n.selectAdminTitle || '';
        if (subtitulo && tipo === 'jellyfin') subtitulo.textContent = i18n.selectAdmin || '';
    }

    document.querySelectorAll('.server-type-option').forEach(botao => {
        botao.addEventListener('click', () => selecionarTipoDeServidor(botao.dataset.serverType));
    });

    // ⚠️ Corre uma vez no arranque para o ecrã ficar coerente com a escolha por
    // omissão. Sem isto, o que está visível é o que o HTML tiver escrito à mão —
    // e era assim que o cartão do Tautulli e o título do passo 2 ficavam a
    // depender de duas verdades diferentes.
    selecionarTipoDeServidor(setupData.media_server_type);

    // --- Jellyfin: ligar e escolher a conta de administrador ---
    const formularioJellyfin = document.getElementById('server-setup-jellyfin');
    formularioJellyfin.addEventListener('input', () => {
        if (ehJellyfin()) conexao?.abort();
        document.getElementById('jellyfin-connect-result').textContent = '';
    });
    formularioJellyfin.addEventListener('submit', async (event) => {
        event.preventDefault();
        const botao = document.getElementById('connect-jellyfin');
        const resultado = document.getElementById('jellyfin-connect-result');
        const url = document.getElementById('jellyfin_url').value.trim();
        const apiKey = document.getElementById('jellyfin_api_key').value.trim();

        let endereco;
        try { endereco = new URL(url); } catch { /* Orientar ao lado do campo. */ }
        const urlValida = ['http:', 'https:'].includes(endereco?.protocol) && /^https?:\/\//i.test(url);
        if (!urlValida || !apiKey) {
            resultado.textContent = !url || !apiKey ? i18n.jellyfinRequired : i18n.jellyfinInvalid;
            resultado.className = 'text-sm mt-3 text-center text-red-600 dark:text-red-400';
            document.getElementById(urlValida ? 'jellyfin_api_key' : 'jellyfin_url').focus();
            return;
        }

        const signal = iniciarConexao();
        botao.disabled = true;
        botao.textContent = i18n.jellyfinConnecting || 'Conectando...';
        resultado.textContent = '';

        try {
            const resposta = await fetch(urls.jellyfinUsers, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ url, api_key: apiKey }), signal,
            });
            const dados = await resposta.json();

            if (signal.aborted) return;
            if (!resposta.ok || !dados.success) throw new Error(dados.message || i18n.unknownError);
            if (!dados.users.length) throw new Error(i18n.noAdminFound || 'Nenhuma conta encontrada.');

            setupData.jellyfin_url = url;
            setupData.jellyfin_api_key = apiKey;
            mostrarContasJellyfin(dados.users);
            navigateToStep(2);
        } catch (erro) {
            if (signal.aborted) return;
            resultado.textContent = erro.message;
            resultado.className = 'text-sm mt-3 text-center text-red-500';
        } finally {
            botao.disabled = false;
            botao.textContent = i18n.jellyfinConnect || 'Ligar ao Jellyfin';
        }
    });

    function mostrarContasJellyfin(contas) {
        const lista = document.getElementById('server-list');
        const proximo = document.getElementById('next-2');

        // Nenhuma conta escolhida ainda: o botão só abre depois da escolha.
        setupData.admin_user = null;
        setupData.admin_user_id = null;
        if (proximo) proximo.disabled = true;

        // As contas com privilégios de administrador aparecem primeiro.
        const ordenadas = [...contas].sort((a, b) => Number(b.is_admin) - Number(a.is_admin));

        lista.innerHTML = ordenadas.map((conta, indice) => `
            <label for="admin-${indice}" class="flex items-center p-3 bg-gray-100 dark:bg-gray-700/50 rounded-lg border-2 border-gray-300 dark:border-gray-600 hover:bg-gray-200 dark:hover:bg-gray-600 cursor-pointer transition-colors">
                <input type="radio" id="admin-${indice}" name="jellyfin_admin" value="${escapeHTML(conta.id)}" data-name="${escapeHTML(conta.name)}" class="form-radio h-4 w-4 text-purple-500">
                <span class="ml-3 min-w-0 break-words text-sm text-gray-800 dark:text-gray-200">${escapeHTML(conta.name)}</span>
                ${conta.is_admin ? `<span class="ml-auto text-xs font-medium px-2 py-1 rounded-full bg-purple-200 text-purple-800 dark:bg-purple-900 dark:text-purple-200">admin</span>` : ''}
            </label>
        `).join('');

        lista.querySelectorAll('input[name="jellyfin_admin"]').forEach(radio => {
            radio.addEventListener('change', (e) => {
                if (!e.target.checked) return;
                setupData.admin_user_id = e.target.value;
                setupData.admin_user = e.target.dataset.name;
                if (proximo) proximo.disabled = false;
            });
        });
    }

    // Event Listeners
    document.getElementById('start-setup').addEventListener('click', () => navigateToStep(1));
    document.getElementById('login-with-plex').addEventListener('click', loginWithPlex);
    document.querySelectorAll('.btn-prev').forEach(btn => btn.addEventListener('click', () => {
        // A partir do ecrã de restauro, "Anterior" volta ao ponto de onde se veio
        // (o ecrã de boas-vindas), e não para o passo 3 do assistente.
        navigateToStep(currentStep === RESTORE_STEP ? stepBeforeRestore : currentStep - 1);
    }));

    // --- RESTAURO DE BACKUP ---

    document.getElementById('go-to-restore')?.addEventListener('click', () => navigateToStep(RESTORE_STEP));

    const restoreInput = document.getElementById('restore-file-input');
    const restoreLabel = document.getElementById('restore-file-label');
    const restoreSubmit = document.getElementById('restore-submit');
    const restoreDropzone = document.getElementById('restore-dropzone');

    const restorePlaceholder = restoreLabel.textContent;
    function setRestoreFile(file) {
        if (wizardContainer.inert) return;
        selectedRestoreFile = null;
        restoreLabel.textContent = restorePlaceholder;
        restoreSubmit.disabled = true;
        restoreDropzone.classList.remove('border-yellow-500');
        if (!file) return;
        if (!file.name.toLowerCase().endsWith('.zip') || !file.size) {
            restoreInput.value = '';
            showToast(i18n.invalidFileType || 'Selecione um arquivo .zip válido.', 'error');
            return;
        }
        selectedRestoreFile = file;
        if (restoreLabel) {
            const sizeMb = (file.size / (1024 * 1024)).toFixed(2);
            restoreLabel.textContent = `${file.name} (${sizeMb} MB)`;
        }
        if (restoreSubmit) restoreSubmit.disabled = false;
        restoreDropzone?.classList.add('border-yellow-500');
    }

    restoreInput?.addEventListener('change', (e) => setRestoreFile(e.target.files?.[0]));

    // Suporte a arrastar-e-largar, além do clique.
    if (restoreDropzone) {
        ['dragenter', 'dragover'].forEach(evt =>
            restoreDropzone.addEventListener(evt, (e) => {
                e.preventDefault();
                restoreDropzone.classList.add('border-yellow-500');
            })
        );
        restoreDropzone.addEventListener('dragleave', () => {
            if (!selectedRestoreFile) restoreDropzone.classList.remove('border-yellow-500');
        });
        restoreDropzone.addEventListener('drop', (e) => {
            e.preventDefault();
            setRestoreFile(e.dataTransfer?.files?.[0]);
        });
    }

    restoreSubmit?.addEventListener('click', async () => {
        if (!selectedRestoreFile) return;

        // ⚠️ Ação destrutiva e irreversível: pede confirmação explícita.
        if (!confirm(i18n.confirmRestore || 'Isto vai substituir todos os dados desta instalação. Continuar?')) return;

        wizardContainer.inert = true;
        const original = restoreSubmit.textContent;
        restoreSubmit.disabled = true;
        restoreSubmit.textContent = i18n.restoring || 'Restaurando...';

        try {
            const formData = new FormData();
            formData.append('file', selectedRestoreFile);

            // Upload multipart: não passa pelo fetchAPI (que envia JSON).
            const response = await fetch(urls.restoreBackup, { method: 'POST', body: formData });
            const data = await response.json();

            if (!response.ok || !data.success) throw new Error(data.message || `HTTP ${response.status}`);

            showToast(data.message || (i18n.restoreSuccess || 'Backup restaurado!'), 'success');
            // O servidor reinicia sozinho. Esperamos que ele volte — a marca do
            // arranque muda — em vez de contar oito segundos e torcer.
            aguardarReinicio({
                url: urls.status,
                bootId: data.boot_id,
                aoVoltar: () => window.location.reload(),
            });
        } catch (error) {
            wizardContainer.inert = false;
            showToast(`${i18n.restoreFailed || 'Falha ao restaurar'}: ${error.message}`, 'error');
            restoreSubmit.disabled = false;
            restoreSubmit.textContent = original || (i18n.restoreNow || 'Restaurar Agora');
        }
    });
    document.getElementById('next-2').addEventListener('click', () => navigateToStep(3));

    document.getElementById('finish-setup').addEventListener('click', async () => {
        const finishButton = document.getElementById('finish-setup');

        // Barreira de segurança: o servidor recusa (com 400) um pedido sem estes
        // dados, mas aqui a mensagem é imediata e diz para onde voltar.
        const completo = ehJellyfin()
            ? setupData.jellyfin_url && setupData.jellyfin_api_key && setupData.admin_user
            : setupData.plex_url && setupData.plex_token && setupData.admin_user;

        if (!completo) {
            showToast(i18n.missingSetupData || 'Conclua a conexão com o servidor antes de finalizar.', 'error');
            navigateToStep(1);
            return;
        }

        wizardContainer.inert = true;
        finishButton.disabled = true;
        finishButton.textContent = i18n.saving;

        setupData.APP_TITLE = document.getElementById('APP_TITLE').value;
        // O Tautulli só fala com o Plex. Num painel Jellyfin o cartão está
        // escondido, e mandar os campos vazios apagaria em silêncio o que
        // estivesse num config.json restaurado de um painel anterior.
        if (!ehJellyfin()) {
            setupData.TAUTULLI_URL = document.getElementById('tautulli_url').value;
            setupData.TAUTULLI_API_KEY = document.getElementById('tautulli_api_key').value;
        }
        setupData.OVERSEERR_ENABLED = document.getElementById('overseerr_enabled').checked;
        setupData.OVERSEERR_URL = document.getElementById('overseerr_url').value;
        setupData.OVERSEERR_API_KEY = document.getElementById('overseerr_api_key').value;
        
        try {
            const response = await fetch(urls.saveSetup, { 
                method: 'POST', 
                headers: { 'Content-Type': 'application/json' }, 
                body: JSON.stringify(setupData) 
            });
            const result = await response.json();
            if (result.success) {
                // Mudar de tipo de servidor obriga a reiniciar a aplicação (os
                // blueprints guardam a referência ao backend). A sessão vive
                // num cookie e sobrevive, por isso basta esperar e recarregar.
                if (result.restarting) {
                    showToast(result.message || i18n.restarting, 'success');
                    finishButton.textContent = i18n.restarting || '';
                    // ⚠️ Não basta esperar: o processo antigo continua a
                    // responder enquanto não sai, e ele ainda fala com o
                    // servidor ANTIGO. Recarregar cedo demais devolvia a página
                    // de login do Plex a quem acabou de escolher o Jellyfin.
                    aguardarReinicio({
                        url: urls.status,
                        bootId: result.boot_id,
                        aoVoltar: () => { window.location.href = result.redirect_url || '/'; },
                    });
                    return;
                }
                window.location.href = result.redirect_url;
            } else { throw new Error(result.message || i18n.unknownError); }
        } catch (error) {
            showToast(`${i18n.errorGeneric} ${error.message}`, 'error');
            wizardContainer.inert = false;
            finishButton.disabled = false;
            finishButton.textContent = i18n.finishSetup;
        }
    });

    async function handleApiButtonAction(button, endpoint, payloadBuilder, originalTextKey, resultSpanId) {
        const originalText = i18n[originalTextKey];
        const loadingText = button.dataset.loadingText || i18n.testing;
        const resultSpan = document.getElementById(resultSpanId);
        
        if (resultSpan) resultSpan.innerHTML = '';
        button.disabled = true;
        button.textContent = loadingText;

        try {
            const response = await fetch(endpoint, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(payloadBuilder())
            });
            if (!response.ok) {
                const errorData = await response.json().catch(() => ({ message: response.statusText }));
                throw new Error(errorData.message || `HTTP error! status: ${response.status}`);
            }
            const result = await response.json();
            showToast(result.message, result.success ? 'success' : 'error');
            
            if (resultSpan) {
                if (result.success) {
                    resultSpan.innerHTML = `<svg class="w-6 h-6 text-green-500" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" d="M9 12.75L11.25 15 15 9.75M21 12a9 9 0 11-18 0 9 9 0 0118 0z" /></svg>`;
                } else {
                    resultSpan.innerHTML = `<svg class="w-6 h-6 text-red-500" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z" /></svg>`;
                }
            }

        } catch (error) {
            showToast(`${i18n.errorGeneric} ${error.message}`, 'error');
            if (resultSpan) {
                 resultSpan.innerHTML = `<svg class="w-6 h-6 text-red-500" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor"><path stroke-linecap="round" stroke-linejoin="round" d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z" /></svg>`;
            }
        } finally {
            button.disabled = false;
            button.textContent = originalText;
        }
    }
    
    document.getElementById('testTautulli').addEventListener('click', (e) => {
        handleApiButtonAction(e.target, urls.testTautulli, () => ({
            url: document.getElementById('tautulli_url').value,
            api_key: document.getElementById('tautulli_api_key').value
        }), 'testConnection', 'tautulli-test-result');
    });

    document.getElementById('testOverseerr').addEventListener('click', (e) => {
        handleApiButtonAction(e.target, urls.testOverseerr, () => ({
            url: document.getElementById('overseerr_url').value,
            api_key: document.getElementById('overseerr_api_key').value
        }), 'testConnection', 'overseerr-test-result');
    });
    
    // Estado inicial. O passo 0 já vem visível do HTML, por isso basta pintar a
    // barra de progresso e o rótulo — chamar `navigateToStep(0)` aqui fazia o
    // cartão desvanecer e voltar a aparecer a cada carregamento da página.
    stepIndicator.textContent = stepTitles[0] || '';
});
