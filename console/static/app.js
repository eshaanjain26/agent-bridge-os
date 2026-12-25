"use strict";
// All data is inserted as text nodes, never as HTML.
const $ = (id) => document.getElementById(id);
const PAGE = 50;
let offset = 0;
let seq = 0;
// Only the latest job open may render. A newer open, a view change or a sign-out makes older
// ones stale.
let openSeq = 0;
let shown = "";

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  node.append(...kids.flat().filter((k) => k != null));
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Bridge-Console": "1" },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "api/login") showLogin();
  if (!response.ok) throw new Error(data.error || `request failed (${response.status})`);
  return data;
}

function showLogin() {
  openSeq++;
  $("app").hidden = true;
  $("login").hidden = false;
  if ($("detail").open) $("detail").close();
}

const age = (secs) => secs == null ? "" : secs < 90 ? `${Math.round(secs)}s`
  : secs < 5400 ? `${Math.round(secs / 60)}m` : secs < 172800 ? `${Math.round(secs / 3600)}h`
  : `${Math.round(secs / 86400)}d`;
const since = (ts) => ts ? `${age(Date.now() / 1000 - ts)} ago` : "";
const badge = (status) => el("span", { class: `badge ${status}` }, status);

function table(heads, rows, empty) {
  if (!rows.length) return el("p", { class: "empty" }, empty);
  return el("div", { class: "scroll", "data-focus": "table", "data-table": heads.join("|") }, el("table", {},
    el("thead", {}, el("tr", {}, heads.map((h) => el("th", {}, h)))),
    el("tbody", {}, rows.map((cells) => el("tr", {}, cells.map((c) => el("td", {}, c)))))));
}

const jobLink = (id) => el("button",
  { type: "button", class: "link", "data-focus": `job:${id}`, onclick: () => openJob(id) }, id);

async function overview() {
  const d = await api("api/overview");
  $("bridge-state").textContent = d.bridge.up ? "bridge up" : "bridge DOWN";
  $("bridge-state").className = d.bridge.up ? "up" : "down";
  const tile = (label, value, warn) => el("div", { class: warn && value ? "tile warn" : "tile" },
    el("b", {}, String(value)), el("span", {}, label));
  const max = Math.max(1, ...d.hours_24h.map((h) => h.ok + h.failed));
  const svg = (tag, attrs, ...kids) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    node.append(...kids);
    return node;
  };
  const rects = d.hours_24h.flatMap((h, i) => {
    const bad = (h.failed / max) * 100;
    const good = (h.ok / max) * 100;
    const bar = (kind, y, height) => svg("rect", { class: kind, x: i * 10 + 1, y, width: 8, height },
      svg("title", {}, `${23 - i}h ago: ${h.ok} ok, ${h.failed} failed`));
    return [bar("bar-bad", 100 - bad, bad), bar("bar-ok", 100 - bad - good, good)];
  });
  const chart = svg("svg", { class: "bars", viewBox: "0 0 240 100", preserveAspectRatio: "none",
    role: "img", "aria-label": "Finished jobs per hour" }, ...rects);
  const summary = `Bridge ${d.bridge.up ? "up" : "DOWN"}. ${d.counts.running} running, ` +
    `${d.counts.queued} queued, ${d.counts.waiting} waiting, ${d.counts.dead_letter} dead letters.`;
  return Object.assign([
    d.actions_disabled ? el("p", { class: "empty" }, `Actions off: ${d.actions_disabled}`) : null,
    el("div", { class: "tiles" },
      tile("running", d.counts.running), tile("queued", d.counts.queued), tile("waiting", d.counts.waiting),
      tile("queue depth", d.queue_depth), tile("oldest queued", age(d.oldest_queued_secs)),
      tile("dead letters", d.counts.dead_letter, true), tile("stale parents", d.stale_parents, true),
      tile("expired leases", d.expired_leases, true), tile("ok, all time", d.counts.ok)),
    el("h2", {}, "Finished per hour, last 24h (ok and failed)"),
    chart,
    el("h2", {}, "Dead-letter reasons"),
    table(["Reason", "Jobs"], Object.entries(d.dead_letter_reasons).sort((a, b) => b[1] - a[1])
      .map(([k, v]) => [k, String(v)]), "No dead letters."),
  ], { summary });
}

async function jobs(status) {
  const params = new URLSearchParams({ limit: PAGE, offset, q: $("search").value,
    agent: $("agent").value.trim(), status });
  const d = await api(`api/jobs?${params}`);
  const turn = (step) => () => { offset = Math.max(0, offset + step); render(); };
  return Object.assign([
    table(["Job", "Agent", "Kind", "Status", "Age", "Tries", "Summary"], d.jobs.map((j) => [
      jobLink(j.id), j.agent, j.kind, badge(j.status), since(j.created_at),
      `${j.attempts}/${j.max_attempts}`, j.error && j.status === "dead_letter" ? j.error : j.summary,
    ]), "No matching jobs."),
    el("p", { class: "pager" },
      el("button", { type: "button", "data-focus": "newer", disabled: offset === 0 ? "" : false,
        onclick: turn(-PAGE) }, "Newer"),
      ` ${d.total ? offset + 1 : 0}-${Math.min(offset + PAGE, d.total)} of ${d.total} `,
      el("button", { type: "button", "data-focus": "older", disabled: offset + PAGE >= d.total ? "" : false,
        onclick: turn(PAGE) }, "Older")),
  ], { summary: `${d.total} matching jobs.` });
}

async function agents() {
  const d = await api("api/agents");
  return Object.assign([table(
    ["Agent", "Runner", "Running", "Queued", "OK 24h", "Dead 24h", "Avg ok run", "Last activity"],
    d.agents.map((a) => [
      a.agent,
      !d.bridge_up ? "bridge down" : a.binary_found ? "ready" : a.configured ? "binary missing" : "not configured",
      String(a.running || 0), String(a.queued || 0), String(a.ok_24h || 0), String(a.dead_letter_24h || 0),
      age(a.avg_ok_secs), since(a.last_activity),
    ]), "No agents yet.")],
    { summary: `${d.agents.length} agents${d.bridge_up ? "" : ", bridge down"}.` });
}

async function stale() {
  const d = await api("api/stale-parents");
  return Object.assign([table(["Parent", "Agent", "Status", "Age", "Chunks"], d.parents.map((p) => [
    jobLink(p.id), p.agent, badge(p.status), age(p.age_secs),
    Object.entries(p.children).map(([k, v]) => `${v} ${k}`).join(", ") || "none",
  ]), "No parents older than one hour are waiting.")], { summary: `${d.parents.length} stale parents.` });
}

const VIEWS = { overview, agents, stale, jobs: () => jobs(""), queue: () => jobs("active"),
  dead: () => jobs("dead_letter") };

// Writing the same text into a live region can make a screen reader repeat it.
function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

// A refresh replaces the view's nodes, so put table scroll and focus back on the matching new
// nodes. If the focused one is gone or disabled, focus stays on the view, not the page.
function swap(nodes, sameView) {
  const view = $("view");
  const active = document.activeElement;
  const key = active && view.contains(active) ? active.getAttribute("data-focus") : null;
  const tables = () => [...view.querySelectorAll("[data-table]")];
  const scrolled = new Map(sameView
    ? tables().map((t) => [t.getAttribute("data-table"), t.scrollLeft]) : []);
  view.replaceChildren(...nodes);
  for (const t of tables()) t.scrollLeft = scrolled.get(t.getAttribute("data-table")) || 0;
  if (!key) return;
  const match = [...view.querySelectorAll("[data-focus]")].find((n) => n.getAttribute("data-focus") === key);
  const target = match && match.getAttribute("disabled") === null ? match : view;
  target.focus({ preventScroll: true });
}

function markCurrent(name) {
  for (const link of document.querySelectorAll("nav a")) {
    if (link.getAttribute("href") === `#${name}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

async function render() {
  const name = VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : "overview";
  const mine = ++seq;
  $("filters").hidden = !["jobs", "queue", "dead"].includes(name);
  markCurrent(name);
  try {
    const nodes = await VIEWS[name]();
    if (mine !== seq) return;
    swap(nodes.filter(Boolean), name === shown);
    shown = name;
    $("app").hidden = false;
    $("login").hidden = true;
    setText($("summary"), nodes.summary);
    if ($("notice").className === "down") $("notice").textContent = "";
  } catch (error) {
    if ($("notice").textContent !== error.message) notice(error.message, true);
  }
}

function notice(text, bad) {
  $("notice").textContent = text;
  $("notice").className = bad ? "down" : "up";
}

// Failed Cancels, Retries and job opens have their own line, which a refresh never touches. An
// open failure is cleared by a job that opens. A failed Cancel or Retry is cleared by a success
// from the same job open or a later one. One that returned late (after a newer open or view
// change) is kept beside the others until a success for the same job and action. Dismiss and a
// new sign-in clear the line. So does a view change, except for a late failure that only
// arrived under an open dialog.
let openError = "";
let actError = { text: "", from: 0 };
const lateErrors = new Map();
// The line was written under an open dialog, where it is not announced.
let covered = false;

function drawErrors() {
  const text = [actError.text, ...[...lateErrors.values()].map((e) => e.text), openError]
    .filter(Boolean).join("; ");
  covered = $("detail").open && text !== "";
  $("action-error").textContent = text;
  $("dismiss-error").hidden = !text;
}

function clearErrors(keepUnseen) {
  openError = "";
  actError = { text: "", from: 0 };
  for (const [key, late] of lateErrors) if (!(keepUnseen && late.unseen)) lateErrors.delete(key);
  drawErrors();
}

// `from` is the job open that drew the button.
async function act(id, action, from) {
  const question = action === "cancel" ? `Cancel ${id}? A running job is stopped by the bridge.`
    : `Run ${id} again as a new job?`;
  if (!window.confirm(question)) return;
  const key = `${action} ${id}`;
  try {
    const d = await api(`api/jobs/${encodeURIComponent(id)}/${action}`, {});
    lateErrors.delete(key);
    // A late success must not clear a failure from a newer job open.
    if (actError.from <= from) actError = { text: "", from: 0 };
    drawErrors();
    notice(action === "cancel" ? `${id}: ${d.outcome}` : `Retry job: ${d.id} (${d.duplicate ? "already submitted" : d.status})`);
  } catch (error) {
    notice("");
    const text = `${action === "cancel" ? "Cancel" : "Retry"} ${id} failed: ${error.message}`;
    // One job and action has one message, from its newest attempt.
    if (from === openSeq) {
      lateErrors.delete(key);
      actError = { key, text, from };
    } else if (!(actError.key === key && actError.from > from) && !(lateErrors.get(key)?.from > from)) {
      if (actError.key === key) actError = { text: "", from: 0 };
      lateErrors.set(key, { text, from, unseen: $("detail").open });
    }
    drawErrors();
  }
  // A newer open means the dialog shows another job, or is about to, so leave it and its focus.
  if (from === openSeq) $("detail").close();
  render();
}

// The job link that opened the dialog. A refresh can replace that button while the job loads,
// so the browser has nothing to return focus to on close.
let opener = null;

async function openJob(id) {
  const mine = ++openSeq;
  const fromDialog = $("detail").open;
  if (!fromDialog) opener = id;
  // Also stale if the link was in the dialog and the dialog has closed since. This reads
  // `open` because the close event can arrive after the response.
  const stale = () => mine !== openSeq || (fromDialog && !$("detail").open);
  let j;
  try { j = await api(`api/jobs/${encodeURIComponent(id)}`); }
  catch (error) {
    if (stale()) return;
    // The line is behind the dialog, so close it when a parent or chunk link fails.
    $("detail").close();
    openError = `Open ${id} failed: ${error.message}`;
    drawErrors();
    return;
  }
  if (stale()) return;
  if (openError) {
    openError = "";
    drawErrors();
  }
  const block = (title, text) => text ? [el("h3", {}, title), el("pre", {}, text)] : [];
  const button = (label, action) => el("button", { type: "button", onclick: () => act(j.id, action, mine) }, label);
  const close = el("button", { type: "button", onclick: () => $("detail").close() }, "Close");
  $("detail").replaceChildren(...[
    el("h2", {}, j.id, " ", badge(j.status)),
    el("p", {}, `${j.agent} · ${j.kind} · attempts ${j.attempts}/${j.max_attempts} · created ${since(j.created_at)}`),
    j.cancel_pending ? el("p", {}, "Cancel requested, waiting for the runner to stop.") : null,
    el("p", { class: "actions" },
      j.can_cancel ? button("Cancel job", "cancel") : null,
      j.can_retry ? button("Retry job", "retry") : null,
      close),
    j.can_retry || !["dead_letter", "cancelled"].includes(j.status) ? null
      : el("p", { class: "empty" }, `Retry blocked: ${j.retry_refusal}`),
    j.parent_id ? el("p", {}, "Parent: ", jobLink(j.parent_id)) : null,
    j.children.length ? table(["Chunk", "Job", "Status"],
      j.children.map((c) => [String(c.chunk_index), jobLink(c.id), badge(c.status)]), "") : null,
    ...block("Instruction", j.instruction),
    ...block("Error", j.error),
    ...block("Result", j.result ? JSON.stringify(j.result, null, 2) : ""),
    ...block("Payload", JSON.stringify(j.payload, null, 2)),
    el("h3", {}, "Events"),
    table(["When", "Event", "Detail"], j.events.map((e) => [since(e.ts), e.event, e.detail]), "No events."),
  ].filter(Boolean));
  if (!$("detail").open) $("detail").showModal();
  // A parent or chunk link was just replaced, so put focus back inside the dialog.
  else close.focus();
}

$("detail").addEventListener("close", () => {
  for (const late of lateErrors.values()) late.unseen = false;
  // Write the line again now that the dialog no longer hides it, so it is announced.
  if (covered) {
    covered = false;
    const line = $("action-error");
    const text = line.textContent;
    line.textContent = text;
  }
  const active = document.activeElement;
  // Leave focus alone if the browser already returned it somewhere outside the dialog.
  if (active && active !== document.body && !$("detail").contains(active)) return;
  const link = [...$("view").querySelectorAll("[data-focus]")]
    .find((n) => n.getAttribute("data-focus") === `job:${opener}`);
  (link || $("view")).focus({ preventScroll: true });
});

$("login").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await api("api/login", { token: $("token").value });
    $("token").value = "";
    $("login-error").textContent = "";
    clearErrors();
    render();
  } catch (error) {
    $("login-error").textContent = error.message;
  }
});
$("dismiss-error").addEventListener("click", () => {
  clearErrors();
  $("view").focus({ preventScroll: true });
});
$("logout").addEventListener("click", async () => { await api("api/logout", {}).catch(() => {}); showLogin(); });
$("filters").addEventListener("submit", (event) => event.preventDefault());
$("filters").addEventListener("input", () => { offset = 0; render(); });
// Back and Forward work under an open dialog and during a job open. Neither belongs to the new view.
window.addEventListener("hashchange", () => {
  openSeq++;
  // Before the close, which marks late failures as seen.
  clearErrors(true);
  if ($("detail").open) $("detail").close();
  offset = 0;
  notice("");
  render();
});
setInterval(() => { if (!$("app").hidden && !$("detail").open && !document.hidden) render(); }, 5000);
render();
