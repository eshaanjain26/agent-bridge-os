// Setup wizard: one agent at a time, four steps each.
// The chosen agent lives in the URL (?agent=codex) so it can be linked and reloaded.
import { api, act, el, header, notice, pill, refresh, when } from './core.js';

const LIMIT_LABELS = {
  max_concurrent: 'Tasks at once',
  lease_seconds: 'Lease length (seconds)',
  max_attempts: 'Attempts before failing',
  daily_token_budget: 'Daily token budget (0 = none)' };

function goTo(id) {
  history.replaceState(null, '', '/setup?agent=' + id);
  notice('');
  refresh();
}

function keyPanel(a) {
  const input = el('input', { id: 'key', type: 'password', autocomplete: 'off', spellcheck: 'false' });
  // confirmText: ask first for actions that cannot be undone.
  const send = (path, body, confirmText) => act(async () => {
    if (confirmText && !confirm(confirmText)) return;
    const r = await api('/api/agents/' + a.id + path, body ? body() : {});
    input.value = '';
    await refresh();
    notice(r.deleted ? 'Key removed.' : (r.saved === false ? 'Not saved. ' : r.saved ? 'Saved. ' : '') +
      (r.detail || ''), r.saved === false || r.check === 'invalid');
  });
  const button = (label, onclick, cls) => el('button', { type: 'button', class: cls || null, onclick }, label);
  const typed = (extra) => () => Object.assign({ key: input.value }, extra);

  return el('div', {},
    el('p', {}, a.key_set
      ? 'Stored: ' + a.key_masked + ' (saved ' + when(a.key_updated) + ')'
      : 'No key stored. A key is optional if the CLI is signed in.'),
    a.key_rotate_due ? el('p', { class: 'warn-text' }, 'This key is ' + a.key_age_days + ' days old. Consider rotating it.') : null,
    el('label', { for: 'key' }, a.key_set ? 'New API key' : 'API key'), input,
    el('div', { class: 'row' },
      a.key_set
        ? [button('Test and rotate', send('/key/rotate', typed()), 'primary'),
           button('Force replace', send('/key/rotate', typed({ force: true }),
             'Replace the key without a passing test?'))]
        : [button(a.can_validate ? 'Test and save' : 'Save', send('/key', typed({ live: a.can_validate })), 'primary'),
           a.can_validate ? button('Save without testing', send('/key', typed())) : null]),
    a.key_set ? el('div', { class: 'row' },
      a.can_validate ? button('Test stored key', send('/key/validate')) : null,
      button('Delete key', send('/key/delete', null, 'Delete the stored key for ' + a.name + '?'), 'danger')) : null,
    el('p', { class: 'mute small' }, a.can_validate
      ? 'Testing sends the key to ' + a.vendor + ' only. Keys stay on this machine.'
      : 'No live test exists for this agent, so only the format is checked. Rotation needs Force replace.'));
}

function settingsForm(a) {
  const enabled = el('input', { id: 'enabled', type: 'checkbox', checked: a.enabled,
    onchange: act(async () => { await api('/api/agents/' + a.id, { enabled: enabled.checked }); await refresh(); }) });
  const model = el('input', { id: 'model', value: a.model, maxlength: 80, placeholder: 'optional' });
  const fallbacks = el('input', { id: 'fallbacks', value: a.fallbacks.join(', '), placeholder: 'e.g. claude, openrouter' });
  const limits = Object.entries(a.limits).map(([name, value]) => [name,
    el('input', { id: name, type: 'number', required: true, value,
      min: name === 'daily_token_budget' ? 0 : 1 })]);
  const field = (id, label, input) => el('div', {}, el('label', { for: id }, label), input);
  const save = act(async () => {
    await api('/api/agents/' + a.id, {
      model: model.value,
      fallbacks: fallbacks.value.split(',').map((s) => s.trim()).filter(Boolean),
      limits: Object.fromEntries(limits.map(([name, input]) => [name, Number(input.value)])) });
    await refresh();
    notice('Saved.');
  });
  return el('form', { onsubmit: save },
    el('label', { class: 'switch' }, enabled, ' Enabled'),
    el('div', { class: 'fields' },
      field('model', 'Model', model),
      field('fallbacks', 'Fallback agents, in order', fallbacks),
      limits.map(([name, input]) => field(name, LIMIT_LABELS[name] || name, input))),
    el('div', { class: 'row' }, el('button', { class: 'primary' }, 'Save settings')));
}

const stepBox = (n, title, done, ...body) => el('section', { class: 'card step' + (done ? ' done' : '') },
  el('h2', {}, el('span', { class: 'num', 'aria-hidden': 'true' }, done ? '\u2713' : String(n)), title), body);

export async function setup() {
  const agents = await api('/api/agents');
  const wanted = new URLSearchParams(location.search).get('agent');
  const index = Math.max(0, agents.findIndex((x) => x.id === wanted));
  const a = agents[index];
  const done = agents.filter((x) => x.enabled && x.ready).length;
  const move = (to, label) => el('button', { type: 'button', disabled: !agents[to],
    onclick: () => goTo(agents[to].id) }, label);
  return [
    header('Setup wizard', 'Work through each agent. Skip any you do not use.'),
    el('div', { class: 'progress-line' },
      el('progress', { max: agents.length, value: done, 'aria-label': 'Agents ready' }),
      el('span', { class: 'mute' }, done + ' of ' + agents.length + ' agents enabled and ready')),
    el('nav', { class: 'steps', 'aria-label': 'Choose an agent' }, agents.map((x) =>
      el('button', { type: 'button', id: 'pick-' + x.id, class: x.id === a.id ? 'on' : '',
        'aria-current': x.id === a.id ? 'step' : null, onclick: () => goTo(x.id) },
        (x.enabled && x.ready ? '\u2713 ' : '') + x.name))),
    el('div', { class: 'agent-title' }, el('h2', {}, a.name), el('span', { class: 'mute' }, a.vendor), pill(a.status)),
    stepBox(1, 'Detect', a.cli_found, el('p', {}, a.cli_found
      ? 'CLI found at ' + a.cli_path + '. Sign-in is not verified from here.'
      : 'CLI not found on this machine.')),
    stepBox(2, 'Install and sign in', false,
      el('ul', {}, a.install.concat(a.signin).map((s) => el('li', {}, s))),
      a.docs ? el('p', {}, el('a', { href: a.docs, target: '_blank', rel: 'noreferrer' }, 'Vendor docs (opens a new tab)')) : null),
    stepBox(3, 'API key', a.key_set, keyPanel(a)),
    stepBox(4, 'Enable and set limits', a.enabled, settingsForm(a)),
    el('div', { class: 'row spread' }, move(index - 1, '\u2190 Back'),
      index === agents.length - 1
        ? el('a', { class: 'button primary', href: '/dashboard' }, 'Finish')
        : move(index + 1, 'Next agent \u2192'))];
}
