import {renderAchievementIcons} from './xp_ui.js';

const hub = document.getElementById('achievement-center');
renderAchievementIcons(hub);
const content = hub.querySelector('[data-achievement-content]');
const status = hub.querySelector('[data-center-status]');
const retry = status.querySelector('button');
let loading = false;
let refreshTimer;
let opener;

function filter(select) {
    const mode = select.value;
    const grid = content.querySelector('[data-cards]');
    const cards = [...grid.children];
    const recent = (a,b) => b.recent.localeCompare(a.recent);
    const rarity = d => d.rare ? Number(d.rare) : Infinity;
    cards.sort(({ dataset:a }, { dataset:b }) =>
        (mode === 'rare' && rarity(a)-rarity(b)) || (mode === 'recent' && recent(a,b)) ||
        b.fresh-a.fresh || (a.fresh==='1' && recent(a,b)) || b.progress-a.progress ||
        b.rank-a.rank || a.cardOpen.localeCompare(b.cardOpen));
    for (const card of cards) {
        const d = card.dataset;
        const available = d.available === '1';
        const visible = {
            all: true,
            won: Number(d.rank) > 0,
            locked: available && d.locked === '1',
            complete: d.recurring === '1' ? d.completed === '1' : d.historicalCompleted === '1',
            progress: available && d.started === '1',
            unavailable: !available,
            rare: Number.isFinite(rarity(d)),
            recent: !!d.recent
        };
        card.hidden = !visible[mode];
        grid.append(card);
    }
    const empty = content.querySelector('[data-no-results]');
    empty.hidden = cards.some(c => !c.hidden);
    empty.textContent = empty.hidden ? '' : select.selectedOptions[0].dataset.empty;
}

function details(button) {
    const modal = document.getElementById('medal-'+button.dataset.cardOpen);
    opener = button;
    modal.showModal();
    modal.scrollTop = 0;
    modal.onclose = () => opener?.focus();
}

function deepLink() {
    const key = location.hash.match(/^#achievement-(\w+)_(bronze|silver|gold)$/)?.[1];
    if (!key) return;
    hub.open = true;
    const button = [...content.querySelectorAll('[data-card-open]')].find(el => el.dataset.cardOpen === key);
    if (button) details(button);
}

function scheduleRefresh(seconds) {
    clearTimeout(refreshTimer);
    if (hub.open) refreshTimer = setTimeout(() => {
        if (content.querySelector('dialog[open], [data-pref]:focus') || document.hidden) scheduleRefresh(30);
        else load();
    }, seconds*1000);
}

async function load() {
    if (!hub.open || loading) return;
    loading = true;
    retry.hidden = true;
    content.setAttribute('aria-busy', 'true');
    try {
        const response = await fetch(hub.dataset.url);
        const data = await response.json();
        if (!response.ok || !data.html) throw new Error();
        // A seleção ou as preferências podem mudar durante a requisição.
        const previous = content.querySelector('[data-filter]')?.value;
        const focus = document.activeElement;
        const prefs = content.querySelector('[data-preferences]');
        if (content.querySelector('dialog[open], [data-save-prefs]:disabled')) {
            scheduleRefresh(30);
            return;
        }
        const draft = new Map([...content.querySelectorAll('[data-pref]')]
            .filter(el => el.checked !== el.defaultChecked).map(el => [el.dataset.pref, el.checked]));
        // Fragmento Jinja autenticado do próprio painel, com autoescape.
        content.innerHTML = data.html;
        renderAchievementIcons(content);
        const next = content.querySelector('[data-preferences]');
        if (prefs && next) {
            next.open = prefs.open;
            for (const el of next.querySelectorAll('[data-pref]')) {
                if (draft.has(el.dataset.pref)) el.checked = draft.get(el.dataset.pref);
            }
        }
        const select = content.querySelector('[data-filter]');
        const preferred = previous ?? history.state?.achievementFilter;
        if ([...select.options].some(o => o.value === preferred)) select.value = preferred;
        select.onchange = () => {
            filter(select);
            history.replaceState({...history.state, achievementFilter: select.value}, '');
        };
        filter(select);
        status.hidden = true;
        scheduleRefresh(Number(content.querySelector('[data-cards]').dataset.refreshSeconds));
        if (focus?.matches('[data-refresh-medals], [data-filter]')) {
            (focus.hasAttribute('data-filter') ? select : content.querySelector('[data-refresh-medals]'))
                .focus({preventScroll:true});
        }
        if (!previous) deepLink();
    } catch {
        status.hidden = false;
        status.querySelector('span').textContent = hub.dataset.error;
        retry.hidden = false;
    } finally {
        loading = false;
        content.removeAttribute('aria-busy');
    }
}

content.addEventListener('click', async event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-refresh-medals')) return load();
    if (button.hasAttribute('data-close')) button.closest('dialog').close();
    if (button.dataset.cardOpen) details(button);
    if (button.dataset.occurrences) {
        const entries = button.parentElement.querySelector('[data-entries]');
        button.disabled = true;
        const page = Number(button.dataset.page || 0);
        try {
            const response = await fetch(button.dataset.occurrences+'&page='+page);
            const data = await response.json();
            if (!response.ok || !data.html) throw new Error();
            entries.insertAdjacentHTML('beforeend', data.html);
            renderAchievementIcons(entries);
            const first = entries.children[page*10];
            button.dataset.page = String(page+1);
            button.textContent = button.dataset.moreLabel;
            button.hidden = !data.more;
            first?.focus({preventScroll:true});
            first?.scrollIntoView({block:'center',behavior:'instant'});
        } catch { button.textContent = hub.dataset.error; }
        finally { button.disabled = false; }
    }
    if (button.hasAttribute('data-save-prefs')) {
        button.disabled = true;
        const prefs = Object.fromEntries([...content.querySelectorAll('[data-pref]')].map(el=>[el.dataset.pref,el.checked]));
        const msg = content.querySelector('[data-pref-status]');
        try {
            const response = await fetch(hub.dataset.prefs, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(prefs)});
            if (!response.ok || !(await response.json()).preferences) throw new Error();
            for (const el of content.querySelectorAll('[data-pref]')) el.defaultChecked = prefs[el.dataset.pref];
            msg.textContent = hub.dataset.saved;
        } catch { msg.textContent = hub.dataset.failed; }
        finally { button.disabled = false; }
    }
});
hub.addEventListener('toggle', () => hub.open ? load() : clearTimeout(refreshTimer));
window.addEventListener('hashchange', deepLink);
retry.onclick = load;
deepLink();
