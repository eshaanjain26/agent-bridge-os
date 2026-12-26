// Home page: health at a glance, what to do next, and the agent list.
import { api, act, el, me, header, panel, stat, table, pill, number } from './core.js';

const LINKS = [
  ['/setup', 'Setup wizard', 'Detect CLIs, sign in, add keys, switch agents on.'],
  ['/mesh', 'Mesh graph', 'See who is busy and where work fails over.'],
  ['/dashboard', 'Observability', 'Tasks, token usage, limits, traces and audit log.'],
  ['/diagrams', 'Diagrams', 'How the pieces fit together.']];

// Things that need a person, most serious first.
function attention(health) {
  const items = [];
  if (!health.audit_intact) items.push('The audit log was altered. Check data/audit.jsonl.');
  (health.config_problems || []).forEach((p) => items.push('Config: ' + p));
  if (health.agents.not_ready.length) {
    items.push('Enabled but not set up: ' + health.agents.not_ready.join(', ') + '.');
  }
  if (health.tasks.failed) items.push(health.tasks.failed + ' task(s) failed. See Observability.');
  return items;
}

// First run: no agent anywhere yet.
function welcome() {
  const demo = act(async () => {
    await api('/api/hub/agents/demo', { preset: 'demo' });
    location.assign('/chat');
  });
  return el('div', { class: 'hero' },
    el('div', {}, el('h2', {}, 'Add your first agent'),
      el('p', {}, 'Paste an API key, or pick a tool already signed in on this machine. The demo needs neither.')),
    me.role === 'admin' ? el('div', { class: 'row' },
      el('a', { class: 'button primary', href: '/team' }, 'Add an agent'),
      el('button', { type: 'button', onclick: demo }, 'Try the demo')) : null);
}

export async function overview() {
  const [h, agents, hub] = await Promise.all([api('/api/health'), api('/api/agents'), api('/api/hub/state')]);
  const issues = attention(h);
  return [
    header('Overview', 'One local control plane for your agents.'),
    hub.agents.length === 0 && h.agents.enabled === 0 ? welcome() : null,
    issues.length ? el('div', { class: 'card alert' }, el('h2', {}, 'Needs attention'),
      el('ul', {}, issues.map((i) => el('li', {}, i)))) : null,
    el('div', { class: 'grid' },
      stat('Enabled agents', h.agents.enabled + ' / ' + h.agents.total, h.agents.ready + ' ready'),
      stat('Queued', number(h.tasks.queued), 'waiting for a claim'),
      stat('Running', number(h.tasks.leased), 'held under a lease'),
      stat('Done', number(h.tasks.done), h.tasks.failed + ' failed', h.tasks.failed ? 'bad' : ''),
      stat('Audit log', h.audit_intact ? 'Intact' : 'Altered', 'hash chain check', h.audit_intact ? '' : 'bad')),
    el('div', { class: 'grid links' }, LINKS.map(([href, title, text]) =>
      el('a', { class: 'card link', href }, el('strong', {}, title + ' \u2192'), el('span', { class: 'mute' }, text)))),
    panel('Agents', table('Agents', ['Agent', 'Vendor', 'Status', 'CLI', 'Key'], agents.map((a) => [
      el('a', { href: '/setup?agent=' + a.id }, a.name), a.vendor, pill(a.status),
      a.cli_found ? 'found' : 'not found', a.key_set ? 'stored' : 'none'])))];
}
