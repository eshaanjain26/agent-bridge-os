// Chat with any agent. Messages are queue jobs, so nothing is lost if it is offline.
import { api, act, el, header, pill, empty, when } from './core.js';
import { poll } from './trail.js';

const drafts = {};

function turn(job) {
  const pending = job.status !== 'done' && job.status !== 'dead';
  return el('div', { class: 'turn' },
    el('div', { class: 'bubble me' }, job.prompt),
    el('div', { class: 'bubble' + (job.status === 'dead' ? ' bad' : '') },
      job.status === 'done' ? job.answer
        : job.status === 'dead' ? 'Failed: ' + job.reason
          : job.partial || (job.status === 'leased' ? 'Working\u2026'
            : 'Queued' + (job.reason ? ' (' + job.reason + ')' : '') + '. It will run when the agent is free.')),
    el('div', { class: 'mute small' }, job.agent + ' \u00b7 ' + when(job.created_at) + ' \u00b7 ',
      pending || job.status === 'dead' ? pill(job.status) : null, ' ',
      el('a', { href: '/queue?job=' + job.id }, 'trail')));
}

export async function chat() {
  const state = await api('/api/hub/state');
  const wanted = new URLSearchParams(location.search).get('agent');
  const agent = state.agents.find((a) => a.name === wanted) || state.agents[0];
  if (!agent) {
    return [header('Chat', 'Talk to any agent from one place.'),
      empty('No agents yet', 'Add one on the Team page. The demo preset needs no key.',
        el('a', { class: 'button primary', href: '/team' }, 'Add an agent'))];
  }
  const path = '/api/hub/chat/' + agent.name;
  const log = el('div', { class: 'thread', role: 'log', 'aria-label': 'Conversation', tabindex: 0 });
  let shown = '';
  const draw = async () => {
    const jobs = await api(path);
    const next = JSON.stringify(jobs.map((j) => [j.id, j.status, j.partial, j.reason]));
    if (next === shown) return;
    const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    log.replaceChildren(...(jobs.length ? jobs.map(turn)
      : [empty('Say something to ' + agent.name, 'Replies appear here.')]));
    if (atEnd || !shown) requestAnimationFrame(() => { log.scrollTop = log.scrollHeight; });
    shown = next;
  };
  await draw();
  const box = el('textarea', { id: 'message', rows: 3, maxlength: 50000,
    placeholder: 'Message ' + agent.name + ' (Enter sends, Shift+Enter for a new line)' });
  box.value = drafts[agent.name] || '';
  box.addEventListener('input', () => { drafts[agent.name] = box.value; });
  const send = act(async () => {
    const text = box.value.trim();
    if (!text) return;
    await api('/api/hub/chat', { agent: agent.name, text });
    box.value = drafts[agent.name] = '';
    await draw();
  });
  const form = el('form', { class: 'composer', onsubmit: send },
    el('label', { class: 'sr-only', for: 'message' }, 'Message'), box,
    el('button', { class: 'primary' }, 'Send'));
  box.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); form.requestSubmit(); }
  });
  poll(log, 1500, draw);
  return [header('Chat', 'Talk to any agent from one place.'),
    el('div', { class: 'chat' },
      el('nav', { class: 'card people', 'aria-label': 'Agents' }, state.agents.map((a) =>
        el('a', { href: '/chat?agent=' + a.name, 'aria-current': a.name === agent.name ? 'page' : null },
          el('strong', {}, a.name), pill(a.status)))),
      el('section', { class: 'card' }, el('h2', {}, agent.name + ' ', pill(agent.status)), log, form))];
}
