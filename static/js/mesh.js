// Mesh page: live graph, agent detail, failover history and the demo.
import { api, act, el, header, panel, table, empty, pill, refresh, when } from './core.js';
import { meshGraph } from './charts.js';

let selected = null;

export async function mesh() {
  const m = await api('/api/mesh');
  const node = m.nodes.find((x) => x.id === selected);
  const runDemo = () => el('button', { type: 'button', class: 'primary',
    onclick: act(async () => { await api('/api/demo', {}); await refresh(); }) }, 'Run failover demo');
  return [
    header('Mesh', 'Who is running, and where work moves when an agent drops.', runDemo(),
      el('button', { type: 'button',
        onclick: act(async () => { await api('/api/demo/clear', {}); await refresh(); }) }, 'Clear demo data')),
    el('div', { class: 'split' },
      el('section', { class: 'card' },
        meshGraph(m, selected, (id) => { selected = id; refresh(); }),
        el('ul', { class: 'legend' },
          [['k-idle', 'Idle'], ['k-busy', 'Busy (moving amber link)'], ['k-unset', 'Not set up'],
           ['k-off', 'Disabled'], ['k-over', 'Failover (dashed red)']].map(([cls, text]) =>
            el('li', {}, el('span', { class: 'key ' + cls, 'aria-hidden': 'true' }), text)))),
      el('aside', { class: 'card', 'aria-live': 'polite' }, node
        ? [el('h2', {}, node.name), el('p', { class: 'mute' }, node.vendor), pill(node.status),
           el('dl', {},
             el('dt', {}, 'Fallbacks'), el('dd', {}, node.fallbacks.join(', ') || 'none'),
             el('dt', {}, 'Active tasks'), el('dd', {}, node.active_tasks.join(', ') || 'none')),
           el('a', { class: 'button', href: '/setup?agent=' + node.id }, 'Configure')]
        : empty('No agent selected', 'Click a circle, or tab to it and press Enter.'))),
    panel('Recent failovers', table('Recent failovers', ['Time', 'From', 'To', 'Task', 'Kind'],
      m.failovers.map((f) => [when(f.ts), f.from, f.to, f.task, f.demo ? pill('demo') : 'real']),
      empty('No failovers yet', 'Run the demo to see a lease expire and move to another agent.')))];
}
