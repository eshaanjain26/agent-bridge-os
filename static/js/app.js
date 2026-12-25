// Entry point: picks the page for the URL, draws it, and refreshes live pages.
import { api, el, notice, onRefresh } from './core.js';
import { overview } from './overview.js';
import { setup } from './setup.js';
import { mesh } from './mesh.js';
import { dashboard } from './dashboard.js';
import { diagrams } from './diagrams.js';
import { context } from './context.js';
import { command } from './command.js';
import { chat } from './chat.js';
import { queue } from './queue.js';
import { team } from './team.js';
import { activity } from './activity.js';

const PAGES = { '/': overview, '/setup': setup, '/mesh': mesh, '/dashboard': dashboard, '/diagrams': diagrams,
  '/context': context, '/command': command, '/chat': chat, '/queue': queue, '/team': team, '/activity': activity };
const LIVE = ['/', '/mesh', '/dashboard', '/command', '/queue', '/activity'];
const main = document.getElementById('main');
let latest = 0; // only the newest render may touch the page

const skeleton = () => el('div', { class: 'skeleton', role: 'status' },
  el('span', { class: 'sr-only' }, 'Loading'), el('div'), el('div'), el('div'));

const failure = (message) => el('div', { class: 'card alert', role: 'alert' },
  el('h2', {}, 'This page could not load'), el('p', {}, message),
  el('button', { type: 'button', class: 'primary', onclick: () => { main.replaceChildren(skeleton()); render(); } },
    'Try again'));

// True when the person has typed or picked something that a redraw would throw away.
function unsaved() {
  return [...main.querySelectorAll('input:not([type=checkbox]), textarea')].some((i) => i.value !== i.defaultValue) ||
    [...main.querySelectorAll('select')].some((s) => s.selectedIndex > 0);
}

async function health() {
  const badge = document.getElementById('health');
  let status = 'offline';
  try { status = (await api('/api/health')).status; } catch (e) { /* shown as offline */ }
  badge.textContent = status;
  badge.className = 'pill ' + status;
}

// background = timer refresh: never discard input, never replace a page with an error.
async function render(background) {
  const ticket = ++latest;
  const page = PAGES[location.pathname] || overview;
  health();
  try {
    const parts = (await page()).flat(3).filter(Boolean);
    if (ticket !== latest || (background && unsaved())) return;
    // Keep open rows, keyboard focus and scroll position across the redraw.
    const open = [...main.querySelectorAll('details[data-id][open]')].map((d) => d.dataset.id);
    const focused = main.contains(document.activeElement) ? document.activeElement.id : '';
    const next = el('div', {}, parts);
    next.querySelectorAll('details[data-id]').forEach((d) => { d.open = open.includes(d.dataset.id); });
    const current = main.firstElementChild;
    if (current && current.isEqualNode(next)) return;
    const y = window.scrollY;
    main.replaceChildren(next);
    window.scrollTo(0, y);
    const target = focused && document.getElementById(focused);
    if (target) target.focus({ preventScroll: true });
  } catch (e) {
    if (ticket !== latest) return;
    if (background) notice(e.message, true);
    else main.replaceChildren(failure(e.message));
  }
}

onRefresh(() => render());
document.querySelectorAll('header nav a').forEach((a) => {
  if (a.getAttribute('href') === location.pathname) a.setAttribute('aria-current', 'page');
});
document.title = (document.querySelector('header nav a[aria-current]')?.textContent || 'Overview') + ' - Agent Bridge OS';
main.replaceChildren(skeleton());
render();
setInterval(() => {
  const active = document.activeElement;
  const typing = active && /^(INPUT|SELECT|TEXTAREA)$/.test(active.tagName);
  if (LIVE.includes(location.pathname) && !typing && !document.hidden && !unsaved()) render(true);
}, 5000);
