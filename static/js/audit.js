// The audit trail: who did what and when, whether the log is intact, and export.
import { api, el, header, panel, stat, table, empty, number, when, refresh } from './core.js';

const wanted = { text: '' };
const HIDDEN = ['ts', 'action', 'by', 'hash', 'prev'];
const details = (row) => Object.entries(row).filter(([k, v]) => !HIDDEN.includes(k) && v !== '' && v != null)
  .map(([k, v]) => k + ': ' + (Array.isArray(v) ? v.join(', ') : typeof v === 'object' ? JSON.stringify(v) : v))
  .join('  \u00b7  ');

// A leading = + - @ would run as a formula when the file is opened in a spreadsheet.
const cell = (v) => '"' + String(v).replace(/^([=+\-@])/, '\'$1').replace(/"/g, '""') + '"';
const csv = (rows) => [['time', 'action', 'by', 'details', 'hash'].join(','),
  ...rows.map((r) => [new Date(r.ts * 1000).toISOString(), r.action, r.by || '', details(r), r.hash]
    .map(cell).join(','))].join('\n');

function save(name, text, type) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  el('a', { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function audit() {
  const { intact, total, rows } = await api('/api/audit/trail');
  const needle = wanted.text.toLowerCase();
  const found = rows.filter((r) => !needle || (r.action + ' ' + (r.by || '') + ' ' + details(r)).toLowerCase()
    .includes(needle));
  const box = el('input', { id: 'audit-filter', type: 'search', value: wanted.text,
    placeholder: 'Action, person or reference' });
  box.defaultValue = wanted.text;
  return [
    header('Audit', 'Each change is chained to the one before it, so edits to the log show up.',
      el('button', { type: 'button', onclick: () => save('audit.csv', csv(found), 'text/csv') }, 'Download CSV'),
      el('button', { type: 'button', onclick: () => save('audit.json', JSON.stringify(found, null, 2),
        'application/json') }, 'Download JSON')),
    el('div', { class: 'metrics' },
      stat('Log check', intact ? 'Intact' : 'Altered', intact ? 'hash chain verified' : 'inspect data/audit.jsonl',
        intact ? '' : 'bad'),
      stat('Entries', number(total), total > rows.length ? 'newest ' + number(rows.length) + ' shown' : 'all shown')),
    panel('Trail',
      el('form', { class: 'row', onsubmit: (e) => { e.preventDefault(); wanted.text = box.value.trim(); refresh(); } },
        el('label', { for: 'audit-filter' }, 'Filter'), box, el('button', {}, 'Apply')),
      el('p', { class: 'mute small' }, number(found.length) + ' matching. Prompts, replies and keys are never logged here.'),
      table('Audit trail', ['When', 'Action', 'By', 'Details'], found.slice(0, 300).map((r) =>
        [when(r.ts), r.action, r.by || '-', el('span', { class: 'detail' }, details(r) || '-')]),
      empty('Nothing matches.')))];
}
