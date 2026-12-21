// Command page: type or speak abort, modify, update and status commands.
import { api, act, el, header, panel, table, empty, pill, refresh, when, notice } from './core.js';

const log = [];          // this tab only: { who, text }
let pending = null;      // previewed command waiting for Confirm
let channel = 'chat';
let listening = null;    // active SpeechRecognition, if any

const say = (who, text) => { log.push({ who, text }); if (log.length > 30) log.shift(); };

async function send(extra) {
  const request = extra || { text: document.getElementById('command-text').value.trim(), channel };
  if (!request.text) return;
  if (!extra) { say('you', request.text); pending = null; }
  try {
    const result = await api('/api/command', request);
    say('system', result.reply);
    pending = result.done ? null : { ...request, confirm: true, task_id: result.task.id };
  } catch (e) {
    pending = null;
    say('system', e.message);
  }
  const input = document.getElementById('command-text');
  if (input && !extra) input.value = '';
  channel = 'chat';
  await refresh();
}

function listen() {
  const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (listening) { listening.stop(); return; }
  const rec = new Speech();
  rec.lang = navigator.language || 'en-US';
  rec.interimResults = false;
  rec.onresult = (event) => {
    const input = document.getElementById('command-text');
    input.value = event.results[0][0].transcript;
    channel = 'voice';
    send().catch((e) => notice(e.message, true));
  };
  rec.onerror = (event) => notice('Voice input failed: ' + event.error + '. Type the command instead.', true);
  rec.onend = () => { listening = null; refresh(); };
  rec.start();
  listening = rec;
  refresh();
}

function composer() {
  const voice = Boolean(window.SpeechRecognition || window.webkitSpeechRecognition);
  return panel('Command',
    el('ol', { class: 'chat', 'aria-live': 'polite', 'aria-label': 'Conversation' },
      log.map((m) => el('li', { class: m.who },
        el('span', { class: 'sr-only' }, m.who === 'you' ? 'You: ' : 'System: '), m.text))),
    log.length ? null : el('p', { class: 'mute small' }, 'For example: abort latest, or update latest: use the new dataset.'),
    pending ? el('div', { class: 'row' },
      el('button', { type: 'button', id: 'command-confirm', class: 'primary',
        onclick: act(() => send(pending)) }, 'Confirm'),
      el('button', { type: 'button', id: 'command-dismiss',
        onclick: () => { pending = null; say('system', 'Dismissed. Nothing changed.'); refresh(); } }, 'Dismiss')) : null,
    el('form', { class: 'row', onsubmit: act(() => send()) },
      el('label', { class: 'sr-only', for: 'command-text' }, 'Command'),
      el('input', { id: 'command-text', maxlength: 600, autocomplete: 'off', placeholder: 'abort, modify, update or status' }),
      el('button', { class: 'primary' }, 'Send'),
      el('button', { type: 'button', id: 'command-voice', disabled: !voice, 'aria-pressed': String(Boolean(listening)),
        onclick: act(async () => listen()) }, listening ? 'Stop listening' : 'Speak')),
    el('p', { class: 'mute small' }, voice
      ? 'Voice uses your browser speech service, which may send audio to the browser vendor. Changes always need Confirm.'
      : 'This browser has no speech recognition. Typing works the same way.'));
}

export async function command() {
  const [feed, tasks] = await Promise.all([api('/api/orchestrator'), api('/api/tasks')]);
  const open = tasks.filter((t) => !t.demo && (t.status === 'queued' || t.status === 'leased'));
  return [
    header('Command', 'Stop, change or update running work by chat or voice.'),
    composer(),
    panel('Open tasks', table('Open tasks', ['Id', 'Title', 'Agent', 'Status'],
      open.map((t) => [el('code', {}, t.id.slice(0, 13)), t.title, t.agent, pill(t.status)]),
      empty('No open tasks', 'Queue one on the Observability page.'))),
    panel('Orchestrator feed', table('Orchestrator feed', ['When', 'Action', 'Task', 'Detail', 'Via'],
      feed.notices.slice(-20).reverse().map((n) => [when(n.ts), n.action, el('code', {}, n.task.slice(0, 13)),
        n.value, n.channel]),
      empty('No commands yet', 'Confirmed commands appear here and at GET /api/orchestrator.'))),
  ];
}
