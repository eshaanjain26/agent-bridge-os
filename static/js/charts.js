// Hand-drawn SVG: horizontal bars, limit meters, the mesh graph and flowcharts.
import { el, sv, number, count, slug, empty } from './core.js';

const percent = (value, max) => max > 0 ? Math.min(100, (value / max) * 100) : 0;

// One track, one fill. Width is an SVG attribute because inline styles are blocked.
function track(value, max, tone) {
  const width = percent(value, max);
  return sv('svg', { class: 'track', viewBox: '0 0 100 8', preserveAspectRatio: 'none', 'aria-hidden': 'true' },
    sv('rect', { class: 'track-bg', width: 100, height: 8 }),
    width ? sv('rect', { class: 'track-fill ' + (tone || ''), width: Math.max(width, 1), height: 8 }) : null);
}

// items: [{label, value, note}]. Single hue, every bar labelled with its value.
export function bars(items, unit) {
  if (!items.length) return empty('No data yet.');
  const max = Math.max(1, ...items.map((i) => i.value));
  return el('ul', { class: 'bars' }, items.map((i) => el('li', { title: i.note || null },
    el('span', { class: 'bar-label' }, i.label),
    track(i.value, max),
    el('span', { class: 'bar-value' }, count(i.value, unit)))));
}

// Used / limit. A limit of 0 means none, so no track is drawn.
export function meter(used, limit) {
  const ratio = percent(used, limit);
  const tone = ratio >= 100 ? 'full' : ratio >= 80 ? 'near' : '';
  return el('div', { class: 'meter' },
    el('span', {}, number(used) + ' / ' + (limit ? number(limit) : 'no limit') +
      (ratio >= 100 ? ' (at limit)' : ratio >= 80 ? ' (near limit)' : '')),
    limit ? track(used, limit, tone) : null);
}

// Orchestrator in the middle, agents on an ellipse, failovers as dashed curves.
export function meshGraph(data, selected, pick) {
  const W = 760, H = 500, cx = W / 2, cy = H / 2 - 10;
  const at = {};
  data.nodes.forEach((n, i) => {
    const angle = (i / data.nodes.length) * 2 * Math.PI - Math.PI / 2;
    at[n.id] = [cx + 290 * Math.cos(angle), cy + 185 * Math.sin(angle)];
  });
  const svg = sv('svg', { class: 'mesh', viewBox: '0 0 ' + W + ' ' + H, role: 'group',
    'aria-label': 'Agent mesh. Select an agent for detail.' });
  for (const n of data.nodes) {
    svg.append(sv('line', { class: 'edge' + (n.status === 'busy' ? ' live' : ''),
      x1: cx, y1: cy, x2: at[n.id][0], y2: at[n.id][1] }));
  }
  for (const f of data.failovers) {
    const a = at[f.from], b = at[f.to];
    if (!a || !b) continue;
    // Bend toward the centre so the curve does not hide under the spokes.
    const bend = [(a[0] + b[0]) / 4 + cx / 2, (a[1] + b[1]) / 4 + cy / 2 + 60];
    svg.append(sv('path', { class: 'edge over', d: 'M' + a + ' Q' + bend + ' ' + b },
      sv('title', {}, 'Failover ' + f.from + ' to ' + f.to + (f.demo ? ' (demo)' : ''))));
  }
  svg.append(sv('g', { class: 'hub' },
    sv('rect', { x: cx - 64, y: cy - 22, width: 128, height: 44, rx: 22 }),
    sv('text', { x: cx, y: cy + 4, 'text-anchor': 'middle' }, 'Orchestrator')));
  for (const n of data.nodes) {
    const [x, y] = at[n.id];
    svg.append(sv('g', {
      class: 'node ' + slug(n.status) + (n.id === selected ? ' selected' : ''),
      id: 'node-' + n.id, tabindex: 0, role: 'button', 'aria-pressed': String(n.id === selected),
      'aria-label': n.name + ', ' + n.status, onclick: () => pick(n.id),
      onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(n.id); } } },
      sv('circle', { cx: x, cy: y, r: 38 }),
      sv('text', { x, y: y + 4, 'text-anchor': 'middle' }, n.name),
      sv('text', { class: 'sub', x, y: y + 54, 'text-anchor': 'middle' }, n.status)));
  }
  return svg;
}

// Small layered renderer for the simple "flowchart TD" subset used in docs/diagrams.
export function drawFlow(source, title) {
  const nodes = new Map(), edges = [];
  const add = (text) => {
    const m = text.trim().match(/^(\w+)(?:\[(.*)\])?$/);
    if (!m) return null;
    const node = nodes.get(m[1]) || { id: m[1], label: m[1], level: 0 };
    if (m[2]) node.label = m[2].replace(/"/g, '');
    nodes.set(m[1], node);
    return node;
  };
  for (const line of source.trim().split('\n').slice(1)) {
    const m = line.trim().match(/^(.+?)\s*-->(?:\|(.*?)\|)?\s*(.+)$/);
    if (!m) continue;
    const a = add(m[1]), b = add(m[3]);
    if (a && b) edges.push({ a, b, label: m[2] || '' });
  }
  if (!nodes.size) return empty('This diagram could not be drawn.', 'Only simple flowchart TD files are supported.');
  // Forward edges are those that do not close a cycle (depth-first search).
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
  const W = Math.max(720, widest * 230), H = levels.length * 96;
  levels.forEach((row, i) => row.forEach((n, j) => {
    n.x = (W / (row.length + 1)) * (j + 1); n.y = 34 + i * 96;
    n.w = Math.max(96, n.label.length * 7 + 24);
  }));
  const svg = sv('svg', { class: 'flow', viewBox: '0 0 ' + W + ' ' + H, width: W, height: H,
    role: 'img', 'aria-label': title + '. ' + edges.map((e) => e.a.label + ' to ' + e.b.label).join(', ') });
  const labels = [];
  let lane = 0;
  for (const e of edges) {
    const back = e.b.y <= e.a.y;
    let d, tip, at;
    if (back || e.b.level - e.a.level > 1) {
      // Loops and level-skipping edges run down the right side, clear of the boxes in between.
      const top = Math.min(e.a.y, e.b.y), bottom = Math.max(e.a.y, e.b.y);
      const rail = Math.max(...[...nodes.values()].filter((n) => n.y >= top && n.y <= bottom)
        .map((n) => n.x + n.w / 2)) + 60 + 34 * (lane++ % 3);
      const from = [e.a.x + e.a.w / 2, e.a.y];
      tip = [e.b.x + e.b.w / 2, e.b.y];
      d = 'M' + from + ' C' + [rail, e.a.y] + ' ' + [rail, e.b.y] + ' ' + tip;
      at = [(from[0] + tip[0]) / 8 + rail * 0.75, (e.a.y + e.b.y) / 2];
    } else {
      tip = [e.b.x, e.b.y - 20];
      d = 'M' + [e.a.x, e.a.y + 20] + ' L' + tip;
      at = [(e.a.x + e.b.x) / 2, (e.a.y + e.b.y) / 2];
    }
    svg.append(sv('path', { class: 'edge' + (back ? ' back' : ''), d }),
      sv('circle', { class: 'tip', cx: tip[0], cy: tip[1], r: 3.5 }));
    if (e.label) labels.push(sv('text', { class: 'edge-label', 'text-anchor': 'middle', x: at[0], y: at[1] + 4 }, e.label));
  }
  svg.append(...labels);
  nodes.forEach((n) => {
    svg.append(sv('g', { class: 'box' }, sv('rect', { x: n.x - n.w / 2, y: n.y - 20, width: n.w, height: 40, rx: 10 }),
      sv('text', { x: n.x, y: n.y + 4, 'text-anchor': 'middle' }, n.label)));
  });
  return svg;
}
