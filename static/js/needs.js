// Needs you: what is waiting on a person, and the transcript of one job.
import { api, act, el, header, panel, empty, pill, notice, refresh, when } from './core.js';
import { mergeEvents, newest } from './merge.js';

const KIND = { unknown_outcome: 'Unknown outcome', approval: 'Approval', question: 'Question',
  dead_letter: 'Failed job', quota_block: 'Blocked' };
const SIGNED_IN_ONLY = ['approve', 'answer', 'retry', 'override'];

let inbox = null;          // the newest snapshot shown
const logs = new Map();    // job id -> ledger events seen so far

const send = (item, decision, body, done) => act(async () => {
  try {
    await api('/api/needs/' + item.id + '/' + decision, body || {});
  } catch (e) {
    await refresh();       // show what is really on file, then the reason
    throw e;
  }
  await refresh();
  notice(done);
});

// One id per item per tab, so a double submit or a resend is the same request.
const requestIds = new Map();

function override(item) {
  if (!requestIds.has(item.id)) requestIds.set(item.id, 'ui-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  const why = el('textarea', { id: 'why-' + item.id, rows: 2, maxlength: 1000, required: true });
  const sure = el('input', { type: 'checkbox', id: 'sure-' + item.id, required: true });
  return el('details', { 'data-id': 'override-' + item.id },
    el('summary', {}, 'Run it again anyway'),
    el('p', { class: 'warn-text' }, 'This job may already have acted. Running it again can repeat that.'),
    item.job_prompt ? el('pre', { class: 'wrap' }, visible(item.job_prompt)) : null,
    el('form', { onsubmit: act(async () => {
      try {
        await api('/api/needs/' + item.id + '/override', { confirm: sure.checked, reason: why.value,
          request_id: requestIds.get(item.id), job_hash: item.job_hash });
      } catch (e) {
        requestIds.delete(item.id);
        why.value = '';
        await refresh();
        throw e;
      }
      why.value = '';
      await refresh();
      notice('Put back in the queue. Your reason is on record.');
    }) },
      el('label', { for: 'why-' + item.id }, 'Why is it safe to run again?'), why,
      el('label', { for: 'sure-' + item.id }, sure, ' I checked what happened and want it to run again'),
      el('div', { class: 'row' }, el('button', { class: 'danger', id: 'override-' + item.id }, 'Run again'))));
}

function buttons(item, data) {
  const allowed = item.actions.filter((a) => data.may_decide && (data.signed_in || !SIGNED_IN_ONLY.includes(a)));
  const button = (name, label, onclick, tone) => el('button', { type: 'button', id: name + '-' + item.id,
    class: tone || '', 'aria-label': label + ': ' + item.title, onclick }, label);
  const out = [];
  if (allowed.includes('answer')) {
    const box = el('textarea', { id: 'answer-' + item.id, rows: 2, maxlength: 4000, required: true });
    out.push(el('form', { onsubmit: act(async () => {
      await api('/api/needs/' + item.id + '/answer', { answer: box.value });
      box.value = '';
      await refresh();
      notice('Answer recorded. The agent sees it when it checks.');
    }) },
      el('label', { for: 'answer-' + item.id }, item.kind === 'question' ? 'Your answer' : 'What you found when you checked'),
      box, el('div', { class: 'row' }, el('button', { class: 'primary', id: 'record-' + item.id }, 'Record answer'))));
  }
  const row = [];
  if (allowed.includes('approve')) {
    row.push(button('approve', 'Approve', send(item, 'approve', { action_hash: item.action_hash },
      'Approved. Nothing runs until the agent checks this approval.'), 'primary'));
  }
  if (allowed.includes('deny')) row.push(button('deny', 'Deny', send(item, 'deny', null, 'Denied. It will not run.'), 'danger'));
  if (allowed.includes('retry')) row.push(button('retry', 'Retry', send(item, 'retry', null, 'Put back in the queue.'), 'primary'));
  if (allowed.includes('cancel')) {
    const label = item.state === 'approved' ? 'Revoke' : item.source === 'api' ? 'Cancel request' : 'Dismiss';
    row.push(button('cancel', label, send(item, 'cancel', null,
      item.source === 'api' ? 'Cancelled. It will not run.' : 'Dismissed. The job itself is unchanged.')));
  }
  if (row.length) out.push(el('div', { class: 'row' }, row));
  if (allowed.includes('override')) out.push(override(item));
  return out;
}

// The hashed text itself, not a re-encoding of it (that would round large numbers).
// Invisible and direction-changing characters are spelled out.
const visible = (text) => text.replace(/[\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/g,
  (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));

const jobLink = (id) => id.startsWith('agent:') ? el('span', {}, id.slice(6))
  : el('a', { href: '/needs?job=' + encodeURIComponent(id) }, id);

const card = (item, data) => el('article', { class: 'card need', 'aria-label': item.title },
  el('p', {}, pill(KIND[item.kind] || item.kind), ' ', pill(item.state), ' ', el('strong', {}, item.title)),
  el('p', { class: 'mute small' }, item.agent + ' \u00b7 ', jobLink(item.job_id), ' \u00b7 ' + when(item.created),
    item.expires_at ? ' \u00b7 expires ' + when(item.expires_at) : ''),
  item.detail ? el('p', {}, item.detail) : null,
  item.action ? [el('p', { class: 'small' }, 'Exact action to be approved (' + item.action_hash.slice(0, 12) + ')'),
    el('pre', { class: 'wrap' }, visible(item.action))] : null,
  item.answer ? el('p', {}, 'Answer: ' + item.answer) : null,
  item.decided_by ? el('p', { class: 'mute small' }, item.state + ' by ' + item.decided_by + ', ' + when(item.decided_at)
    + (item.consumed_at ? '. Used ' + when(item.consumed_at) : '')) : null,
  buttons(item, data));

async function list() {
  inbox = newest(inbox, await api('/api/needs'));
  const data = inbox;
  const limits = !data.may_decide ? 'Your role can look but not decide.'
    : !data.signed_in ? 'Approve, answer and retry are off until you sign in: set ABOS_TOKEN or add a user. Deny, cancel and dismiss work.'
      : '';
  return [
    header('Needs you', 'Most urgent first. Pause and reassign are not wired here.'),
    limits ? el('div', { class: 'card alert' }, limits) : null,
    data.problems.length ? el('div', { class: 'card alert', role: 'alert' },
      'This list may be incomplete. ' + data.problems.join(' ')) : null,
    data.waiting.length ? data.waiting.map((item) => card(item, data))
      : empty('Nothing needs you', 'Questions, approvals, blocked agents and failed jobs show up here.'),
    data.closed.length ? el('details', { class: 'card', 'data-id': 'closed' },
      el('summary', {}, 'Closed (' + data.closed.length + ')'), data.closed.map((item) => card(item, data))) : null];
}

const GROUPS = [['decisions', 'Decisions', (t) => t.startsWith('decision.') || t.startsWith('needs.')],
  ['checkpoints', 'Checkpoints', (t) => t === 'checkpoint'], ['artifacts', 'Artifacts', (t) => t === 'artifact'],
  ['tests', 'Tests', (t) => t === 'test'], ['diffs', 'Diffs', (t) => t === 'diff'], ['steps', 'Steps', () => true]];

function summary(payload) {
  const text = payload.summary || payload.title || payload.note || payload.text || payload.path || payload.reason;
  return typeof text === 'string' ? text : JSON.stringify(payload);
}

function line(entry) {
  return el('li', {},
    el('span', { class: 'mute small' }, when(entry.at) + ' \u00b7 ' + [entry.agent, entry.actor && 'by ' + entry.actor]
      .filter(Boolean).join(' ') + ' \u00b7 '),
    el('strong', {}, entry.type), ' ', entry.text,
    entry.removed_by ? el('span', { class: 'mute' }, ' (' + entry.removed_by + ')') : null,
    entry.diff ? el('pre', { class: 'wrap' }, entry.diff) : null);
}

async function transcript(job) {
  const seen = logs.get(job) || [];
  const after = seen.length ? seen[seen.length - 1].seq : 0;
  const data = await api('/api/ledger?job=' + encodeURIComponent(job) + '&after=' + after);
  const events = mergeEvents(logs.get(job) || [], data.events);
  logs.set(job, events);
  const entries = events.map((e) => ({ at: e.occurred_at, type: e.type, agent: e.agent, actor: e.actor,
    text: summary(e.payload), diff: typeof e.payload.diff === 'string' ? e.payload.diff : '', removed_by: e.removed_by }))
    .concat(data.steps).sort((a, b) => a.at - b.at);
  const left = entries.slice();
  const groups = GROUPS.map(([id, title, match]) => {
    const mine = [];
    for (let i = 0; i < left.length;) {
      if (match(left[i].type)) mine.push(...left.splice(i, 1)); else i += 1;
    }
    return mine.length ? el('details', { class: 'card', 'data-id': 'log-' + id },
      el('summary', {}, title + ' (' + mine.length + ')'), el('ul', { class: 'trail' }, mine.map(line))) : null;
  });
  return [
    header('Job ' + job, 'What happened, grouped. Open a group to read it.',
      el('a', { class: 'button', href: '/needs' }, 'Back to Needs you')),
    data.intact ? null : el('div', { class: 'card alert', role: 'alert' }, 'The ledger failed its integrity check.'),
    entries.length ? groups : empty('Nothing recorded for this job.'),
    panel('', el('details', { 'data-id': 'log-raw' }, el('summary', {}, 'Raw log'),
      el('pre', { class: 'wrap' }, JSON.stringify({ events, steps: data.steps }, null, 2))))];
}

export async function needs() {
  const job = new URLSearchParams(location.search).get('job');
  return job ? transcript(job) : list();
}
