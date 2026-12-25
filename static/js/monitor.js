// Monitoring: what ran, what failed, what it used and cost, over a chosen range.
import { api, el, header, panel, stat, table, empty, number, when } from './core.js';
import { board, problems, money, seconds } from './trail.js';
import { columns } from './charts.js';

const RANGES = [['1', 'Last 24 hours'], ['7', 'Last 7 days'], ['30', 'Last 30 days']];
const percent = (v) => v == null ? '-' : Math.round(v * 100) + '%';

export async function monitor() {
  const asked = new URLSearchParams(location.search).get('days');
  const days = RANGES.some(([d]) => d === asked) ? asked : '7';
  const [m, report, state] = await Promise.all([api('/api/hub/metrics?days=' + days),
    api('/api/hub/leaderboard?days=' + days), api('/api/hub/state')]);
  const t = m.totals, c = state.counts;
  const label = (b) => new Date(b.at * 1000).toLocaleString([], m.step_s < 86400
    ? { hour: 'numeric' } : { month: 'short', day: 'numeric' });
  const range = el('nav', { class: 'segmented', 'aria-label': 'Time range' }, RANGES.map(([d, text]) =>
    el('a', { href: '/monitor?days=' + d, 'aria-current': d === days ? 'page' : null }, text)));
  return [
    header('Monitor', 'Every attempt your agents made, what it used and what went wrong.', range),
    problems(report.bottlenecks),
    el('div', { class: 'metrics' },
      stat('Success rate', percent(t.success_rate), number(t.succeeded) + ' of ' + number(t.attempts) + ' attempts'),
      stat('Tokens', number(t.input_tokens + t.output_tokens),
        number(t.input_tokens) + ' in, ' + number(t.output_tokens) + ' out' +
        (t.estimated ? '. Some estimated' : '')),
      stat('Cost', money(t.cost_usd), t.unpriced ? number(t.unpriced) + ' without a price' : 'all attempts priced'),
      stat('Median run', seconds(t.run_p50), '95th percentile ' + seconds(t.run_p95)),
      stat('In the queue', number(c.queued + c.waiting), number(c.leased) + ' running'),
      stat('Failed tasks', number(c.dead), c.dead ? 'Retry them on the Queue page' : 'none waiting',
        c.dead ? 'bad' : '')),
    t.attempts ? el('div', { class: 'halves' },
      panel('Attempts', columns('Attempts', m.buckets, label,
        [['ok', 'Succeeded'], ['failed', 'Failed']])),
      panel('Tokens', columns('Tokens', m.buckets, label,
        [['input_tokens', 'Input'], ['output_tokens', 'Output']])))
      : panel(null, empty('No attempts in this range', 'Chat with an agent or give the team a goal.',
        el('a', { class: 'button primary', href: '/chat' }, 'Open chat'))),
    panel('Agents', report.rows.length ? board(report.rows) : empty('No finished attempts yet.'),
      el('p', { class: 'mute small' }, 'Ranked by success rate, then judge score, then speed. A judge score is ' +
        'another model\u2019s opinion, not a measure of truth.')),
    panel('Recent failures', table('Recent failures', ['When', 'Agent', 'Kind', 'What happened', 'Task'],
      m.failures.map((f) => [when(f.started), f.agent, f.outcome, f.error || '-',
        el('a', { href: '/queue?job=' + f.job_id }, 'Open trail')]), empty('No failures in this range.')))];
}
