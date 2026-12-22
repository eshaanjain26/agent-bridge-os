// Leaderboard: per-agent counts from the job queue. No ranking and no score.
import { api, el, header, panel, table, empty, number } from './core.js';

const COLUMNS = [['assigned', 'Assigned'], ['completed', 'Completed'], ['blocked', 'Blocked'],
  ['timed_out', 'Timed out'], ['dead_letter', 'Dead letter'], ['avg_duration_s', 'Average seconds']];

// An unavailable metric says so and why. It is never shown as zero.
const cell = (metric) => metric.label === 'measured'
  ? el('span', { title: metric.note }, number(Math.round(metric.value * 10) / 10))
  : el('span', { class: 'mute', title: metric.note }, 'unavailable');

export async function leaderboard() {
  const data = await api('/api/leaderboard');
  const rows = Object.entries(data.agents).map(([agent, m]) => [agent, ...COLUMNS.map(([key]) => cell(m[key]))]);
  const blank = !data.configured
    ? empty('Leaderboard is off', 'Set ABOS_QUEUE_DB to the queue database file and restart the server.')
    : empty(data.error ? 'Queue could not be read' : 'No jobs yet', data.error || 'Agents appear after their first job.');
  return [
    header('Leaderboard', 'Measured from the job queue. Agents are listed by name, not ranked.'),
    panel('Agents', table('Agents', ['Agent', ...COLUMNS.map(([, label]) => label)], rows, blank),
      el('p', { class: 'mute small' }, 'Hover a value for its note.'))];
}
