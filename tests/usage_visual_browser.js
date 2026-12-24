// Compact Quotas layout regression. Uses Chrome DevTools Protocol directly so
// the test has no npm/browser-driver dependency.
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const [chromePath, baseUrl] = process.argv.slice(2);
const profile = fs.mkdtempSync(path.join(os.tmpdir(), "devboost-usage-chrome-"));
const chrome = spawn(chromePath, ["--headless=new", "--remote-debugging-pipe",
  "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
  "--disable-component-update", "--disable-sync", "--disable-extensions", "--no-sandbox",
  `--user-data-dir=${profile}`, "about:blank"],
  {stdio: ["ignore", "pipe", "ignore", "pipe", "pipe"]});
let nextId = 0;
let sessionId;
let incoming = "";
const pending = new Map();
chrome.stdout.resume();
chrome.stdio[4].on("data", chunk => {
  incoming += chunk.toString();
  let end;
  while ((end = incoming.indexOf("\0")) >= 0) {
    const message = JSON.parse(incoming.slice(0, end));
    incoming = incoming.slice(end + 1);
    const request = pending.get(message.id);
    if (!request) continue;
    pending.delete(message.id);
    clearTimeout(request.timeout);
    if (message.error) request.reject(new Error(JSON.stringify(message.error)));
    else request.resolve(message.result);
  }
});
function send(method, params = {}, session = sessionId) {
  return new Promise((resolve, reject) => {
    const id = ++nextId;
    const timeout = setTimeout(() => {
      pending.delete(id);
      reject(new Error(`Browser command timed out: ${method}`));
    }, 10000);
    pending.set(id, {resolve, reject, timeout});
    chrome.stdio[3].write(JSON.stringify({id, method, params, ...(session ? {sessionId: session} : {})}) + "\0");
  });
}
async function evaluate(expression) {
  const response = await send("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
  if (response.exceptionDetails) throw new Error(JSON.stringify(response.exceptionDetails));
  return response.result.value;
}
async function until(expression) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    if (await evaluate(expression)) return;
    await new Promise(resolve => setTimeout(resolve, 25));
  }
  throw new Error(`Timed out waiting for ${expression}`);
}
async function main() {
  const target = await send("Target.createTarget", {url: "about:blank"}, null);
  const attached = await send("Target.attachToTarget", {targetId: target.targetId, flatten: true}, null);
  sessionId = attached.sessionId;
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", {width: 700, height: 1000, deviceScaleFactor: 1, mobile: false});
  await send("Page.navigate", {url: baseUrl + "/#usage"});
  await until("!!document.querySelector('#usage-body tr[data-usage-id] .usage-actions')");
  const result = await evaluate(`(() => {
    const card = document.querySelector('#page-usage .section-card').getBoundingClientRect();
    const table = document.querySelector('#page-usage table');
    const actions = document.querySelector('#usage-body tr[data-usage-id] .usage-actions').getBoundingClientRect();
    const controls = [...document.querySelectorAll('#usage-body tr[data-usage-id] .usage-actions button')].map(el => {
      const rect = el.getBoundingClientRect();
      return {label: el.getAttribute('aria-label'), width: rect.width, height: rect.height,
        left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom};
    });
    return {card: {left: card.left, right: card.right, top: card.top, bottom: card.bottom},
      tableWidth: table.getBoundingClientRect().width, tableScrollWidth: table.scrollWidth,
      actions: {left: actions.left, right: actions.right}, controls};
  })()`);
  assert.equal(result.controls.length, 3, "Quotas must render edit, remove, and drag controls");
  assert.equal(new Set(result.controls.map(control => control.label)).size, 3, "Quota controls need distinct accessible labels");
  assert.ok(result.tableScrollWidth <= result.tableWidth + 1, "Quotas table must not require horizontal scrolling");
  assert.ok(result.actions.left >= result.card.left, "Quota actions must stay inside the card on the left");
  assert.ok(result.actions.right <= result.card.right, "Quota actions must stay inside the card on the right");
  for (const control of result.controls) {
    assert.ok(control.width > 0 && control.height > 0, `${control.label} must be visible`);
    assert.ok(control.left >= result.card.left && control.right <= result.card.right,
      `${control.label} must remain visible inside the Quotas card`);
  }
  await send("Emulation.setDeviceMetricsOverride", {width: 1120, height: 1000, deviceScaleFactor: 1, mobile: false});
  const desktop = await evaluate(`(() => {
    const card = document.querySelector('#page-usage .section-card').getBoundingClientRect();
    const meter = document.querySelector('#usage-body .usage-meter').getBoundingClientRect();
    const actions = document.querySelector('#usage-body tr[data-usage-id] .usage-actions').getBoundingClientRect();
    return {cardRight: card.right, meterWidth: meter.width, actionsRight: actions.right};
  })()`);
  assert.ok(desktop.meterWidth >= 250, `Desktop quota bars should be wide enough to scan (${desktop.meterWidth}px)`);
  assert.ok(desktop.actionsRight <= desktop.cardRight, "Desktop quota actions must remain visible");

  await send("Emulation.setDeviceMetricsOverride", {width: 390, height: 844, deviceScaleFactor: 3, mobile: true});
  const mobile = await evaluate(`(() => {
    const card = document.querySelector('#page-usage .section-card').getBoundingClientRect();
    const table = document.querySelector('#usage-body');
    const actions = document.querySelector('#usage-body tr[data-usage-id] .usage-actions').getBoundingClientRect();
    return {cardLeft: card.left, cardRight: card.right, tableScrollWidth: table.scrollWidth,
      tableWidth: table.getBoundingClientRect().width, actionsLeft: actions.left, actionsRight: actions.right,
      viewport: {width: window.innerWidth, height: window.innerHeight}};
  })()`);
  assert.equal(mobile.viewport.width, 390, "Mobile emulation must use the phone viewport");
  assert.ok(mobile.tableScrollWidth <= mobile.tableWidth + 1, "Mobile quotas must not overflow horizontally");
  assert.ok(mobile.actionsLeft >= mobile.cardLeft && mobile.actionsRight <= mobile.cardRight,
    "Mobile quota actions must remain inside the card");

  const agy = await evaluate(`(() => {
    renderUsage({accounts: [{id: "agy-visual", provider: "agy", name: "Visual Agy",
      agy_group_order: ["Credits", "Claude and GPT models", "Gemini Models"],
      hidden_menubar_groups: []}], snapshots: {"agy-visual": {ok: true, quotas: [
      {name: "Gemini Models · Weekly", remaining: 40, limit: 100, unit: "%"},
      {name: "Claude and GPT models · Weekly", remaining: 60, limit: 100, unit: "%"}
    ], balances: [{name: "Credits", remaining: 500, currency: "credits"}]}}});
    const groups = [...document.querySelectorAll('#usage-body .agy-usage-group')];
    const table = document.querySelector('#page-usage table');
    return {order: groups.map(group => group.dataset.agyGroup),
      checkboxes: groups.map(group => group.querySelector('input[type="checkbox"]').checked),
      handles: groups.map(group => !!group.querySelector('[draggable="true"]')),
      tableScrollWidth: table.scrollWidth, tableWidth: table.getBoundingClientRect().width};
  })()`);
  assert.deepEqual(agy.order, ["Credits", "Claude and GPT models", "Gemini Models"]);
  assert.deepEqual(agy.checkboxes, [true, true, true]);
  assert.deepEqual(agy.handles, [true, true, true]);
  assert.ok(agy.tableScrollWidth <= agy.tableWidth + 1, "Agy groups must not overflow the mobile table");

  const grok = await evaluate(`(() => {
    renderUsage({accounts: [{id: "grok-visual", provider: "grok", name: "Visual Grok",
      agy_group_order: [], hidden_menubar_groups: ["PAYG"], menubar_title_groups: ["Weekly"]}],
      snapshots: {"grok-visual": {ok: true, source: "Grok live usage", plan_type: "Premium", quotas: [
        {name: "Weekly · Current week", used: 9.4, remaining: 90.6, limit: 100, unit: "%", window_minutes: 10080}
      ], balances: [{name: "PAYG", spent: 0, currency: "USD", mode: "unlimited"}]}}});
    const row = document.querySelector('#usage-body tr[data-usage-id="grok-visual"]');
    const groups = [...row.querySelectorAll('.agy-usage-group')];
    return {order: groups.map(group => group.dataset.agyGroup),
      checkboxes: groups.map(group => group.querySelector('input[type="checkbox"]').checked),
      handles: groups.map(group => !!group.querySelector('[draggable="true"]')),
      meter: row.querySelector('.usage-meter-label')?.textContent,
      payg: groups[1]?.textContent || "",
      accountToggle: !!row.querySelector(':scope > td > label.usage-menubar-group-toggle'),
      source: row.querySelector('.usage-source')?.textContent};
  })()`);
  assert.deepEqual(grok.order, ["Weekly", "PAYG"]);
  assert.deepEqual(grok.checkboxes, [true, false]);
  assert.deepEqual(grok.handles, [true, true]);
  assert.equal(grok.meter, "91% left");
  assert.ok(grok.payg.includes("Unlimited · $0.00 spent"), grok.payg);
  assert.equal(grok.accountToggle, false, "Grok uses per-group toggles like Agy");
  assert.equal(grok.source, "Grok live usage · Premium");

  const mistral = await evaluate(`(() => {
    renderUsage({accounts: [{id: "mistral-visual", provider: "mistral", name: "Visual Mistral",
      show_in_menubar_dropdown: true}],
      snapshots: {"mistral-visual": {ok: true, source: "Mistral Vibe live usage", plan_type: "FREE", quotas: [
        {name: "Month · Current month", used: 6.2628562, remaining: 93.7371438, limit: 100, unit: "%", window: "month", reset_at: "2027-01-11T00:00:00Z"}
      ], balances: []}}});
    const row = document.querySelector('#usage-body tr[data-usage-id="mistral-visual"]');
    return {meter: row.querySelector('.usage-meter-label')?.textContent,
      source: row.querySelector('.usage-source')?.textContent,
      accountToggle: !!row.querySelector(':scope > td > label.usage-menubar-group-toggle')};
  })()`);
  assert.equal(mistral.meter, "94% left");
  assert.equal(mistral.source, "Mistral Vibe live usage · FREE");
  assert.equal(mistral.accountToggle, true);

  const providerToggles = await evaluate(`(() => {
    renderUsage({accounts: [
      {id: "codex-visual", provider: "codex", name: "Codex", show_in_menubar_dropdown: false},
      {id: "claude-visual", provider: "claude", name: "Claude", show_in_menubar_dropdown: true}
    ], snapshots: {
      "codex-visual": {ok: true, quotas: [{name: "5h", remaining: 40, limit: 100, unit: "%"}]},
      "claude-visual": {ok: true, quotas: [{name: "5h", remaining: 60, limit: 100, unit: "%"}]}
    }});
    return [...document.querySelectorAll('#usage-body tr[data-usage-id]')].map(row => {
      const input = row.querySelector('.usage-menubar-group-toggle input[type="checkbox"]');
      return {account: row.dataset.usageId, count: row.querySelectorAll('.usage-menubar-group-toggle input').length,
        checked: input && input.checked};
    });
  })()`);
  assert.deepEqual(providerToggles, [
    {account: "codex-visual", count: 1, checked: false},
    {account: "claude-visual", count: 1, checked: true}
  ]);
}
main().catch(error => { console.error(error.stack || error); process.exitCode = 1; })
  .finally(() => chrome.kill());
