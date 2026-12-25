// Everything the agents did: team runs, outside sessions, leaderboard, bottlenecks.
import { api, el, header, panel, stat, table, empty, pill, number, when } from './core.js';
import { events, attempts, board, problems, money, seconds, tokens } from './trail.js';

const back = () => el('a', { class: 'button', href: '/activity' }, 'Back to activity');

async function runDetail(id) {
  const { run, jobs, attempts: tries, events: steps, scores } = await api('/api/hub/runs/' + id);
  const s = run.summary;
  return [
    header('Team run', run.goal, back()),
    el('div', { class: 'grid' },
      stat('Status', run.status, s.failed_jobs + ' failed task(s)', s.failed_jobs ? 'bad' : ''),
      stat('Agents involved', s.agents.length, s.agents.join(', ')),
      stat('Attempts', s.attempts, s.jobs + ' tasks'),
      stat('Tokens', number(s.tokens)),
      stat('Cost', money(s.cost_usd), s.unpriced ? s.unpriced + ' attempt(s) without a price' : ''),
      stat('Elapsed', seconds(s.seconds))),
    panel('Who did what', table('Tasks', ['Role', 'Agent', 'Task', 'Status', 'Result'], jobs.map((j) => [
      j.kind, j.agent, el('a', { href: '/queue?job=' + j.id }, j.title.slice(0, 80)), pill(j.status),
      el('details', { 'data-id': j.id }, el('summary', { id: 'r-' + j.id }, j.answer ? 'Show' : '-'),
        el('pre', { class: 'wrap' }, j.answer || j.reason || ''))]))),
    panel('Final answer', el('pre', { class: 'wrap' }, run.answer || 'Not ready yet.')),
    scores.length ? panel('Judge', table('Verdicts', ['Round', 'Judge', 'Judged', 'Verdict', 'Score'],
      scores.map((v) => [String(v.round), v.judge, v.agent, pill(v.verdict), v.score == null ? '-' : v.score + ' / 10']))) : null,
    panel('Attempts', attempts(tries)),
    panel('Full trail', events(steps))];
}

async function sessionDetail(session) {
  const rows = await api('/api/hub/activity?limit=1000&session=' + encodeURIComponent(session));
  return [header('Outside session', session, back()), panel('Trail', rows.length ? events(rows) : empty('No steps.'))];
}

export async function activity() {
  const query = new URLSearchParams(location.search);
  if (query.get('run')) return runDetail(query.get('run'));
  if (query.get('session')) return sessionDetail(query.get('session'));
  const [report, runs, sessions, recent] = await Promise.all(['leaderboard', 'runs', 'sessions',
    'activity?limit=40'].map((p) => api('/api/hub/' + p)));
  return [
    header('Activity', 'Every run, step and session, and who is performing. Last ' + report.days + ' days.'),
    problems(report.bottlenecks),
    panel('Leaderboard', report.rows.length ? board(report.rows)
      : empty('No finished attempts yet', 'Chat with an agent or give the team a goal.'),
      el('p', { class: 'mute small' }, 'Ranked by success rate, then judge score, then speed. The judge score is ' +
        'another model\u2019s opinion, not a measure of truth. Small counts say little.')),
    panel('Team runs', table('Team runs', ['Goal', 'Status', 'Orchestrator', 'Agents', 'Tokens', 'Cost', 'Started'],
      runs.map((r) => [el('a', { href: '/activity?run=' + r.id }, r.goal.slice(0, 90)), pill(r.status), r.orchestrator,
        r.summary.agents.join(', '), number(r.summary.tokens), money(r.summary.cost_usd), when(r.created)]),
      empty('No team runs yet', 'Start one from the Team page.', el('a', { class: 'button', href: '/team' }, 'Open Team')))),
    panel('Outside sessions', table('Outside sessions', ['Session', 'Agent', 'Steps', 'Tool calls', 'Tokens', 'Last seen'],
      sessions.map((s) => [el('a', { href: '/activity?session=' + encodeURIComponent(s.session) }, s.session.slice(0, 24)),
        s.agent, number(s.steps), number(s.tools || 0),
        s.input_tokens == null ? 'unavailable' : tokens(s.input_tokens + s.output_tokens), when(s.last)]),
      empty('Nothing reported', 'Connect an agent you run elsewhere with hub/report.py. See docs/HUB.md.'))),
    panel('Latest steps', recent.length ? events(recent.slice().reverse()) : empty('Quiet so far.'))];
}
