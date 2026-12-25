// Observability: tasks, traces, token usage, model split, limits, keys and audit.
// Each section is its own function, so change one without reading the others.
import { api, act, el, header, panel, stat, table, empty, pill, number, count, refresh, when } from './core.js';
import { bars, meter } from './charts.js';

const STATUSES = ['all', 'queued', 'leased', 'done', 'failed', 'aborted'];
let filter = 'all';
const SOURCE_HELP = {
  measured: 'Token counts reported by the worker from the vendor.',
  estimate: 'Characters divided by 4, or flagged as an estimate by the worker.',
  unavailable: 'The worker sent no usage. Nothing is guessed.' };

const totals = (m) => el('div', { class: 'grid' },
  stat('Open tasks', number(m.open_tasks), 'queued or running'),
  stat('Measured tokens', number(m.usage.measured.tokens), count(m.usage.measured.tasks, 'tasks') + ', reported counts'),
  stat('Estimated tokens', number(m.usage.estimate.tokens), count(m.usage.estimate.tasks, 'tasks') + ', estimate only'),
  stat('Usage unavailable', number(m.usage.unavailable.tasks), 'tasks with no usage data'),
  stat('Errors / timeouts', m.events.error + ' / ' + m.events.timeout,
    count(m.events.retry, 'retries') + ', ' + count(m.events.failover, 'failovers') + ', ' + m.events.failed + ' failed',
    m.events.error || m.events.timeout || m.events.failed ? 'bad' : ''));

// Kept across redraws: sending the same task again reuses its key, so it is queued once.
let unsent = null;       // { form, key }

const newKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  (b) => b.toString(16).padStart(2, '0')).join('');

function newTask(agents) {
  const title = el('input', { id: 'task-title', maxlength: 200, required: true, placeholder: 'What should be done?' });
  const who = el('select', { id: 'task-agent' }, agents.map((a) => el('option', { value: a.id }, a.name)));
  const add = act(async () => {
    const form = JSON.stringify([title.value, who.value]);
    if (!unsent || unsent.form !== form) unsent = { form, key: newKey() };
    await api('/api/tasks', { title: title.value, agent: who.value, idempotency_key: unsent.key });
    unsent = null;
    title.value = '';
    await refresh();
  });
  return panel('New task', el('form', { class: 'row', onsubmit: add },
    el('label', { class: 'sr-only', for: 'task-title' }, 'Task title'), title,
    el('label', { class: 'sr-only', for: 'task-agent' }, 'Agent'), who,
    el('button', { class: 'primary' }, 'Queue task')));
}

function trace(t) {
  return el('details', { 'data-id': t.id }, el('summary', { id: 'sum-' + t.id }, t.id),
    el('div', { class: 'mute small' }, 'trace ' + t.trace),
    el('ol', { class: 'timeline' }, t.events.map((e) => el('li', { class: e.kind },
      el('strong', {}, e.kind), ' ' + e.agent + (e.detail ? ' (' + e.detail + ')' : ''),
      el('div', { class: 'mute small' }, when(e.ts) + ', span ' + e.span)))));
}

function taskList(tasks) {
  const shown = tasks.filter((t) => filter === 'all' || t.status === filter);
  const chips = el('div', { class: 'chips', role: 'group', 'aria-label': 'Filter by status' },
    STATUSES.map((s) => el('button', { type: 'button', id: 'filter-' + s, class: s === filter ? 'on' : '',
      'aria-pressed': String(s === filter), onclick: () => { filter = s; refresh(); } }, s)));
  const rows = shown.map((t) => [
    trace(t), el('span', {}, t.title + ' ', t.demo ? pill('demo') : null),
    t.requested_agent === t.agent ? t.agent : t.requested_agent + ' \u2192 ' + t.agent,
    t.outcome_unknown
      ? el('span', {}, pill(t.status), ' ', el('a', { href: '/needs', title: 'It may already have acted, so Retry is off.' },
        'Outcome unknown: check it'))
      : t.status === 'failed'
      ? el('span', {}, pill(t.status), ' ', el('button', { type: 'button', id: 'retry-' + t.id,
        onclick: act(async () => { await api('/api/tasks/' + t.id + '/retry', {}); await refresh(); }) }, 'Retry'))
      : pill(t.status),
    t.attempts + ' / ' + t.max_attempts,
    el('span', {}, pill(t.usage.source), t.usage.input_tokens != null
      ? ' ' + number(t.usage.input_tokens + t.usage.output_tokens) + ' tokens' : '')]);
  return panel('Tasks and traceability', chips, table('Tasks',
    ['Task and trace', 'Title', 'Agent', 'Status', 'Attempts', 'Usage'], rows,
    tasks.length ? empty('No ' + filter + ' tasks', 'Choose another filter.')
      : empty('No tasks yet', 'Queue one above, or run the failover demo on the Mesh page.')));
}

const usagePanel = (m) => panel('Token usage by source',
  bars(Object.entries(m.usage).filter(([source, u]) => u.tasks && source !== 'unavailable').map(([source, u]) =>
    ({ label: source, value: u.tokens, note: SOURCE_HELP[source] })), 'tokens'),
  m.usage.unavailable.tasks ? el('p', { class: 'small' },
    count(m.usage.unavailable.tasks, 'tasks') + ' sent no usage. Their token count is unknown, not zero.') : null,
  el('dl', { class: 'help' }, Object.entries(SOURCE_HELP).map(([k, v]) => [el('dt', {}, pill(k)), el('dd', {}, v)])));

const splitPanel = (m) => panel('Model and vendor split',
  bars(m.split.map((r) => ({ label: r.vendor + ' / ' + r.model, value: r.tasks })), 'tasks'),
  m.split.length ? table('Model and vendor split', ['Vendor', 'Model', 'Tasks', 'Tokens'],
    m.split.map((r) => [r.vendor, r.model, number(r.tasks), r.reported ? number(r.tokens) : 'unavailable'])) : null);

const limitsPanel = (agents) => panel('Limits and live status',
  table('Limits', ['Agent', 'Status', 'Running', 'Tokens today', 'Lease', 'Vendor quota'],
    agents.map((a) => [a.name, pill(a.status), meter(a.active_tasks.length, a.limits.max_concurrent),
      meter(a.tokens_today, a.limits.daily_token_budget), a.limits.lease_seconds + ' s', 'unavailable'])));

const keysPanel = (agents) => panel('Keys and rotation',
  el('p', { class: 'mute small' }, 'A rotation reminder appears after 90 days. Nothing is rotated automatically.'),
  table('Keys and rotation', ['Agent', 'Key', 'Saved', 'Age', 'Rotation', 'Action'],
    agents.filter((a) => a.key_set).map((a) => [a.name, el('code', {}, a.key_masked), when(a.key_updated),
      count(a.key_age_days, 'days'), pill(a.key_rotate_due ? 'due' : 'current'),
      el('a', { href: '/setup?agent=' + a.id }, 'Rotate or delete')]),
    empty('No keys stored', 'Add one in the setup wizard if an agent needs it.')));

const eventsPanel = (m) => panel('Recent errors, timeouts and retries',
  table('Recent errors', ['Time', 'Kind', 'Agent', 'Task', 'Detail'], m.recent_events.map((e) =>
    [when(e.ts), pill(e.kind), e.agent, e.task + (e.demo ? ' (demo)' : ''), e.detail]),
    empty('No errors, timeouts or retries', 'This fills in when a lease expires or a worker reports a failure.')));

const auditPanel = (audit) => panel('Audit log',
  el('p', {}, 'Hash chain: ', pill(audit.intact ? 'valid' : 'invalid'), ' Showing the latest 30 rows.'),
  table('Audit log', ['Time', 'Action', 'Agent', 'Task', 'Result'], audit.rows.slice(0, 30).map((r) =>
    [when(r.ts), r.action, r.agent || '', r.task || '', r.result || '']),
    empty('No audit rows yet', 'Every settings, key and task change is recorded here.')));

function bridgePanel(ext, current) {
  const folder = el('input', { id: 'folder', value: current, placeholder: 'Folder of job .json files' });
  const save = act(async () => { await api('/api/settings', { bridge_jobs_dir: folder.value }); await refresh(); });
  return panel('External bridge (read only)',
    el('form', { class: 'row', onsubmit: save },
      el('label', { class: 'sr-only', for: 'folder' }, 'Jobs folder'), folder,
      el('button', {}, 'Set folder (blank turns off)')),
    ext.configured
      ? table('External jobs', ['Id', 'Agent', 'Kind', 'Status', 'Modified'],
        ext.jobs.map((j) => [j.id, j.agent, j.kind, j.status, when(j.modified)]),
        empty(ext.error || 'No readable jobs'))
      : el('p', { class: 'mute' }, 'Off. Only id, agent, kind and status are ever read.'));
}

export async function dashboard() {
  const [m, agents, tasks, audit, ext, config] = await Promise.all(['metrics', 'agents', 'tasks',
    'audit', 'external', 'config'].map((p) => api('/api/' + p)));
  return [
    header('Observability', 'Refreshes every 5 seconds. Demo tasks are left out of totals.'),
    totals(m), newTask(agents), taskList(tasks),
    el('div', { class: 'halves' }, usagePanel(m), splitPanel(m)),
    limitsPanel(agents), keysPanel(agents), eventsPanel(m), auditPanel(audit),
    bridgePanel(ext, config.bridge_jobs_dir)];
}
