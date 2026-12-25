// Pieces shared by the hub pages: timelines, attempts, numbers.
import { el, pill, table, number, when } from './core.js';

export const tokens = (n) => number(n || 0) + ' tokens';
export const money = (usd) => usd == null ? 'unpriced' : '$' + usd.toFixed(usd && usd < 0.01 ? 4 : 2);
export const seconds = (s) => s == null ? '-' : s < 90 ? Math.round(s * 10) / 10 + 's' : Math.round(s / 60) + 'm';
export const spent = (a) => a.input_tokens == null || a.usage_source === 'unavailable'
  ? 'unavailable' : number(a.input_tokens + a.output_tokens) + (a.usage_source === 'estimate' ? ' (est.)' : '');

export const events = (rows) => el('ol', { class: 'timeline' }, rows.map((e) => el('li', { class: e.kind },
  el('strong', {}, e.agent + ' \u00b7 ' + e.kind.replace('_', ' ') + (e.name ? ' \u00b7 ' + e.name : '')),
  e.detail ? el('div', { class: 'detail' }, e.detail.length > 400 ? e.detail.slice(0, 400) + '\u2026' : e.detail) : null,
  el('div', { class: 'mute small' }, when(e.at)))));

export const attempts = (rows) => table('Attempts',
  ['Agent', 'Step', 'Outcome', 'Waited', 'Ran', 'Tokens', 'Cost', 'Error'],
  rows.map((a) => [a.agent, a.kind, pill(a.outcome || 'running'), seconds(a.queued_s),
    seconds(a.finished ? a.finished - a.started : null), spent(a), money(a.cost_usd), a.error || '']));

export const board = (rows) => table('Leaderboard',
  ['Rank', 'Agent', 'Success', 'Attempts', 'Median run', '95th run', 'Median wait', 'Tokens', 'Cost',
    'Judge score', 'Pass rate', 'Failures'],
  rows.map((r, i) => [String(i + 1), r.agent, Math.round(r.success_rate * 100) + '%', number(r.attempts),
    seconds(r.run_p50), seconds(r.run_p95), seconds(r.wait_p50),
    number(r.input_tokens + r.output_tokens) + (r.estimated ? ' (part est.)' : ''),
    money(r.cost_usd) + (r.cost_usd != null && r.unpriced ? ' +' + r.unpriced + ' unpriced' : ''),
    r.judge_score == null ? '-' : r.judge_score + ' / 10 (' + r.judged + ')',
    r.pass_rate == null ? '-' : Math.round(r.pass_rate * 100) + '%',
    Object.entries(r.failures).map(([k, v]) => k + ' ' + v).join(', ') || 'none']));

export const problems = (rows) => rows.length ? el('div', { class: 'card alert' },
  el('h2', {}, 'Bottlenecks'),
  el('ul', {}, rows.map((b) => el('li', {}, el('strong', {}, b.agent + ': '), b.text)))) : null;

// Redraw part of a page on a timer for as long as it stays on screen.
export function poll(node, ms, fn) {
  const tick = async () => {
    if (!node.isConnected) return;
    if (!document.hidden) { try { await fn(); } catch (e) { /* the next tick retries */ } }
    setTimeout(tick, ms);
  };
  setTimeout(tick, ms);
}
