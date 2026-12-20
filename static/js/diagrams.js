// Diagrams page: draws the Mermaid files in docs/diagrams locally, no CDN.
import { api, el, header, empty, slug } from './core.js';
import { drawFlow } from './charts.js';

export async function diagrams() {
  const list = await api('/api/diagrams');
  return [
    header('Diagrams', 'Drawn locally from the Mermaid files in docs/diagrams.'),
    list.length ? el('nav', { class: 'chips', 'aria-label': 'Jump to diagram' },
      list.map((d) => el('a', { class: 'button', href: '#' + slug(d.title) }, d.title)))
      : empty('No diagrams found', 'Add .mmd files to docs/diagrams.'),
    list.map((d) => el('section', { class: 'card', id: slug(d.title) },
      el('h2', {}, d.title),
      el('div', { class: 'scroll', tabindex: 0, role: 'region', 'aria-label': d.title }, drawFlow(d.source, d.title)),
      el('details', { 'data-id': slug(d.title) }, el('summary', {}, 'Mermaid source'), el('pre', {}, d.source))))];
}
