'use strict';
const main = document.getElementById('main');
const SVG = 'http://www.w3.org/2000/svg';
let step = 0;
let selected = null;

// Text is always set with textContent, so stored data is never parsed as HTML.
function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  fill(node, attrs, kids);
  return node;
}
function sv(tag, attrs, ...kids) {
  const node = document.createElementNS(SVG, tag);
  fill(node, attrs, kids);
  return node;
}
function fill(node, attrs, kids) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v !== false && v != null) node.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: 'POST', body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-ABOS': '1' } };
  const reply = await fetch(path, options);
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error || reply.status);
  return data;
}
function notice(text, bad) {
  const box = document.getElementById('notice');
  box.textContent = text;
  box.className = bad ? 'bad' : '';
  box.hidden = !text;
}
function act(fn) {
  return async (event) => {
    if (event) event.preventDefault();
    try { notice(''); await fn(); } catch (e) { notice(e.message, true); }
  };
}
const when = (ts) => ts ? new Date(ts * 1000).toLocaleString() : '';
const pill = (text) => el('span', { class: 'pill ' + String(text).replace(/ /g, '-') }, String(text));
const card = (title, value, note) => el('div', { class: 'card' },
  el('div', { class: 'mute' }, title), el('div', { class: 'big' }, String(value)),
  note ? el('div', { class: 'mute' }, note) : null);
function table(headers, rows, empty) {
  if (!rows.length) return el('p', { class: 'mute' }, empty || 'Nothing yet.');
  return el('div', { class: 'scroll' }, el('table', {},
    el('thead', {}, el('tr', {}, headers.map((h) => el('th', {}, h)))),
    el('tbody', {}, rows.map((r) => el('tr', {}, r.map((c) => el('td', {}, c)))))));
}
const heading = (title, sub) => [el('h1', {}, title), el('p', { class: 'mute' }, sub)];

async function overview() {
  const [h, agents] = await Promise.all([api('/api/health'), api('/api/agents')]);
  return [
    heading('Overview', 'One local control plane for your agents.'),
    el('div', { class: 'grid' },
      card('Enabled agents', h.agents.enabled + ' / ' + h.agents.total, h.agents.ready + ' ready'),
      card('Queued', h.tasks.queued), card('Running', h.tasks.leased),
      card('Done', h.tasks.done, h.tasks.failed + ' failed'),
      card('Audit log', h.audit_intact ? 'intact' : 'altered')),
    el('h2', {}, 'Get started'),
    el('div', { class: 'grid' },
      [['/setup', 'Setup wizard', 'Detect CLIs, sign in, add keys, switch agents on.'],
       ['/mesh', 'Mesh view', 'See who is busy and where work fails over.'],
       ['/dashboard', 'Observability', 'Tasks, usage, limits, traces and audit log.'],
       ['/diagrams', 'Diagrams', 'How the pieces fit.']].map(([href, title, text]) =>
        el('a', { class: 'card', href }, el('strong', {}, title), el('div', { class: 'mute' }, text)))),
    el('h2', {}, 'Agents'),
    table(['Agent', 'Vendor', 'Status', 'CLI', 'Key'], agents.map((a) => [
      a.name, a.vendor, pill(a.status), a.cli_found ? 'found' : 'not found', a.key_set ? 'stored' : 'none']))];
}

function keyPanel(a) {
  const input = el('input', { type: 'password', placeholder: a.key_set ? 'New key' : 'API key',
    autocomplete: 'off', size: 40 });
  const send = (path, body) => act(async () => {
    const r = await api('/api/agents/' + a.id + path, body);
    input.value = '';
    await render();
    notice(r.deleted ? 'Key removed.' : (r.saved === false ? 'Not saved. ' : r.saved ? 'Saved. ' : '') +
      (r.detail || ''), r.saved === false || r.check === 'invalid');
  });
  const value = () => ({ key: input.value });
  return el('div', {},
    el('p', {}, a.key_set ? 'Stored: ' + a.key_masked + ' (updated ' + when(a.key_updated) + ')'
      : 'No key stored. A key is optional if the CLI is signed in.'),
    el('div', { class: 'row' }, input,
      a.key_set
        ? el('button', { class: 'primary', onclick: (e) => send('/key/rotate', value())(e) }, 'Test and rotate')
        : [el('button', { class: 'primary', onclick: (e) => send('/key', { key: input.value, live: a.can_validate })(e) },
            a.can_validate ? 'Test and save' : 'Save'),
           a.can_validate ? el('button', { onclick: (e) => send('/key', value())(e) }, 'Save without testing') : null]),
    a.key_set ? el('div', { class: 'row' },
      a.can_validate ? el('button', { onclick: send('/key/validate', {}) }, 'Test stored key') : null,
      el('button', { onclick: (e) => { if (confirm('Delete the stored key for ' + a.name + '?')) send('/key/delete', {})(e); } },
        'Delete key'),
      el('button', { onclick: (e) => { if (confirm('Replace the key without a passing test?'))
        send('/key/rotate', { key: input.value, force: true })(e); } }, 'Force replace')) : null,
    el('p', { class: 'mute' }, a.can_validate
      ? 'Testing sends the key to ' + a.vendor + ' only. Keys stay on this machine.'
      : 'No live test exists for this agent, so only the format is checked. Rotation needs Force replace.'));
}

async function setup() {
  const agents = await api('/api/agents');
  const a = agents[step];
  const toggle = el('input', { type: 'checkbox', checked: a.enabled,
    onchange: act(async () => { await api('/api/agents/' + a.id, { enabled: toggle.checked }); await render(); }) });
  const model = el('input', { value: a.model, placeholder: 'optional model name' });
  const fallbacks = el('input', { value: a.fallbacks.join(', '), placeholder: 'e.g. claude, openrouter' });
  const limits = {};
  const limitFields = Object.entries(a.limits).map(([name, v]) => {
    limits[name] = el('input', { type: 'number', min: name === 'daily_token_budget' ? 0 : 1, value: v });
    return el('label', {}, name.replace(/_/g, ' ') + (name === 'daily_token_budget' ? ' (0 = none)' : ''),
      el('br'), limits[name]);
  });
  const save = act(async () => {
    await api('/api/agents/' + a.id, {
      model: model.value, fallbacks: fallbacks.value.split(',').map((s) => s.trim()).filter(Boolean),
      limits: Object.fromEntries(Object.entries(limits).map(([k, i]) => [k, Number(i.value)])) });
    await render();
    notice('Saved.');
  });
  const go = (n) => () => { step = n; notice(''); render(); };
  return [
    heading('Setup wizard', 'Work through each agent. Skip any you do not use.'),
    el('div', { class: 'steps' }, agents.map((x, i) =>
      el('button', { class: i === step ? 'on' : '', onclick: go(i) }, (x.enabled && x.ready ? '\u2713 ' : '') + x.name))),
    el('div', { class: 'card' },
      el('h2', {}, a.name + ' (' + a.vendor + ') '), pill(a.status),
      el('h2', {}, '1. Detect'),
      el('p', {}, a.cli_found ? 'CLI found at ' + a.cli_path + '. Sign-in is not verified from here.'
        : 'CLI not found on this machine.'),
      el('h2', {}, '2. Install and sign in'),
      el('ul', {}, a.install.concat(a.signin).map((s) => el('li', {}, s))),
      a.docs ? el('p', {}, el('a', { href: a.docs, target: '_blank', rel: 'noreferrer' }, 'Vendor docs')) : null,
      el('h2', {}, '3. API key'), keyPanel(a),
      el('h2', {}, '4. Enable and set limits'),
      el('div', { class: 'row' }, toggle, 'Enabled'),
      el('label', {}, 'Model', el('br'), model),
      el('label', {}, 'Fallback agents, in order', el('br'), fallbacks),
      el('div', { class: 'row' }, limitFields),
      el('div', { class: 'row' }, el('button', { class: 'primary', onclick: save }, 'Save settings'))),
    el('div', { class: 'row' },
      el('button', { onclick: go(Math.max(0, step - 1)), disabled: step === 0 }, 'Back'),
      el('button', { onclick: go(Math.min(agents.length - 1, step + 1)), disabled: step === agents.length - 1 }, 'Next'))];
}

async function mesh() {
  const m = await api('/api/mesh');
  const W = 760, H = 520, cx = W / 2, cy = H / 2;
  const pos = {};
  m.nodes.forEach((n, i) => {
    const angle = (i / m.nodes.length) * 2 * Math.PI - Math.PI / 2;
    pos[n.id] = [cx + 300 * Math.cos(angle), cy + 195 * Math.sin(angle)];
  });
  const svg = sv('svg', { viewBox: '0 0 ' + W + ' ' + H, width: W, role: 'img', 'aria-label': 'Agent mesh' });
  m.nodes.forEach((n) => svg.append(sv('line', { class: 'edge' + (n.status === 'busy' ? ' live' : ''),
    x1: cx, y1: cy, x2: pos[n.id][0], y2: pos[n.id][1] })));
  m.failovers.forEach((f) => {
    const a = pos[f.from], b = pos[f.to];
    if (a && b) svg.append(sv('path', { class: 'edge over', d: 'M' + a + ' Q' + [cx, cy + 90] + ' ' + b },
      sv('title', {}, 'Failover ' + f.from + ' to ' + f.to + (f.demo ? ' (demo)' : ''))));
  });
  svg.append(sv('g', { class: 'node' }, sv('rect', { x: cx - 62, y: cy - 22, width: 124, height: 44, rx: 10 }),
    sv('text', { x: cx, y: cy + 4, 'text-anchor': 'middle' }, 'Orchestrator')));
  m.nodes.forEach((n) => {
    const [x, y] = pos[n.id];
    const pick = () => { selected = n.id; render(); };
    svg.append(sv('g', { class: 'node ' + n.status.replace(/ /g, '-'), tabindex: 0, onclick: pick,
      onkeydown: (e) => { if (e.key === 'Enter') pick(); } },
      sv('circle', { cx: x, cy: y, r: 36 }),
      sv('text', { x, y: y + 2, 'text-anchor': 'middle' }, n.name),
      sv('text', { x, y: y + 52, 'text-anchor': 'middle' }, n.status)));
  });
  const n = m.nodes.find((x) => x.id === selected);
  return [
    heading('Mesh', 'Solid orange = running. Dashed red = a failover. Click an agent for detail.'),
    svg,
    n ? el('div', { class: 'card' }, el('strong', {}, n.name), ' ', pill(n.status),
      el('p', {}, 'Fallbacks: ' + (n.fallbacks.join(', ') || 'none')),
      el('p', {}, 'Active tasks: ' + (n.active_tasks.join(', ') || 'none'))) : null,
    el('div', { class: 'row' },
      el('button', { class: 'primary', onclick: act(async () => { await api('/api/demo', {}); await render(); }) },
        'Run failover demo'),
      el('button', { onclick: act(async () => { await api('/api/demo/clear', {}); await render(); }) },
        'Clear demo data')),
    el('h2', {}, 'Recent failovers'),
    table(['Time', 'From', 'To', 'Task', ''], m.failovers.map((f) =>
      [when(f.ts), f.from, f.to, f.task, f.demo ? pill('demo') : '']))];
}

async function dashboard() {
  const [m, agents, tasks, audit, ext] = await Promise.all(['/api/metrics', '/api/agents', '/api/tasks',
    '/api/audit', '/api/external'].map((p) => api(p)));
  const title = el('input', { placeholder: 'Task title', size: 36 });
  const who = el('select', {}, agents.map((a) => el('option', { value: a.id }, a.name)));
  const add = act(async () => { await api('/api/tasks', { title: title.value, agent: who.value }); await render(); });
  const trace = (t) => el('details', { 'data-id': t.id }, el('summary', {}, t.id),
    el('div', { class: 'mute' }, 'trace ' + t.trace),
    el('ol', {}, t.events.map((e) => el('li', {},
      when(e.ts) + ' ' + e.kind + ' ' + e.agent + (e.detail ? ' (' + e.detail + ')' : '') + ' [' + e.span + ']'))));
  const folder = el('input', { placeholder: 'Folder of job .json files', size: 48 });
  return [
    heading('Observability', 'Live view, refreshed every 5 seconds. Demo tasks are left out of totals.'),
    el('div', { class: 'grid' },
      card('Open tasks', m.open_tasks),
      card('Measured tokens', m.usage.measured.tokens, m.usage.measured.tasks + ' tasks'),
      card('Estimated tokens', m.usage.estimate.tokens, m.usage.estimate.tasks + ' tasks, characters / 4'),
      card('Usage unavailable', m.usage.unavailable.tasks, 'tasks with no usage data'),
      card('Errors / timeouts', m.events.error + ' / ' + m.events.timeout,
        m.events.retry + ' retries, ' + m.events.failover + ' failovers, ' + m.events.failed + ' failed')),
    el('h2', {}, 'New task'),
    el('form', { class: 'row', onsubmit: add }, title, who, el('button', { class: 'primary' }, 'Queue task')),
    el('h2', {}, 'Tasks and traceability'),
    table(['Task and trace', 'Title', 'Agent', 'Status', 'Attempts', 'Usage'], tasks.map((t) => [
      trace(t), el('span', {}, t.title + ' ', t.demo ? pill('demo') : null),
      t.requested_agent === t.agent ? t.agent : t.requested_agent + ' \u2192 ' + t.agent,
      pill(t.status), t.attempts + ' / ' + t.max_attempts,
      el('span', {}, pill(t.usage.source), t.usage.input_tokens != null
        ? ' ' + (t.usage.input_tokens + t.usage.output_tokens) : '')])),
    el('h2', {}, 'Model and vendor split'),
    table(['Vendor', 'Model', 'Tasks', 'Tokens'], m.split.map((r) => [r.vendor, r.model, r.tasks, r.tokens])),
    el('h2', {}, 'Limits and live status'),
    table(['Agent', 'Status', 'Running / max', 'Tokens today / budget', 'Lease s', 'Vendor quota'],
      agents.map((a) => [a.name, pill(a.status), a.active_tasks.length + ' / ' + a.limits.max_concurrent,
        a.tokens_today + ' / ' + (a.limits.daily_token_budget || 'none'), a.limits.lease_seconds, 'unavailable'])),
    el('h2', {}, 'Recent errors, timeouts and retries'),
    table(['Time', 'Kind', 'Agent', 'Task', 'Detail'], m.recent_events.map((e) =>
      [when(e.ts), e.kind, e.agent, e.task + (e.demo ? ' (demo)' : ''), e.detail])),
    el('h2', {}, 'Audit log '), pill(audit.intact ? 'valid' : 'invalid'),
    table(['Time', 'Action', 'Agent', 'Task', 'Result'], audit.rows.slice(0, 30).map((r) =>
      [when(r.ts), r.action, r.agent || '', r.task || '', r.result || ''])),
    el('h2', {}, 'External bridge (read only)'),
    el('form', { class: 'row', onsubmit: act(async () => {
      await api('/api/settings', { bridge_jobs_dir: folder.value }); await render(); }) },
      folder, el('button', {}, 'Set folder (blank turns off)')),
    ext.configured ? table(['Id', 'Agent', 'Kind', 'Status', 'Modified'], ext.jobs.map((j) =>
      [j.id, j.agent, j.kind, j.status, when(j.modified)]), ext.error || 'No readable jobs.')
      : el('p', { class: 'mute' }, 'Off. Only id, agent, kind and status are ever read.')];
}

// Small layered renderer for the simple "flowchart" subset used in docs/diagrams.
function drawFlow(source) {
  const lines = source.trim().split('\n').slice(1);
  const nodes = new Map(), edges = [];
  const add = (text) => {
    const m = text.trim().match(/^(\w+)(?:\[(.*)\])?$/);
    if (!m) return null;
    const node = nodes.get(m[1]) || { id: m[1], label: m[1], level: 0 };
    if (m[2]) node.label = m[2].replace(/"/g, '');
    nodes.set(m[1], node);
    return node;
  };
  for (const line of lines) {
    const m = line.trim().match(/^(.+?)\s*-->(?:\|(.*?)\|)?\s*(.+)$/);
    if (!m) continue;
    const a = add(m[1]), b = add(m[3]);
    if (a && b) edges.push({ a, b, label: m[2] || '' });
  }
  // forward edges are those that do not close a cycle (depth-first search)
  const state = new Map(), forward = [];
  const visit = (n) => {
    state.set(n, 1);
    for (const e of edges.filter((x) => x.a === n)) {
      if (state.get(e.b) === 1) continue;
      forward.push(e);
      if (!state.get(e.b)) visit(e.b);
    }
    state.set(n, 2);
  };
  nodes.forEach((n) => { if (!state.get(n)) visit(n); });
  for (let i = 0; i < nodes.size; i++) for (const e of forward) e.b.level = Math.max(e.b.level, e.a.level + 1);
  const levels = [];
  nodes.forEach((n) => (levels[n.level] = levels[n.level] || []).push(n));
  const widest = Math.max(...levels.filter(Boolean).map((l) => l.length));
  const W = Math.max(680, widest * 210), H = levels.length * 92 + 10;
  levels.forEach((row, i) => row.forEach((n, j) => {
    n.x = (W / (row.length + 1)) * (j + 1); n.y = 36 + i * 92;
  }));
  const svg = sv('svg', { viewBox: '0 0 ' + W + ' ' + H, width: W });
  for (const e of edges) {
    const back = e.b.y <= e.a.y;
    const mx = (e.a.x + e.b.x) / 2 + (back ? 120 : 0), my = (e.a.y + e.b.y) / 2;
    svg.append(sv('path', { class: 'edge' + (back ? ' over' : ''),
      d: 'M' + e.a.x + ',' + (e.a.y + (back ? 0 : 20)) + ' Q' + mx + ',' + my + ' ' + e.b.x + ',' + (e.b.y - (back ? 0 : 20)) }),
      sv('circle', { cx: e.b.x, cy: e.b.y - (back ? 0 : 22), r: 3, fill: '#5d6778' }));
    if (e.label) svg.append(sv('text', { x: (e.a.x + e.b.x) / 2 + (back ? 62 : 6), y: my, class: 'mute' }, e.label));
  }
  nodes.forEach((n) => {
    const w = Math.max(90, n.label.length * 6.6 + 20);
    svg.append(sv('g', { class: 'node' }, sv('rect', { x: n.x - w / 2, y: n.y - 20, width: w, height: 40, rx: 8 }),
      sv('text', { x: n.x, y: n.y + 4, 'text-anchor': 'middle' }, n.label)));
  });
  return svg;
}

async function diagrams() {
  const list = await api('/api/diagrams');
  return [heading('Diagrams', 'Drawn locally from the Mermaid files in docs/diagrams.'),
    list.map((d) => [el('h2', {}, d.title), el('div', { class: 'scroll' }, drawFlow(d.source)),
      el('details', {}, el('summary', {}, 'Mermaid source'), el('pre', {}, d.source))])];
}

const pages = { '/': overview, '/setup': setup, '/mesh': mesh, '/dashboard': dashboard, '/diagrams': diagrams };

async function render() {
  const open = [...main.querySelectorAll('details[data-id][open]')].map((d) => d.dataset.id);
  const page = pages[location.pathname] || overview;
  try {
    const parts = await page();
    main.replaceChildren(...parts.flat(3).filter(Boolean));
    open.forEach((id) => { const d = main.querySelector('details[data-id="' + id + '"]'); if (d) d.open = true; });
    const h = await api('/api/health');
    const badge = document.getElementById('health');
    badge.textContent = h.status;
    badge.className = 'pill ' + h.status;
  } catch (e) { notice(e.message, true); }
}

document.querySelectorAll('nav a').forEach((a) =>
  a.classList.toggle('on', a.getAttribute('href') === location.pathname));
render();
// Live refresh, paused while the user is typing.
setInterval(() => {
  const typing = document.activeElement && /INPUT|SELECT/.test(document.activeElement.tagName);
  const dirty = [...main.querySelectorAll('input:not([type=checkbox])')].some((i) => i.value !== i.defaultValue);
  if (['/', '/mesh', '/dashboard'].includes(location.pathname) && !typing && !dirty) render();
}, 5000);
