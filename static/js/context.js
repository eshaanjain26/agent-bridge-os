// Context page: vault graph, search, note view and context pack preview.
import { api, act, el, sv, header, panel, table, empty, pill, refresh, count, number } from './core.js';

const view = { q: '', tag: '', type: '', selected: null, budget: 1500 };
const TYPES = ['task', 'agent', 'decision', 'artifact', 'lesson', 'checkpoint', 'note'];
const W = 800;
const H = 520;

// Deterministic force layout: the same vault always draws the same way.
function layout(nodes, edges) {
  const points = nodes.map((n, i) => {
    const angle = i * 2.39996;
    const r = 18 * Math.sqrt(i + 1);
    return { x: W / 2 + r * Math.cos(angle), y: H / 2 + r * Math.sin(angle) };
  });
  const index = new Map(nodes.map((n, i) => [n.id, i]));
  const ideal = Math.sqrt((W * H) / Math.max(nodes.length, 1)) * 0.6;
  for (let step = 0; step < 120; step++) {
    const move = points.map((p) => ({ x: (W / 2 - p.x) * 0.02, y: (H / 2 - p.y) * 0.03 }));
    points.forEach((a, i) => points.forEach((b, j) => {
      if (i === j) return;
      const dx = a.x - b.x;
      const dy = a.y - b.y;
      const d2 = Math.max(dx * dx + dy * dy, 25);
      move[i].x += (dx * ideal * ideal) / d2 / 8;
      move[i].y += (dy * ideal * ideal) / d2 / 8;
    }));
    edges.forEach(([from, to]) => {
      const a = index.get(from);
      const b = index.get(to);
      const dx = points[b].x - points[a].x;
      const dy = points[b].y - points[a].y;
      const length = Math.max(Math.hypot(dx, dy), 1);
      const pull = (length - ideal) / length * 0.06;
      move[a].x += dx * pull; move[a].y += dy * pull;
      move[b].x -= dx * pull; move[b].y -= dy * pull;
    });
    const cap = 20 * (1 - step / 120) + 1;
    const limit = (v) => Math.max(-cap, Math.min(cap, v));
    points.forEach((p, i) => {
      // leave room at the edges for the centred labels
      p.x = Math.min(W - 90, Math.max(90, p.x + limit(move[i].x)));
      p.y = Math.min(H - 34, Math.max(20, p.y + limit(move[i].y)));
    });
  }
  return new Map(nodes.map((n, i) => [n.id, points[i]]));
}

const select = (id) => { view.selected = id; refresh(); };

function graph(data) {
  if (!data.nodes.length) return empty('The vault is empty', 'Create a task, or add a note through the API.');
  const at = layout(data.nodes, data.edges);
  const near = new Set(data.edges.filter((e) => e.includes(view.selected)).flat());
  const labels = data.nodes.length <= 30;
  return sv('svg', { class: 'vault', viewBox: `0 0 ${W} ${H}`, role: 'group', 'aria-label': 'Vault note graph' },
    data.edges.map(([a, b]) => sv('line', {
      class: 'link-line' + (a === view.selected || b === view.selected ? ' near' : ''),
      x1: at.get(a).x, y1: at.get(a).y, x2: at.get(b).x, y2: at.get(b).y })),
    data.nodes.map((n) => {
      const p = at.get(n.id);
      return sv('g', {
        class: `dot t-${n.type}` + (n.id === view.selected ? ' selected' : ''), tabindex: 0, role: 'button',
        id: 'dot-' + n.id, 'aria-label': `${n.type} ${n.title}`,
        onclick: () => select(n.id),
        onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); select(n.id); } } },
      sv('title', {}, `${n.type}: ${n.title}`),
      sv('circle', { cx: p.x, cy: p.y, r: 6 + Math.min(n.degree, 8) }),
      labels || n.id === view.selected || near.has(n.id)
        ? sv('text', { x: p.x, y: p.y + 24, 'text-anchor': 'middle' }, n.title.slice(0, 28)) : null);
    }));
}

const sourceItem = (s) => /^https?:\/\//.test(s)
  ? el('a', { href: s, target: '_blank', rel: 'noreferrer noopener' }, s) : el('code', {}, s);

const open = (id, text) => el('button', { type: 'button', class: 'as-link', onclick: () => select(id) }, text || id);

async function details(id) {
  const path = encodeURIComponent(id);
  const note = await api('/api/vault/note/' + path);
  const pack = note.type === 'task' ? await api(`/api/vault/pack/${path}?budget=${view.budget}`) : null;
  const budget = el('input', { id: 'budget', type: 'number', min: 200, max: 20000, step: 100, value: view.budget });
  return [
    panel(note.title, el('p', {}, pill(note.type), ' ', el('code', {}, note.path)),
      note.links.length ? el('p', {}, 'Links: ', note.links.map((l) => [open(l), ' '])) : null,
      note.sources.length ? el('ul', {}, note.sources.map((s) => el('li', {}, sourceItem(s)))) : null,
      el('pre', { class: 'wrap' }, note.body)),
    pack ? panel('Context pack preview',
      el('form', { class: 'row', onsubmit: act(async () => { view.budget = Number(budget.value) || 1500; await refresh(); }) },
        el('label', { for: 'budget' }, 'Token budget'), budget, el('button', { type: 'submit' }, 'Rebuild')),
      el('p', { class: 'mute small' }, `About ${number(pack.tokens_estimate)} of ${number(pack.budget)} tokens `
        + `(estimate, characters / 4). ${count(pack.included.length, 'notes')} included, ${pack.omitted.length} left out.`),
      table('Notes in this pack', ['Note', 'Why', 'Sources'],
        pack.included.map((n) => [open(n.id), n.why,
          n.sources.length ? el('span', {}, n.sources.map((s) => [sourceItem(s), ' '])) : 'none']),
        empty('No related notes', 'Only the brief is in this pack.')),
      el('pre', { class: 'wrap' }, pack.text)) : null,
  ];
}

export async function context() {
  const data = await api('/api/vault/graph');
  const searching = view.q || view.tag || view.type;
  const hits = searching
    ? await api('/api/vault/search?' + new URLSearchParams({ q: view.q, tag: view.tag, type: view.type })) : [];
  const q = el('input', { id: 'vault-q', value: view.q, placeholder: 'keywords', 'aria-label': 'Keywords' });
  const tag = el('input', { id: 'vault-tag', value: view.tag, placeholder: 'tag', 'aria-label': 'Tag' });
  const type = el('select', { id: 'vault-type', 'aria-label': 'Note type' },
    ['', ...TYPES].map((t) => el('option', { value: t, selected: t === view.type }, t || 'any type')));
  return [
    header('Context', 'The shared vault: what agents know, how notes connect, and what each task is given.'),
    data.secret_warnings.length ? el('div', { class: 'card alert', role: 'alert' },
      'These note files hold something that looks like a credential. It is hidden here, but edit the file: '
        + data.secret_warnings.join(', ')) : null,
    panel(null, el('form', { class: 'row', onsubmit: act(async () => {
      Object.assign(view, { q: q.value.trim(), tag: tag.value.trim(), type: type.value });
      await refresh();
    }) }, q, tag, type, el('button', { type: 'submit', class: 'primary' }, 'Search')),
    searching ? table('Search results', ['Note', 'Type', 'Excerpt', 'Sources'],
      hits.map((h) => [open(h.id, h.title), pill(h.type), h.excerpt,
        el('span', {}, h.sources.map((s) => [sourceItem(s), ' ']))]),
      empty('No matches')) : null),
    panel(`Graph (${data.nodes.length} of ${count(data.total, 'notes')})`, graph(data),
      el('p', { class: 'mute small' }, 'Colour shows the note type. Select a circle to read it; tasks also show their context pack.'),
      el('ul', { class: 'legend' }, TYPES.map((t) => el('li', {}, el('span', { class: 'key t-' + t, 'aria-hidden': 'true' }), t)))),
    view.selected ? await details(view.selected) : null,
  ];
}
