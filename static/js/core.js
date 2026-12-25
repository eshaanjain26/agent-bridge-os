// Shared building blocks: DOM helpers, API client, notices and small UI pieces.
// Text is always set as text nodes, so stored data is never parsed as HTML.
// The CSP blocks style="" attributes, so all styling lives in style.css.

const SVG = 'http://www.w3.org/2000/svg';

export function el(tag, attrs, ...kids) {
  return fill(document.createElement(tag), attrs, kids);
}
export function sv(tag, attrs, ...kids) {
  return fill(document.createElementNS(SVG, tag), attrs, kids);
}
function fill(node, attrs, kids) {
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) node.setAttribute(key, value === true ? '' : value);
  }
  for (const kid of kids.flat(3)) if (kid != null && kid !== false) node.append(kid);
  return node;
}

// The router registers how to redraw, so pages can ask for it without importing app.js.
let redraw = async () => {};
export const onRefresh = (fn) => { redraw = fn; };
export const refresh = () => redraw();

let asked = 0;
function askToken() {
  if (Date.now() - asked < 3000) return !!sessionStorage.getItem('abos-token');
  const token = window.prompt('Access token (ABOS_TOKEN)');
  asked = Date.now();
  if (token) sessionStorage.setItem('abos-token', token.trim());
  return !!token;
}

export async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-ABOS': '1' } };
  const send = () => {
    const token = sessionStorage.getItem('abos-token');
    if (token) options.headers = { ...options.headers, Authorization: 'Bearer ' + token };
    return fetch(path, options);
  };
  let reply, data;
  try {
    reply = await send();
    // only when the server was started with ABOS_TOKEN
    if (reply.status === 401 && askToken()) reply = await send();
    data = await reply.json();
  } catch (e) {
    throw new Error('Cannot reach the server. Check that server.py is still running.');
  }
  if (!reply.ok) throw new Error(data.error || 'Request failed (' + reply.status + ').');
  return data;
}

export function notice(text, bad) {
  const box = document.getElementById('notice');
  box.textContent = text;
  box.className = bad ? 'bad' : '';
  box.setAttribute('role', bad ? 'alert' : 'status');
  box.hidden = !text;
}

// Wrap an event handler: block double clicks, show errors in the notice bar.
export function act(fn) {
  return async (event) => {
    if (event) event.preventDefault();
    const button = event && event.submitter ? event.submitter : event && event.currentTarget;
    const lock = button && button.tagName === 'BUTTON';
    if (lock) button.disabled = true;
    try { notice(''); await fn(); } catch (e) { notice(e.message, true); }
    if (lock) button.disabled = false;
  };
}

export const when = (ts) => ts ? new Date(ts * 1000).toLocaleString() : '';
export const number = (n) => Number(n).toLocaleString();
// count(1, 'tasks') -> '1 task'. Pass the plural.
export const count = (n, plural) => number(n) + ' ' + (n === 1 ? plural.replace(/ies$/, 'y').replace(/s$/, '') : plural);
export const slug = (text) => String(text).toLowerCase().replace(/[^a-z0-9]+/g, '-');
export const pill = (text) => el('span', { class: 'pill ' + slug(text) }, String(text));

export const header = (title, sub, ...actions) => el('div', { class: 'page-head' },
  el('div', {}, el('h1', {}, title), el('p', { class: 'mute' }, sub)),
  actions.length ? el('div', { class: 'row' }, actions) : null);

export const panel = (title, ...kids) => el('section', { class: 'card' },
  title ? el('h2', {}, title) : null, kids);

export const stat = (title, value, note, tone) => el('div', { class: 'card stat ' + (tone || '') },
  el('div', { class: 'label' }, title), el('div', { class: 'big' }, String(value)),
  note ? el('div', { class: 'mute small' }, note) : null);

export const empty = (title, hint, action) => el('div', { class: 'empty' },
  el('strong', {}, title), hint ? el('p', { class: 'mute' }, hint) : null, action || null);

export function table(caption, headers, rows, blank) {
  if (!rows.length) return blank || empty('Nothing yet.');
  return el('div', { class: 'scroll', tabindex: 0, role: 'region', 'aria-label': caption },
    el('table', {},
      el('caption', { class: 'sr-only' }, caption),
      el('thead', {}, el('tr', {}, headers.map((h) => el('th', { scope: 'col' }, h)))),
      el('tbody', {}, rows.map((r) => el('tr', {}, r.map((c) => el('td', {}, c)))))));
}
