// Home page: health at a glance, what to do next, and the agent list.
import { api, act, el, me, header, panel, stat, table, pill, number } from './core.js';

const LINKS = [
  ['/chat', 'Chat', 'Talk to any agent.'],
  ['/team', 'Team', 'Add agents, or give the whole team a goal.'],
  ['/monitor', 'Monitor', 'Tasks, tokens, cost and failures over time.'],
  ['/queue', 'Queue', 'What is waiting, running or failed.']];

// Things that need a person, most serious first.
function attention(health, hub) {
  const items = [];
  if (!health.audit_intact) items.push('The audit log was altered. Check data/audit.jsonl.');
  (health.config_problems || []).concat(hub.problems).forEach((p) => items.push('Config: ' + p));
  hub.agents.filter((a) => a.status === 'needs key').forEach((a) => items.push(a.name + ' needs an API key. Add it on Team.'));
  hub.agents.filter((a) => a.status === 'cli missing').forEach((a) => items.push(a.name + ': its program is not installed on this machine.'));
  if (hub.counts.dead) items.push(hub.counts.dead + ' task(s) failed. See Queue.');
  if (health.agents.not_ready.length) {
    items.push('Enabled for outside workers but not set up: ' + health.agents.not_ready.join(', ') + '.');
  }
  if (health.tasks.failed) items.push(health.tasks.failed + ' outside-worker task(s) failed. See Observability.');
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

// The older task API, where workers you run yourself pull work. Shown only when used.
function outsideWorkers(h, agents) {
  const used = h.agents.enabled > 0 || h.tasks.queued + h.tasks.leased + h.tasks.done + h.tasks.failed > 0;
  if (!used) {
    return el('p', { class: 'mute small' }, 'Running your own worker programs? ',
      el('a', { href: '/setup' }, 'Set up outside workers'), '.');
  }
  return panel('Outside workers', el('p', { class: 'mute small' },
    number(h.tasks.queued) + ' queued \u00b7 ' + number(h.tasks.leased) + ' running \u00b7 ' +
    number(h.tasks.done) + ' done \u00b7 ' + number(h.tasks.failed) + ' failed'),
  table('Outside workers', ['Agent', 'Vendor', 'Status', 'CLI', 'Key'], agents.filter((a) => a.enabled).map((a) => [
    el('a', { href: '/setup?agent=' + a.id }, a.name), a.vendor, pill(a.status),
    a.cli_found ? 'found' : 'not found', a.key_set ? 'stored' : 'none'])));
}

export async function overview() {
  const [h, agents, hub] = await Promise.all([api('/api/health'), api('/api/agents'), api('/api/hub/state')]);
  const issues = attention(h, hub);
  const counts = hub.counts;
  const ready = hub.agents.filter((a) => a.status === 'idle' || a.status === 'busy').length;
  return [
    header('Home', 'Your agents, their work, and anything that needs you.'),
    hub.agents.length === 0 && h.agents.enabled === 0 ? welcome() : null,
    issues.length ? el('div', { class: 'card alert' }, el('h2', {}, 'Needs attention'),
      el('ul', {}, issues.map((i) => el('li', {}, i)))) : null,
    el('div', { class: 'grid' },
      stat('Agents', number(hub.agents.length), ready + ' ready'),
      stat('Queued', number(counts.queued || 0), 'waiting their turn'),
      stat('Running', number(counts.leased || 0), 'being worked on'),
      stat('Done', number(counts.done || 0), number(counts.dead || 0) + ' failed', counts.dead ? 'bad' : ''),
      stat('Audit log', h.audit_intact ? 'Intact' : 'Altered', 'tamper check', h.audit_intact ? '' : 'bad')),
    el('div', { class: 'grid links' }, LINKS.map(([href, title, text]) =>
      el('a', { class: 'card link', href }, el('strong', {}, title + ' \u2192'), el('span', { class: 'mute' }, text)))),
    hub.agents.length ? panel('Agents', table('Agents', ['Agent', 'Kind', 'Status', 'Queued', 'Running', 'Done', 'Failed'],
      hub.agents.map((a) => [el('a', { href: '/chat?agent=' + a.name }, a.name), a.preset, pill(a.status),
        number(a.queued), number(a.running), number(a.done), number(a.dead)]))) : null,
    outsideWorkers(h, agents)];
}
