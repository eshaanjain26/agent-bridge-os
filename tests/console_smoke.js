"use strict";
// Runs console/static/app.js in a stub DOM against a running console server.
// Usage: node console_smoke.js <base url> <token> <static dir>
// Checks script behaviour only. It does not check layout, CSS or browser policy.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const [base, token, dir] = process.argv.slice(2);

class Node {
  constructor(tag) {
    Object.assign(this, { tag, children: [], attrs: {}, listeners: {}, hidden: false, open: false,
      value: "", className: "", scrollLeft: 0, writes: 0 });
  }
  setAttribute(key, value) { this.attrs[key] = String(value); }
  getAttribute(key) { return this.attrs[key] ?? null; }
  removeAttribute(key) { delete this.attrs[key]; }
  contains(other) { return other === this || this.children.some((c) => c instanceof Node && c.contains(other)); }
  querySelectorAll(selector) {
    assert.match(selector, /^\[data-(focus|table)\]$/);
    const name = selector.slice(1, -1);
    const kids = this.children.filter((c) => c instanceof Node);
    return kids.flatMap((c) => [...(name in c.attrs ? [c] : []), ...c.querySelectorAll(selector)]);
  }
  focus() { context.document.activeElement = this; }
  addEventListener(type, fn) { this.listeners[type] = fn; }
  append(...kids) { this.children.push(...kids.map((k) => k instanceof Node ? k : String(k))); }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  get textContent() { return this.children.map((c) => c instanceof Node ? c.textContent : c).join(""); }
  set textContent(value) { this.writes++; this.children = [String(value)]; }
  showModal() { this.open = true; }
  close() {
    if (!this.open) return;
    this.open = false;
    this.listeners.close?.();
  }
  all(tag) {
    const kids = this.children.filter((c) => c instanceof Node);
    return kids.flatMap((c) => [...(c.tag === tag ? [c] : []), ...c.all(tag)]);
  }
}

// Only ids that exist in index.html resolve, so a mistyped id fails here.
const ids = {};
const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
for (const [, tag, rest] of html.matchAll(/<(\w+)([^>]*\sid="[^"]+"[^>]*)>/g)) {
  const node = new Node(tag);
  node.hidden = /\shidden(\s|$)/.test(rest);
  ids[rest.match(/\sid="([^"]+)"/)[1]] = node;
}

const links = [...html.matchAll(/<a href="(#[^"]+)"/g)].map(([, href]) => {
  const link = new Node("a");
  link.setAttribute("href", href);
  return link;
});
const current = () => links.filter((l) => l.getAttribute("aria-current") === "page")
  .map((l) => l.getAttribute("href"));

let tick;
let cookie = "";
let pending = 0;
const requests = [];
const windowListeners = {};
const errors = [];
process.on("unhandledRejection", (error) => errors.push(error));

const context = {
  URLSearchParams,
  location: { hash: "" },
  setInterval: (fn) => { tick = fn; },
  document: {
    hidden: false,
    activeElement: null,
    body: new Node("body"),
    querySelectorAll: (selector) => selector === "nav a" ? links : [],
    getElementById: (id) => ids[id] || null,
    createElement: (tag) => new Node(tag),
    createElementNS: (_ns, tag) => new Node(tag),
  },
  window: { addEventListener: (type, fn) => { windowListeners[type] = fn; }, confirm: () => true },
  fetch: async (url, options = {}) => {
    pending++;
    requests.push(url);
    try {
      const response = await fetch(`${base}/${url}`,
        { ...options, headers: { ...options.headers, Cookie: cookie } });
      const set = response.headers.get("set-cookie");
      if (set) cookie = set.split(";")[0];
      const text = await response.text();
      return { status: response.status, ok: response.ok, json: async () => JSON.parse(text) };
    } finally {
      pending--;
    }
  },
};

async function settle() {
  for (let quiet = 0; quiet < 5;) {
    await new Promise((resolve) => setTimeout(resolve, 10));
    quiet = pending ? 0 : quiet + 1;
  }
}

const view = () => ids.view.textContent;
const button = (root, label) => root.all("button").find((b) => b.textContent === label);
const fire = async (node, type) => {
  await node.listeners[type]({ preventDefault() {} });
  await settle();
};
const go = async (name) => {
  context.location.hash = `#${name}`;
  windowListeners.hashchange();
  await settle();
  assert.equal(ids.notice.textContent, "", `${name} showed an error`);
};

async function main() {
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(dir, "app.js"), "utf8"), context, { filename: "app.js" });
  await settle();
  assert.equal(ids.login.hidden, false, "signed-out visit shows the login form");
  assert.equal(ids.app.hidden, true);

  ids.token.value = "wrong";
  await fire(ids.login, "submit");
  assert.equal(ids["login-error"].textContent, "wrong token");

  ids.token.value = token;
  await fire(ids.login, "submit");
  assert.equal(ids.app.hidden, false, "app shows after sign in");
  assert.equal(ids.login.hidden, true);
  assert.equal(ids["bridge-state"].textContent, "bridge up");
  assert.match(view(), /dead letters/);
  assert.equal(ids.view.all("rect").length, 48);
  assert.equal(links.length, 6);
  assert.deepEqual(current(), ["#overview"], "default view is marked current");

  const expected = { jobs: /dead-safe/, queue: /live/, agents: /claude.*ready/, dead: /dead-send/,
    stale: /parent/, overview: /Dead-letter reasons/ };
  for (const [name, pattern] of Object.entries(expected)) {
    await go(name);
    assert.match(view(), pattern, name);
    assert.deepEqual(current(), [`#${name}`], name);
    assert.equal(ids.filters.hidden, !["jobs", "queue", "dead"].includes(name), name);
  }

  await go("jobs");
  assert.match(view(), /<b>x<\/b>/, "markup in an instruction stays text");
  assert.equal(ids.view.all("b").length, 0);

  const refresh = async () => { tick(); await settle(); };
  const before = button(ids.view, "dead-safe");
  before.focus();
  await refresh();
  const after = button(ids.view, "dead-safe");
  assert.notEqual(after, before, "refresh replaced the nodes");
  assert.equal(context.document.activeElement, after, "focus follows the same job");
  after.setAttribute("data-focus", "job:gone");
  await refresh();
  assert.equal(context.document.activeElement, ids.view, "a vanished row leaves focus on the view");
  button(ids.view, "Newer").focus();
  await refresh();
  assert.equal(context.document.activeElement, ids.view, "a disabled button is not focused");
  ids.search.focus();
  await refresh();
  assert.equal(context.document.activeElement, ids.search, "focus outside the view is untouched");

  // Only the summary is a live region, and it is written only when its text changes.
  assert.doesNotMatch(html.match(/<main[^>]*>/)[0], /aria-live|role=/);
  assert.match(html, /<p id="summary"[^>]*role="status"/);
  assert.match(ids.summary.textContent, /^\d+ matching jobs\.$/);
  const writes = ids.summary.writes;
  await refresh();
  assert.equal(ids.summary.writes, writes, "unchanged summary is not rewritten");
  await go("overview");
  assert.match(ids.summary.textContent, /^Bridge up\. \d+ running/);
  assert.equal(ids.summary.writes, writes + 1);

  // A repeated refresh error is announced once.
  const realFetch = context.fetch;
  context.fetch = async () => { throw new Error("offline"); };
  await refresh();
  const errorWrites = ids.notice.writes;
  await refresh();
  assert.equal(ids.notice.textContent, "offline");
  assert.equal(ids.notice.writes, errorWrites, "same error is not rewritten");
  context.fetch = realFetch;
  await refresh();
  assert.equal(ids.notice.textContent, "");

  // Horizontal scroll survives a refresh, but does not carry to another view.
  await go("jobs");
  const scroller = () => ids.view.querySelectorAll("[data-table]")[0];
  const old = scroller();
  old.scrollLeft = 120;
  await refresh();
  assert.notEqual(scroller(), old);
  assert.equal(scroller().scrollLeft, 120, "table scroll is kept");
  await go("queue");
  assert.equal(scroller().scrollLeft, 0, "same columns in another view start at the left");
  await go("jobs");

  const open = async (id) => {
    await fire(button(ids.view, id), "click");
    assert.equal(ids.detail.open, true, id);
    return ids.detail.textContent;
  };
  assert.match(await open("dead-unmarked"), /Retry blocked: payload is not marked/);
  assert.equal(button(ids.detail, "Retry job"), undefined);

  assert.doesNotMatch(await open("dead-safe"), /hunter2/);
  await fire(button(ids.detail, "Retry job"), "click");
  assert.equal(ids.notice.textContent, "Retry job: new-job (queued)");
  assert.equal(ids.detail.open, false);

  await open("live");
  await fire(button(ids.detail, "Cancel job"), "click");
  assert.equal(ids.notice.textContent, "live: cancelled");

  // A failed Cancel or Retry stays on screen through refreshes.
  const failed = () => ids["action-error"].textContent;
  assert.match(html, /<p id="action-error"[^>]*role="alert"/);
  const serverFetch = context.fetch;
  let refuse = true;
  const refusingFetch = async (url, options) => refuse && /\/(cancel|retry)$/.test(url)
    ? { status: 409, ok: false, json: async () => ({ error: "refused by test" }) }
    : serverFetch(url, options);
  context.fetch = refusingFetch;
  const attempt = async (id, label) => {
    await go("jobs");
    await open(id);
    await fire(button(ids.detail, label), "click");
  };
  for (const [id, label, message] of [["live", "Cancel job", "Cancel live failed: refused by test"],
    ["dead-safe", "Retry job", "Retry dead-safe failed: refused by test"]]) {
    await attempt(id, label);
    assert.equal(failed(), message, "shown after the refresh that follows the action");
    assert.equal(ids.notice.textContent, "", "no leftover success notice");
    const shownWrites = ids["action-error"].writes;
    await refresh();
    await refresh();
    assert.equal(failed(), message, "kept by later refreshes");
    assert.equal(ids["action-error"].writes, shownWrites, "not rewritten, so not re-announced");

    context.fetch = async () => { throw new Error("offline"); };
    await refresh();
    assert.equal(ids.notice.textContent, "offline");
    assert.equal(failed(), message, "a refresh error does not replace it");
    context.fetch = refusingFetch;
    refuse = false;
    await refresh();
    assert.equal(ids.notice.textContent, "");
    assert.equal(failed(), message, "kept after the refresh error recovers");
    refuse = true;

    await go("queue");
    assert.equal(failed(), "", "cleared by a view change");
  }

  await attempt("live", "Cancel job");
  assert.notEqual(failed(), "");
  refuse = false;
  await open("live");
  await fire(button(ids.detail, "Cancel job"), "click");
  assert.equal(failed(), "", "cleared by the next successful action");
  assert.equal(ids.notice.textContent, "live: cancelled");

  // A job that fails to open stays on screen through refreshes and can be dismissed.
  const dismiss = ids["dismiss-error"];
  assert.match(html, /<button id="dismiss-error" type="button" hidden>Dismiss error<\/button>/);
  assert.equal(dismiss.hidden, true, "no button without an error");
  let broken = true;
  context.fetch = async (url, options) => broken && url === "api/jobs/live"
    ? { status: 404, ok: false, json: async () => ({ error: "gone by test" }) }
    : refusingFetch(url, options);
  const openError = "Open live failed: gone by test";
  const failOpen = async () => {
    await go("jobs");
    await fire(button(ids.view, "live"), "click");
    assert.equal(failed(), openError);
    assert.equal(dismiss.hidden, false);
    assert.equal(ids.detail.open, false);
  };
  await failOpen();
  assert.equal(ids.notice.textContent, "", "not on the notice line");
  await refresh();
  await refresh();
  assert.equal(failed(), openError, "kept by later refreshes");

  ids.notice.textContent = "kept";
  dismiss.focus();
  await fire(dismiss, "click");
  assert.equal(failed(), "", "dismissed");
  assert.equal(dismiss.hidden, true);
  assert.equal(ids.notice.textContent, "kept", "dismiss leaves the notice line");
  assert.equal(context.document.activeElement, ids.view);

  await failOpen();
  await open("dead-safe");
  assert.equal(failed(), "", "cleared by a successful open");
  assert.equal(dismiss.hidden, true);

  // A parent or chunk link sits in the dialog, which would cover the line.
  await open("dead-safe");
  const inside = vm.runInContext('jobLink("live")', context);
  ids.detail.append(inside);
  await fire(inside, "click");
  assert.equal(ids.detail.open, false, "dialog closed so the error is visible");
  assert.equal(failed(), openError);
  await go("queue");
  assert.equal(failed(), "", "cleared by a view change");
  assert.equal(dismiss.hidden, true);

  // Opening a job must not clear a failed Cancel or Retry.
  refuse = true;
  await attempt("dead-safe", "Retry job");
  await open("dead-safe");
  assert.equal(failed(), "Retry dead-safe failed: refused by test");
  ids.detail.close();
  await fire(dismiss, "click");
  assert.equal(failed(), "");
  context.fetch = realFetch;

  // A refresh that lands while a job is open replaces the button that opened it.
  ids.detail.close();
  await go("jobs");
  await open("dead-safe");
  const replaced = button(ids.view, "dead-safe");
  await vm.runInContext("render()", context);
  assert.notEqual(button(ids.view, "dead-safe"), replaced);
  // The stub does not move focus itself. A browser leaves it on the body here.
  context.document.activeElement = context.document.body;
  ids.detail.close();
  assert.equal(context.document.activeElement, button(ids.view, "dead-safe"), "focus returns to the job");

  // A link inside the dialog is removed by the content of the job it opens.
  await open("dead-safe");
  const chunk = vm.runInContext('jobLink("live")', context);
  ids.detail.append(chunk);
  chunk.focus();
  await fire(chunk, "click");
  assert.equal(context.document.activeElement, button(ids.detail, "Close"), "focus stays in the dialog");
  ids.detail.close();
  assert.equal(context.document.activeElement, button(ids.view, "dead-safe"),
    "close returns to the first opener, not the linked job");

  // A slow response must not render, reopen the dialog or move focus once it is stale.
  const held = [];
  const holding = (url, options) => new Promise((resolve) => {
    held.push((response) => resolve(response || realFetch(url, options)));
  });
  const click = (node) => node.listeners.click({ preventDefault() {} });
  const release = async (index, request, response) => {
    held[index](response);
    await request;
    await settle();
  };
  await go("jobs");

  // Two quick clicks answered out of order: the second job is shown and gets focus back.
  context.fetch = holding;
  const first = click(button(ids.view, "dead-safe"));
  const second = click(button(ids.view, "live"));
  await release(1, second);
  await release(0, first);
  assert.match(ids.detail.children[0].textContent, /^live /, "the older response does not render");
  context.document.activeElement = context.document.body;
  ids.detail.close();
  assert.equal(context.document.activeElement, button(ids.view, "live"));

  // Escape while a parent or chunk link loads, answered with success and then with failure.
  for (const response of [undefined,
    { status: 404, ok: false, json: async () => ({ error: "late by test" }) }]) {
    context.fetch = realFetch;
    await open("dead-safe");
    held.length = 0;
    context.fetch = holding;
    const link = vm.runInContext('jobLink("live")', context);
    ids.detail.append(link);
    const late = click(link);
    context.document.activeElement = context.document.body;
    ids.detail.close();
    await release(0, late, response);
    assert.equal(ids.detail.open, false, "the dialog stays closed");
    assert.equal(context.document.activeElement, button(ids.view, "dead-safe"));
    assert.equal(failed(), "", "an abandoned open reports nothing");
  }

  // A view change (nav or browser Back) while a job opens, answered with success and then failure.
  for (const response of [undefined,
    { status: 404, ok: false, json: async () => ({ error: "late by test" }) }]) {
    context.fetch = realFetch;
    await go("jobs");
    held.length = 0;
    context.fetch = holding;
    const late = click(button(ids.view, "dead-safe"));
    context.fetch = realFetch;
    await go("overview");
    await release(0, late, response);
    assert.equal(ids.detail.open, false, "no dialog over the new view");
    assert.equal(failed(), "", "an abandoned open reports nothing");
  }

  // Back under an open dialog closes it, including while a link inside it loads.
  await go("jobs");
  await open("dead-safe");
  held.length = 0;
  context.fetch = holding;
  const inner = vm.runInContext('jobLink("live")', context);
  ids.detail.append(inner);
  const abandoned = click(inner);
  context.fetch = realFetch;
  await go("overview");
  assert.equal(ids.detail.open, false, "the view change closes the dialog");
  await release(0, abandoned);
  assert.equal(ids.detail.open, false, "the late link does not reopen it");
  await go("jobs");

  // A sign-out while the first open loads.
  held.length = 0;
  context.fetch = holding;
  const signedOut = click(button(ids.view, "dead-safe"));
  vm.runInContext("showLogin()", context);
  await release(0, signedOut);
  assert.equal(ids.detail.open, false, "no dialog over the login form");
  context.fetch = realFetch;

  // A Cancel that returns late must not close a newer dialog or move its focus. The action is
  // answered here and never reaches the bridge.
  ids.token.value = token;
  await fire(ids.login, "submit");
  const answers = [
    { status: 200, ok: true, json: async () => ({ outcome: "cancelled" }) },
    { status: 409, ok: false, json: async () => ({ error: "late by test" }) },
  ];
  let finish;
  let finishOpen;
  const slow = (answer, heldOpen) => (url, options) => {
    if (url.endsWith("/cancel")) return new Promise((resolve) => { finish = () => resolve(answer); });
    if (url === heldOpen) {
      return new Promise((resolve) => { finishOpen = () => resolve(realFetch(url, options)); });
    }
    return realFetch(url, options);
  };
  for (const answer of answers) {
    const message = answer.ok ? "" : "Cancel live failed: late by test";

    // Closed, then another job opened.
    await go("jobs");
    context.fetch = slow(answer);
    await open("live");
    const acting = click(button(ids.detail, "Cancel job"));
    ids.detail.close();
    await open("dead-safe");
    const focused = button(ids.detail, "Close");
    focused.focus();
    finish();
    await acting;
    await settle();
    assert.equal(ids.detail.open, true, "the newer dialog stays open");
    assert.match(ids.detail.children[0].textContent, /^dead-safe /);
    assert.equal(context.document.activeElement, focused, "focus is not moved");
    assert.equal(failed(), message, "a failure is still kept");
    ids.detail.close();

    // A link in the same dialog is still loading.
    await go("jobs");
    context.fetch = slow(answer, "api/jobs/dead-safe");
    await open("live");
    const link = vm.runInContext('jobLink("dead-safe")', context);
    ids.detail.append(link);
    const opening = click(link);
    const pendingAct = click(button(ids.detail, "Cancel job"));
    finish();
    await pendingAct;
    await settle();
    assert.equal(ids.detail.open, true, "the dialog waits for the newer job");
    finishOpen();
    await opening;
    await settle();
    assert.match(ids.detail.children[0].textContent, /^dead-safe /);
    assert.equal(failed(), message);
    ids.detail.close();
    context.fetch = realFetch;
  }

  // Late Cancel results against newer messages. Cancel on `live` is held, job `gone` fails to
  // open and Retry is refused at once.
  const refused = (error) => ({ status: 409, ok: false, json: async () => ({ error }) });
  const ok = { status: 200, ok: true, json: async () => ({ outcome: "cancelled" }) };
  const late = refused("late by test");
  const lateText = "Cancel live failed: late by test";
  const goneText = "Open gone failed: gone by test";
  const scripted = async (url, options) => {
    if (url === "api/jobs/live/cancel") return new Promise((resolve) => { finish = resolve; });
    if (url === "api/jobs/gone") return refused("gone by test");
    if (url === "api/jobs/dead-safe/retry") return refused("newer by test");
    return realFetch(url, options);
  };
  const startCancel = async () => {
    context.fetch = realFetch;
    await go("jobs");
    await fire(ids["dismiss-error"], "click");
    context.fetch = scripted;
    await open("live");
    const acting = click(button(ids.detail, "Cancel job"));
    ids.detail.close();
    return async (answer) => {
      finish(answer);
      await acting;
      await settle();
    };
  };
  const failLink = async () => {
    await open("dead-safe");
    const link = vm.runInContext('jobLink("gone")', context);
    ids.detail.append(link);
    await fire(link, "click");
  };

  // A late success leaves a newer open failure and a newer Retry failure alone.
  let answer = await startCancel();
  await failLink();
  await answer(ok);
  assert.equal(failed(), goneText);

  answer = await startCancel();
  await open("dead-safe");
  await fire(button(ids.detail, "Retry job"), "click");
  await answer(ok);
  assert.equal(failed(), "Retry dead-safe failed: newer by test");

  // A late failure does not replace a newer open failure, or the other way round.
  answer = await startCancel();
  await failLink();
  await answer(late);
  assert.equal(failed(), `${lateText}; ${goneText}`);
  answer = await startCancel();
  await open("dead-safe");
  await answer(late);
  const link = vm.runInContext('jobLink("gone")', context);
  ids.detail.append(link);
  await fire(link, "click");
  assert.equal(failed(), `${lateText}; ${goneText}`);

  // Under a newer dialog it is written again on close, and a success there does not clear it.
  answer = await startCancel();
  await open("dead-safe");
  await answer(late);
  let writesBefore = ids["action-error"].writes;
  ids.detail.close();
  assert.equal(ids["action-error"].writes, writesBefore + 1, "announced after close");
  assert.equal(failed(), lateText);

  answer = await startCancel();
  await open("dead-safe");
  await answer(late);
  // Answered here: test_console counts the calls that reach the bridge.
  context.fetch = async (url, options) => url === "api/jobs/dead-safe/retry"
    ? { status: 202, ok: true, json: async () => ({ id: "new-job", status: "queued" }) }
    : realFetch(url, options);
  await fire(button(ids.detail, "Retry job"), "click");
  assert.equal(ids.detail.open, false);
  assert.equal(failed(), lateText);

  // Back under the dialog keeps it once. The next view change clears it.
  answer = await startCancel();
  await open("dead-safe");
  await answer(late);
  writesBefore = ids["action-error"].writes;
  await go("overview");
  assert.equal(ids.detail.open, false);
  assert.equal(failed(), lateText);
  assert.ok(ids["action-error"].writes > writesBefore);
  await go("jobs");
  assert.equal(failed(), "");
  context.fetch = realFetch;

  // Trying again after a late failure leaves one message for that job and action.
  const againText = "Cancel live failed: again by test";
  const failAgain = async () => {
    await open("live");
    const acting = click(button(ids.detail, "Cancel job"));
    finish(refused("again by test"));
    await acting;
    await settle();
  };
  answer = await startCancel();
  await open("dead-safe");
  await answer(late);
  ids.detail.close();
  await failAgain();
  assert.equal(failed(), againText);

  // An older attempt that fails after a newer one is dropped.
  answer = await startCancel();
  const older = finish;
  await failAgain();
  finish = older;
  await answer(late);
  assert.equal(failed(), againText);
  context.fetch = realFetch;

  await fire(ids.logout, "click");
  assert.equal(ids.login.hidden, false);
  assert.equal(ids.app.hidden, true);
  assert.ok(requests.includes("api/logout"));
  assert.deepEqual(errors, []);
  console.log("smoke ok");
}

main().catch((error) => { console.error(error); process.exit(1); });
