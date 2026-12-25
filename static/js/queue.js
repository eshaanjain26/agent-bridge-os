// The queue: what is waiting, running and failed, and what to do about it.
import { api, act, el, header, panel, table, empty, pill, number, count, notice, refresh, when } from './core.js';
import { events, attempts } from './trail.js';

const STATES = ['all', 'queued', 'leased', 'waiting', 'done', 'dead'];
const LABEL = { leased: 'running', waiting: 'waiting on helpers', dead: 'failed' };
let filter = 'all';

const action = (job, name, label, body) => el('button', { type: 'button', id: name + '-' + job.id,
  onclick: act(async () => { await api('/api/hub/jobs/' + job.id + '/' + name, body || {}); await refresh(); }) }, label);

function controls(job) {
  if (job.status === 'dead') {
    return job.outcome_unknown
      ? el('a', { href: '/needs', title: 'It may already have acted, so Retry is off.' }, 'Outcome unknown: check it')
      : action(job, 'requeue', 'Retry');
  }
  if (job.status === 'done') return '';
  const move = (step, label, hint) => el('button', { type: 'button', 'aria-label': hint, title: hint,
    id: 'p' + step + '-' + job.id,
    onclick: act(async () => {
      await api('/api/hub/jobs/' + job.id + '/priority', { priority: Math.max(-100, Math.min(100, job.priority + step)) });
      await refresh();
    }) }, label);
  return el('div', { class: 'row tight' },
    job.status === 'leased' ? null : [move(10, '\u2191', 'Raise priority'), move(-10, '\u2193', 'Lower priority')],
    action(job, 'cancel', 'Cancel'));
}

async function detail(id) {
  const { job, events: steps, attempts: tries } = await api('/api/hub/jobs/' + id);
  return [
    header('Task ' + job.id, job.title, el('a', { class: 'button', href: '/queue' }, 'Back to queue')),
    panel('Status', el('p', {}, pill(LABEL[job.status] || job.status), ' ' + job.agent + ' \u00b7 priority ' + job.priority),
      job.reason ? el('p', { class: 'warn-text' }, job.reason) : null,
      job.run_id ? el('p', {}, el('a', { href: '/activity?run=' + job.run_id }, 'Part of team run ' + job.run_id)) : null,
      controls(job)),
    panel('Request', el('pre', { class: 'wrap' }, job.prompt || '(built when the job runs)')),
    panel('Reply', el('pre', { class: 'wrap' }, job.answer || job.partial || 'Nothing yet.')),
    panel('Attempts', attempts(tries)),
    panel('Trail', steps.length ? events(steps) : empty('Nothing recorded yet.'))];
}

function newTask(agents) {
  const who = el('select', { id: 'q-agent' }, agents.map((a) => el('option', { value: a.name }, a.name)));
  const priority = el('input', { id: 'q-priority', type: 'number', min: -100, max: 100, value: 0 });
  const text = el('textarea', { id: 'q-prompt', rows: 3, maxlength: 50000, required: true,
    placeholder: 'What should be done?' });
  return panel('Queue a task', el('form', { onsubmit: act(async () => {
    await api('/api/hub/jobs', { agent: who.value, prompt: text.value, priority: Number(priority.value) });
    text.value = '';
    who.selectedIndex = 0;
    priority.value = priority.defaultValue;
    await refresh();
  }) },
    el('label', { for: 'q-prompt' }, 'Task'), text,
    el('div', { class: 'row' }, el('label', { for: 'q-agent' }, 'Agent'), who,
      el('label', { for: 'q-priority' }, 'Priority'), priority,
      el('button', { class: 'primary' }, 'Queue task'))));
}

export async function queue() {
  const id = new URLSearchParams(location.search).get('job');
  if (id) return detail(id);
  const [state, jobs] = await Promise.all([api('/api/hub/state'),
    api('/api/hub/jobs?limit=200' + (filter === 'all' ? '' : '&status=' + filter))]);
  const c = state.counts;
  return [
    header('Queue', 'Higher priority runs first. Failed tasks stay here until you retry them.',
      c.dead ? el('button', { type: 'button', onclick: act(async () => {
        const done = await api('/api/hub/requeue-dead', {}); await refresh();
        notice(count(done.requeued, 'tasks') + ' put back in the queue.' + (done.blocked
          ? ' ' + count(done.blocked, 'tasks') + ' left alone: outcome unknown, see Needs you.' : ''));
      }) }, 'Retry all failed') : null),
    state.agents.length ? newTask(state.agents)
      : empty('No agents yet', 'Add one on the Team page first.'),
    panel('Tasks',
      el('div', { class: 'chips', role: 'group', 'aria-label': 'Filter by status' }, STATES.map((s) =>
        el('button', { type: 'button', id: 'f-' + s, class: s === filter ? 'on' : '', 'aria-pressed': String(s === filter),
          onclick: () => { filter = s; refresh(); } },
          (LABEL[s] || s) + (s === 'all' ? '' : ' ' + number(c[s] || 0))))),
      table('Tasks', ['Task', 'Agent', 'Status', 'Priority', 'Attempts', 'Created', 'Actions'], jobs.map((j) => [
        el('div', {}, el('a', { href: '/queue?job=' + j.id }, j.title || j.id),
          j.reason && j.status !== 'done' ? el('div', { class: 'mute small' }, j.reason.slice(0, 160)) : null),
        j.agent, pill(LABEL[j.status] || j.status), String(j.priority), j.attempts + ' / ' + j.max_attempts,
        when(j.created_at), controls(j)]), empty('No tasks here', 'Queue one above or chat with an agent.')))];
}
