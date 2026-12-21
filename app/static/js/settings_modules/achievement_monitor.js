// A busca e o progresso dividem uma única requisição e um único temporizador.
export function monitor(panel, resetHistory) {
    const find = selector => panel.querySelector(selector);
    const account = find('[data-account]');
    const search = find('[data-search-user]');
    const jobs = find('[data-jobs]');
    const message = find('[data-monitor-message]') || find('[data-message]');
    const lifecycle = new AbortController();
    const {signal} = lifecycle;
    let timer, current, version, started, running = false, visible = false;
    let failures = 0, retryAt = 0, needsUsers = true, needsReport = true;

    function active() {
        return panel.isConnected && panel.open && !document.hidden &&
            !panel.closest('[hidden], .hidden') && !panel.parentElement.closest('details:not([open])');
    }

    function stop() {
        clearTimeout(timer);
        current?.abort();
        current = null;
    }

    function schedule(delay) {
        clearTimeout(timer);
        if (active()) timer = setTimeout(update, Math.min(2147483647, Math.max(delay, retryAt - Date.now())));
    }

    function render(data) {
        if (data.users) {
            const previous = account.selectedOptions[0];
            const options = data.users.map(row => new window.Option(row.name, row.id));
            if (previous?.value && !options.some(option => option.value === previous.value)) options.push(previous);
            account.replaceChildren(account.options[0], ...options);
            account.value = previous?.value || '';
            needsUsers = false;
        }
        if (data.html) {
            const groups = [...jobs.querySelectorAll('details')];
            const focus = groups.findIndex(el => el.querySelector('summary:focus'));
            jobs.innerHTML = data.html;
            jobs.querySelectorAll('details').forEach((el, index) => {
                if (groups[index]?.open) el.open = true;
                if (focus === index) el.querySelector('summary')?.focus({preventScroll:true});
            });
            needsReport = false;
            version = JSON.stringify(data.version);
        } else if ('running' in data) {
            if (version !== JSON.stringify(data.version) || !data.running) {
                needsReport = true;
            } else if (find('[data-done]')) {
                find('[data-done]').textContent = data.done;
                find('[data-jobs] progress').value = data.done;
            }
        }
        if ('running' in data) {
            if (data.running && !running) started = Date.now();
            running = data.running;
        }
    }

    async function update() {
        if (!active() || current) return;
        if (Date.now() < retryAt) return schedule(0);
        const controller = new AbortController();
        current = controller;
        const view = needsUsers ? (needsReport ? 'full' : 'users') : needsReport ? 'report' : 'progress';
        const query = new URLSearchParams({view});
        if (needsUsers) query.set('search', search.value);
        const timeout = setTimeout(() => controller.abort(), 20000);
        try {
            const response = await fetch(panel.dataset.url + '?' + query, {signal:controller.signal, cache:'no-store'});
            if (current !== controller || !active()) return;
            if (response.status === 429) {
                const header = response.headers.get('Retry-After');
                retryAt = Date.now() + Math.max(0, Number(header)*1000 || Date.parse(header)-Date.now() || 60000);
            }
            if (response.redirected || [401,403].includes(response.status)) {
                message.textContent = panel.dataset.error;
                return;
            }
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (current !== controller || !active()) return;
            render(data);
            failures = 0;
            message.textContent = '';
            if (needsReport) schedule(0);
            else if (running) {
                const age = Date.now() - started;
                schedule(age < 30000 ? 5000 : age < 300000 ? 10000 : 15000);
            }
        } catch {
            if (current !== controller || !active()) return;
            message.textContent = panel.dataset.error;
            schedule(Math.min(120000, 5000 * 2**Math.min(++failures, 5)));
        } finally {
            clearTimeout(timeout);
            if (current === controller) current = null;
        }
    }

    function refresh() {
        stop();
        needsReport = true;
        return update();
    }

    function visibility() {
        if (!panel.isConnected) {
            stop();
            lifecycle.abort();
            observer.disconnect();
            return;
        }
        if (visible === active()) return;
        visible = active();
        if (visible) refresh();
        else stop();
    }

    const observer = new MutationObserver(visibility);
    for (let parent = panel.parentElement; parent; parent = parent.parentElement) {
        observer.observe(parent, {childList:true, attributes:true, attributeFilter:['class','hidden','open']});
    }
    panel.addEventListener('toggle', visibility, {signal});
    document.addEventListener('visibilitychange', visibility, {signal});
    window.addEventListener('pagehide', () => { visible = false; stop(); }, {signal});
    window.addEventListener('pageshow', visibility, {signal});
    find('[data-refresh]').addEventListener('click', refresh, {signal});
    search.addEventListener('input', () => {
        stop();
        resetHistory();
        needsUsers = true;
        account.value = '';
        schedule(350);
    }, {signal});
    visibility();
    return refresh;
}
