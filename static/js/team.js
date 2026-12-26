// The team: add agents, set their limits and fallbacks, and start a team run.
import { api, act, el, me, header, panel, empty, pill, number, notice, refresh } from './core.js';
import { money } from './trail.js';

const keyField = (id) => el('input', { id, type: 'password', autocomplete: 'off', maxlength: 500,
  placeholder: 'paste an API key (optional)' });

function addAgent(presets, keyed) {
  const preset = el('select', { id: 'preset' }, presets.map((p) => el('option', { value: p }, p)));
  const name = el('input', { id: 'agent-name', required: true, maxlength: 40, pattern: '[a-z0-9][a-z0-9\\-]*',
    placeholder: 'e.g. researcher' });
  const key = keyField('agent-key');
  const keyBox = el('span', { class: 'row' }, el('label', { for: 'agent-key' }, 'API key'), key);
  const showKey = () => { keyBox.hidden = !keyed.includes(preset.value); };
  preset.addEventListener('change', showKey);
  showKey();
  return panel('Add an agent', el('form', { class: 'row', onsubmit: act(async () => {
    const agent = name.value;
    await api('/api/hub/agents/' + agent, { preset: preset.value });
    if (!keyBox.hidden && key.value.trim()) await api('/api/hub/agents/' + agent + '/key', { key: key.value });
    key.value = '';
    name.value = '';
    preset.selectedIndex = 0;
    await refresh();
  }) },
    el('label', { for: 'preset' }, 'Kind'), preset, el('label', { for: 'agent-name' }, 'Name'), name, keyBox,
    el('button', { class: 'primary' }, 'Add')),
    el('p', { class: 'mute small' }, 'A saved key stays on this machine and is never shown again. Environment variables also work. ' +
      'demo calls no model. remote is for a worker on another machine.'));
}

function settings(a, keyed) {
  const id = (f) => a.name + '-' + f;
  const input = (f, value, type) => el('input', { id: id(f), type: type || 'text', value: value == null ? '' : value,
    step: type === 'number' ? 'any' : null });
  const fields = {
    model: input('model', a.model), specialty: input('specialty', a.specialty),
    fallbacks: input('fallbacks', a.fallbacks.join(', ')),
    concurrency: input('concurrency', a.concurrency, 'number'),
    per_minute: input('per_minute', a.per_minute, 'number'),
    daily_token_budget: input('daily_token_budget', a.daily_token_budget, 'number'),
    timeout_s: input('timeout_s', a.timeout_s, 'number'),
    price_in: input('price_in', a.price_in, 'number'), price_out: input('price_out', a.price_out, 'number') };
  if (['ollama', 'openai-compatible'].includes(a.preset)) fields.base_url = input('base_url', a.base_url);
  const labels = { model: 'Model', specialty: 'Good at (the orchestrator reads this)',
    fallbacks: 'Fallback agents, in order', concurrency: 'Tasks at once', per_minute: 'Starts per minute',
    daily_token_budget: 'Daily token budget (0 = none)', timeout_s: 'Time limit per try (s, max 299)',
    price_in: '$ per million input tokens', price_out: '$ per million output tokens', base_url: 'API address' };
  const list = el('datalist', { id: id('models') });
  fields.model.setAttribute('list', list.id);
  const save = act(async () => {
    const body = {};
    for (const [key, field] of Object.entries(fields)) {
      const value = field.value.trim();
      if (key === 'fallbacks') body[key] = value.split(',').map((s) => s.trim()).filter(Boolean);
      else if (field.type === 'number') body[key] = value === '' ? (key === 'daily_token_budget' ? 0 : null) : Number(value);
      else body[key] = value;
    }
    await api('/api/hub/agents/' + a.name, body);
    await refresh();
    notice('Saved.');
  });
  const toggle = act(async () => { await api('/api/hub/agents/' + a.name, { enabled: !a.enabled }); await refresh(); });
  const remove = act(async () => {
    if (!confirm('Remove ' + a.name + '? Its queued tasks stay until you cancel them.')) return;
    await api('/api/hub/agents/' + a.name + '/delete', {});
    await refresh();
  });
  const models = act(async () => {
    const found = await api('/api/hub/agents/' + a.name + '/models');
    list.replaceChildren(...found.map((m) => el('option', { value: m })));
    notice(found.length + ' models loaded. Click the Model field to choose.');
  });
  const key = keyField(id('key'));
  const saveKey = act(async () => {
    await api('/api/hub/agents/' + a.name + '/key', { key: key.value });
    await refresh();
    notice(key.value.trim() ? 'Key saved.' : 'Saved key removed.');
    key.value = '';
  });
  const keyForm = keyed.includes(a.preset) ? el('form', { class: 'row', onsubmit: saveKey },
    el('label', { for: id('key') }, 'API key'), key, el('button', {}, 'Save key')) : null;
  return el('details', { 'data-id': a.name }, el('summary', { id: 'sum-' + a.name }, 'Settings'), keyForm,
    el('form', { onsubmit: save },
      el('div', { class: 'fields' }, Object.entries(fields).map(([key, field]) =>
        el('div', {}, el('label', { for: id(key) }, labels[key]), field)), list),
      el('div', { class: 'row' }, el('button', { class: 'primary' }, 'Save'),
        ['openai', 'anthropic'].includes(a.type) ? el('button', { type: 'button', onclick: models }, 'List models') : null,
        el('button', { type: 'button', onclick: toggle }, a.enabled ? 'Pause' : 'Resume'),
        el('button', { type: 'button', class: 'danger', onclick: remove }, 'Remove'))));
}

const card = (a, keyed) => el('section', { class: 'card' },
  el('div', { class: 'row spread' }, el('h2', {}, a.name), pill(a.status)),
  el('p', { class: 'mute small' }, a.preset + (a.model ? ' \u00b7 ' + a.model : '')),
  el('p', {}, a.running + ' running \u00b7 ' + a.queued + ' queued \u00b7 ' + number(a.done) + ' done \u00b7 ' + a.dead + ' failed'),
  el('p', { class: 'small' }, number(a.tokens_today) + ' tokens in 24h' +
    (a.daily_token_budget ? ' of ' + number(a.daily_token_budget) : '') +
    (a.price_in === 0 && a.price_out === 0 ? ' \u00b7 free' : a.price_in == null ? '' : ' \u00b7 ' + money(a.price_in) + '/M in')),
  a.key_needed && !a.key_set ? el('p', { class: 'warn-text small' }, 'No API key found.') : null,
  a.last_error ? el('p', { class: 'warn-text small' }, 'Last error: ' + a.last_error) : null,
  el('p', {}, el('a', { href: '/chat?agent=' + a.name }, 'Chat \u2192')),
  me.role === 'admin' ? settings(a, keyed) : null);

function startRun(agents) {
  const names = agents.map((a) => a.name);
  const select = (id, extra) => el('select', { id }, extra.concat(names).map((n) =>
    el('option', { value: n === 'none' ? '' : n }, n)));
  const goal = el('textarea', { id: 'goal', rows: 3, required: true, maxlength: 20000,
    placeholder: 'e.g. Compare three ways to add caching to our API and recommend one' });
  const boss = select('boss', []), judge = select('judge', ['none']);
  const rounds = el('select', { id: 'rounds' }, ['1', '2', '3', '0'].map((n) => el('option', { value: n }, n)));
  const workers = names.map((n) => el('input', { type: 'checkbox', id: 'w-' + n, value: n }));
  const start = act(async () => {
    const chosen = workers.filter((w) => w.checked).map((w) => w.value);
    if (!chosen.length) throw new Error('Tick at least one worker.');
    const run = await api('/api/hub/runs', { goal: goal.value, orchestrator: boss.value, workers: chosen,
      judge: judge.value, max_rounds: Number(rounds.value) });
    location.assign('/activity?run=' + run.id);
  });
  return panel('Give the team a goal',
    el('p', { class: 'mute small' }, 'The orchestrator splits the goal, workers run the steps in parallel, ' +
      'the orchestrator combines the results, and the judge checks them.'),
    el('form', { onsubmit: start },
      el('label', { for: 'goal' }, 'Goal'), goal,
      el('div', { class: 'fields' },
        el('div', {}, el('label', { for: 'boss' }, 'Orchestrator'), boss),
        el('div', {}, el('label', { for: 'judge' }, 'Judge'), judge),
        el('div', {}, el('label', { for: 'rounds' }, 'Revisions the judge may ask for'), rounds)),
      el('fieldset', {}, el('legend', {}, 'Workers'), workers.map((w) =>
        el('label', { class: 'switch' }, w, ' ' + w.value))),
      el('div', { class: 'row' }, el('button', { class: 'primary' }, 'Start run'))));
}

export async function team() {
  const state = await api('/api/hub/state');
  return [
    header('Team', 'Any agent can orchestrate, work or judge. Local and cloud agents mix freely.'),
    state.problems.length ? el('div', { class: 'card alert' }, el('h2', {}, 'hub.json problems'),
      el('ul', {}, state.problems.map((p) => el('li', {}, p)))) : null,
    state.agents.length ? startRun(state.agents)
      : empty('No agents yet', 'Add one below. The demo preset needs no key.'),
    me.role === 'admin' ? addAgent(state.presets, state.keyed) : null,
    el('div', { class: 'halves' }, state.agents.map((a) => card(a, state.keyed)))];
}
