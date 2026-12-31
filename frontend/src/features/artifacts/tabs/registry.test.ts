import assert from "node:assert/strict";
import { test } from "node:test";

import {
  addInstance,
  closeTab,
  EMPTY_TABS,
  isDatasetId,
  isInstance,
  keepTab,
  markPaneTabShown,
  openPaneTab,
  openPageTab,
  openTab,
  PANE_TAB_OPEN_EVENT,
  paneTabAction,
  paneTabsSnapshot,
  parsePaneTabs,
  pinTab,
  replaceTab,
  showOverview,
  tabId,
  TAB_KINDS,
  type PaneTabs,
  type TabRequest,
} from "./registry.ts";

const ids = (state: PaneTabs) => state.tabs.map((t) => t.id);
// Dataset ids as the backend writes them (`uuid4().hex`).
const DS1 = "0f8e2c4a9b1d4e6f8a2b3c4d5e6f7a8b";
const DS2 = "1a2b3c4d-5e6f-4a8b-9c0d-1e2f3a4b5c6d";

test("the registry lists every tab kind", () => {
  assert.deepEqual([...TAB_KINDS].sort(), [
    "artifact",
    "browser",
    "changes",
    "data",
    "details",
    "devices",
    "file",
    "issue",
    "library",
    "optimizations",
    "overview",
    "pull-request",
    "pull-requests",
    "setup",
    "side-chats",
    "subagents",
    "tasks",
    "terminal",
    "workflow",
  ]);
});

test("another issue opens in the same tab", () => {
  let state = openTab(EMPTY_TABS, { kind: "issue", ref: "a|1", preview: false });
  state = openTab(state, { kind: "issue", ref: "a|2", preview: false });
  assert.deepEqual(ids(state), ["issue"]);
  assert.equal(state.tabs[0].ref, "a|2");
});

test("an offered tab leaves the same tab and a side chat in front alone", () => {
  const offer = { kind: "subagents", ref: null, preview: false, offered: true } as const;
  let state = openTab(EMPTY_TABS, { kind: "subagents", ref: "a", preview: false });
  state = openTab(state, { kind: "setup", ref: null, preview: false });
  assert.equal(openTab(state, offer), state);
  state = openTab(EMPTY_TABS, { kind: "side-chats", ref: null, preview: false });
  state = openTab(state, offer);
  assert.deepEqual(ids(state), ["side-chats", "subagents"]);
  assert.equal(state.active, "side-chats");
  state = openTab(openTab(EMPTY_TABS, { kind: "setup", ref: null, preview: false }), offer);
  assert.equal(state.active, "subagents");
});

test("another pull request opens in the same tab", () => {
  let state = openTab(EMPTY_TABS, { kind: "pull-request", ref: "a/1", preview: false });
  state = openTab(state, { kind: "pull-request", ref: "a/2", preview: false });
  assert.deepEqual(ids(state), ["pull-request"]);
  assert.equal(state.tabs[0].ref, "a/2");
});

test("each tab has a fixed id", () => {
  assert.equal(tabId("setup", "ignored"), "setup");
  assert.equal(tabId("data", DS1), `data:${DS1}`);
  assert.equal(tabId("artifact", "a1"), "artifact:a1");
  assert.equal(tabId("tasks", null), "tasks");
});

test("an open of an id that is open focuses its tab and opens no second one", () => {
  let state = openTab(EMPTY_TABS, { kind: "setup", ref: null, preview: false });
  state = openTab(state, { kind: "data", ref: DS1, preview: false });
  state = openTab(state, { kind: "setup", ref: null, preview: false });
  assert.deepEqual(ids(state), ["setup", `data:${DS1}`]);
  assert.equal(state.active, "setup");
});

test("Changes, Tasks and Library open as tabs, once each", () => {
  let state = openTab(EMPTY_TABS, { kind: "tasks", ref: null, preview: false });
  state = openTab(state, { kind: "changes", ref: null, preview: false });
  state = openTab(state, { kind: "tasks", ref: null, preview: false });
  assert.deepEqual(ids(state), ["tasks", "changes"]);
  assert.equal(state.active, "tasks");
  assert.deepEqual(ids(closeTab(state, "tasks")), ["changes"]);
});

test("a new preview replaces the old preview in its place", () => {
  let state = openTab(EMPTY_TABS, { kind: "data", ref: DS1, preview: true });
  state = openTab(state, { kind: "setup", ref: null, preview: false });
  state = openTab(state, { kind: "data", ref: DS2, preview: true });
  assert.deepEqual(ids(state), [`data:${DS2}`, "setup"]);
  assert.equal(state.tabs.filter((t) => t.preview).length, 1);
  assert.equal(state.active, `data:${DS2}`);
});

test("a double-click, a pin or a normal open keeps a preview tab", () => {
  const preview = openTab(EMPTY_TABS, { kind: "data", ref: DS1, preview: true });
  assert.equal(keepTab(preview, `data:${DS1}`).tabs[0]?.preview, false);
  const pinned = pinTab(preview, `data:${DS1}`);
  assert.equal(pinned.tabs[0]?.preview, false);
  assert.equal(pinned.tabs[0]?.pinned, true);
  assert.equal(
    openTab(preview, { kind: "data", ref: DS1, preview: false }).tabs[0]?.preview,
    false,
  );
  // A kept tab stays when the next preview opens.
  const next = openTab(keepTab(preview, `data:${DS1}`), { kind: "data", ref: DS2, preview: true });
  assert.deepEqual(ids(next), [`data:${DS1}`, `data:${DS2}`]);
});

test("a close moves the selection to the neighbor, then to Changes", () => {
  let state = openTab(EMPTY_TABS, { kind: "setup", ref: null, preview: false });
  state = openTab(state, { kind: "data", ref: DS1, preview: false });
  state = closeTab(state, `data:${DS1}`);
  assert.equal(state.active, "setup");
  state = closeTab(state, "setup");
  assert.deepEqual(state, EMPTY_TABS);
});

test("a live queued tab result opens the tab", () => {
  assert.deepEqual(
    paneTabAction(
      "open_tab",
      "ok",
      { status: "queued", tab: { kind: "data", ref: DS1, preview: true } },
      true,
    ),
    { type: "open", tab: { kind: "data", ref: DS1, preview: true } },
  );
  assert.deepEqual(
    paneTabAction(
      "start_optimization",
      "ok",
      JSON.stringify({ status: "queued", tab: { kind: "setup" } }),
      true,
    ),
    { type: "open", tab: { kind: "setup", ref: null, preview: false } },
  );
});

test("the queued launch goes to the Setup tab", () => {
  assert.deepEqual(
    paneTabAction("launch_optimization", "ok", { status: "queued", action: "launch" }, true),
    {
      type: "launch",
    },
  );
});

test("a history replay, an error or another tool opens nothing", () => {
  const result = { status: "queued", tab: { kind: "setup" } };
  assert.equal(paneTabAction("open_tab", "ok", result, false), null);
  assert.equal(paneTabAction("open_tab", "error", result, true), null);
  assert.equal(paneTabAction("open_tab", "ok", { error: "no such tab" }, true), null);
  assert.equal(paneTabAction("read_file", "ok", result, true), null);
  assert.equal(
    paneTabAction("open_tab", "ok", { status: "queued", tab: { kind: "artifact" } }, true),
    null,
  );
});

test("no terminal tool opens the Terminal tab", () => {
  const result = { status: "queued", tab: { kind: "terminal" } };
  for (const tool of ["terminal_run", "terminal_write", "terminal_read", "terminal_stop"])
    assert.equal(paneTabAction(tool, "ok", result, true), null);
});

test("a browser tool that changes the page opens the Browser tab", () => {
  const open = { type: "open", tab: { kind: "browser", ref: null, preview: false, usedPage: true } };
  assert.deepEqual(paneTabAction("navigate", "ok", "Opened https://example.com/", true), open);
  assert.deepEqual(paneTabAction("browser_batch", "ok", "Done.", true), open);
  assert.equal(paneTabAction("read_page", "ok", "- button", true), null);
  assert.equal(paneTabAction("navigate", "error", "refused", true), null);
  assert.equal(paneTabAction("navigate", "ok", "Opened", false), null);
});

test("a connector import opens its dataset as a preview Data tab", () => {
  const result = {
    status: "queued",
    tab: { kind: "data", ref: DS1, preview: true },
    dataset_id: DS1,
    provider: "Hugging Face",
    row_count: 3,
  };
  const action = paneTabAction("huggingface_import", "ok", result, true);
  assert.deepEqual(action, { type: "open", tab: { kind: "data", ref: DS1, preview: true } });
  assert.equal(action?.type === "open" && tabId(action.tab.kind, action.tab.ref), `data:${DS1}`);
  assert.deepEqual(
    paneTabAction("notion_import", "ok", JSON.stringify(result), true)?.type,
    "open",
  );
  // The chat's save of an MCP tool result opens its dataset the same way.
  assert.deepEqual(paneTabAction("save_as_dataset", "ok", result, true)?.type, "open");
});

test("a connector browse, an import error or another tab kind opens nothing", () => {
  const queued = { status: "queued", tab: { kind: "data", ref: DS1, preview: true } };
  assert.equal(paneTabAction("huggingface_browse", "ok", queued, true), null);
  assert.equal(
    paneTabAction("huggingface_browse", "ok", { status: "ok", row_count: 1, rows: [] }, true),
    null,
  );
  const error = { status: "error", code: "connectors.expired", reconnect: true };
  assert.equal(paneTabAction("huggingface_import", "ok", error, true), null);
  assert.equal(paneTabAction("huggingface_import", "error", queued, true), null);
  assert.equal(paneTabAction("huggingface_import", "ok", queued, false), null);
  assert.equal(
    paneTabAction("huggingface_import", "ok", { status: "queued", tab: { kind: "setup" } }, true),
    null,
  );
  assert.equal(
    paneTabAction("huggingface_import", "ok", { status: "queued", action: "launch" }, true),
    null,
  );
  assert.equal(paneTabAction("not_a_provider_import", "ok", queued, true), null);
  // A removed provider's import tool opens nothing (SKY-1321).
  assert.equal(paneTabAction("google_drive_import", "ok", queued, true), null);
});

test("a Data tab with no ref is the dataset list, with its own fixed id", () => {
  assert.deepEqual(
    paneTabAction("open_tab", "ok", { status: "queued", tab: { kind: "data" } }, true),
    { type: "open", tab: { kind: "data", ref: null, preview: false } },
  );
  let state = openTab(EMPTY_TABS, { kind: "data", ref: null, preview: false });
  state = openTab(state, { kind: "data", ref: DS1, preview: false });
  state = openTab(state, { kind: "data", ref: null, preview: false });
  assert.deepEqual(ids(state), ["data", `data:${DS1}`]);
  assert.equal(state.active, "data");
});

test("an extra terminal tab keeps its split shells after a restart", () => {
  const saved = parsePaneTabs({
    tabs: [
      { id: "terminal", kind: "terminal", ref: "v:99" },
      { id: "terminal#2", kind: "terminal", ref: "h:98" },
    ],
    active: "terminal#2",
  });
  assert.deepEqual(
    saved.tabs.map((tab) => tab.ref),
    ["v:99", "h:98"],
  );
});

test("saved pane tabs restore; a missing or broken value is empty", () => {
  assert.deepEqual(parsePaneTabs(undefined), EMPTY_TABS);
  assert.deepEqual(parsePaneTabs({ tabs: "x" }), EMPTY_TABS);
  const saved = parsePaneTabs({
    tabs: [
      { id: "tasks", kind: "tasks", ref: null },
      { id: `data:${DS1}`, kind: "data", ref: DS1, preview: true },
      { id: `data:${DS2}`, kind: "data", ref: DS2, preview: true },
      { id: "setup", kind: "setup", ref: null, pinned: true, preview: true },
      { kind: "bogus" },
    ],
    active: "setup",
  });
  assert.deepEqual(ids(saved), ["tasks", `data:${DS2}`, "setup"]);
  assert.equal(saved.tabs[2]?.pinned, true);
  assert.equal(saved.tabs[2]?.preview, false);
  assert.equal(saved.active, "setup");
  assert.equal(parsePaneTabs({ tabs: [], active: "data:gone" }).active, null);
  // An old save selected a fixed tab with no row; the restore opens that tab.
  const old = parsePaneTabs({ tabs: [], active: "library" });
  assert.deepEqual(ids(old), ["library"]);
  assert.equal(old.active, "library");
  assert.deepEqual(parsePaneTabs(paneTabsSnapshot(saved)), saved);
});

test("openPaneTab tells the caller whether a pane on screen took the request", () => {
  const target = new EventTarget();
  const previous = (globalThis as { window?: unknown }).window;
  Object.assign(globalThis, { window: target });
  try {
    const request: TabRequest = { kind: "data", ref: DS1, preview: false };
    // No pane on screen: the caller follows its link instead.
    assert.equal(openPaneTab(request), false);

    const seen: TabRequest[] = [];
    const onOpen = (event: Event) => {
      seen.push((event as CustomEvent<TabRequest>).detail);
      markPaneTabShown();
    };
    target.addEventListener(PANE_TAB_OPEN_EVENT, onOpen);
    assert.equal(openPaneTab(request), true);
    assert.deepEqual(seen, [request]);

    // A pane that left the screen no longer takes requests.
    target.removeEventListener(PANE_TAB_OPEN_EVENT, onOpen);
    assert.equal(openPaneTab(request), false);
  } finally {
    if (previous === undefined) delete (globalThis as { window?: unknown }).window;
    else Object.assign(globalThis, { window: previous });
  }
});

test("a Data tab takes only a dataset id, so its ref cannot reach other API paths", () => {
  assert.equal(isDatasetId(DS1), true);
  assert.equal(isDatasetId(DS2), true);
  for (const bad of ["../../x?", "..%2F..%2Fx%3F", `${DS1}/clone`, `${DS1}?a=1`, "ds1"]) {
    assert.equal(isDatasetId(bad), false, bad);
    const tab = { kind: "data", ref: bad };
    assert.equal(paneTabAction("open_tab", "ok", { status: "queued", tab }, true), null, bad);
  }
  // Saved tabs go through the same check.
  const restored = parsePaneTabs({
    tabs: [
      { id: "data:../x", kind: "data", ref: "../x", preview: false },
      { id: `data:${DS1}`, kind: "data", ref: DS1, preview: false },
    ],
    active: null,
  });
  assert.deepEqual(ids(restored), [`data:${DS1}`]);
});

test("a file tab is keyed by its path, and a path too long for the backend is not saved", () => {
  assert.equal(tabId("file", "src/a.py"), "file:src/a.py");
  let state = openTab(EMPTY_TABS, { kind: "file", ref: "src/a.py", preview: true });
  state = openTab(state, { kind: "file", ref: "src/b.py", preview: true });
  assert.deepEqual(ids(state), ["file:src/b.py"], "the next preview replaces the file preview");
  const long = `${"d/".repeat(150)}x.py`;
  state = openTab(state, { kind: "file", ref: long, preview: false });
  const saved = paneTabsSnapshot(state);
  assert.deepEqual(
    saved.tabs.map((t) => (t as { id: string }).id),
    ["file:src/b.py"],
  );
  assert.equal(saved.active, null, "a selected tab whose id is too long is not saved as selected");
});

test("each chat's empty saved tabs are a new object", () => {
  assert.notEqual(parsePaneTabs(null), parsePaneTabs(null));
});

test("a save keeps the saved tabs of kinds that this client does not know", () => {
  const future = { id: "board:b1", kind: "board", ref: "b1", pinned: false, preview: false };
  const saved = parsePaneTabs({ tabs: [future, { id: "setup", kind: "setup", ref: null }] });
  assert.deepEqual(ids(saved), ["setup"]);
  assert.deepEqual(paneTabsSnapshot(saved).tabs.at(-1), future);
});

test("a save keeps at most 50 tabs and drops the oldest tabs that are not pinned or selected", () => {
  let state: PaneTabs = { tabs: [], active: null };
  for (let i = 0; i < 52; i++)
    state = openTab(state, { kind: "data", ref: `d${i}`, preview: false });
  state = pinTab(state, "data:d0");
  state = { ...state, active: "data:d1" };
  const tabs = paneTabsSnapshot(state).tabs as { id: string }[];
  assert.equal(tabs.length, 50);
  assert.deepEqual(
    tabs.slice(0, 3).map((t) => t.id),
    ["data:d0", "data:d1", "data:d4"],
  );
});

test("an extra tab of a kind gets the lowest free number, its own id and the selection", () => {
  let state = openTab(EMPTY_TABS, { kind: "tasks", ref: null, preview: false });
  state = addInstance(state, "tasks");
  state = addInstance(state, "tasks");
  assert.deepEqual(ids(state), ["tasks", "tasks#2", "tasks#3"]);
  assert.equal(state.active, "tasks#3");
  state = addInstance(closeTab(state, "tasks#2"), "tasks");
  assert.deepEqual(ids(state), ["tasks", "tasks#3", "tasks#2"]);
  // A saved id that is open already changes nothing.
  assert.equal(addInstance(state, "tasks", "tasks#3"), state);
  assert.ok(isInstance("library#2") && isInstance("data#12") && isInstance("changes#2"));
  assert.ok(isInstance("setup#2") && isInstance("subagents#2") && isInstance("optimizations#2"));
  assert.ok(!isInstance("tasks") && !isInstance("artifact#2") && !isInstance("tasks#0"));
});

test("a saved extra Subagents tab keeps the subagent that it shows", () => {
  const saved = parsePaneTabs({
    tabs: [
      { id: "subagents", kind: "subagents", ref: null },
      { id: "subagents#2", kind: "subagents", ref: "call-1" },
    ],
    active: "subagents#2",
  });
  assert.deepEqual(ids(saved), ["subagents", "subagents#2"]);
  assert.equal(saved.tabs[1].ref, "call-1");
  assert.deepEqual(parsePaneTabs(paneTabsSnapshot(saved)), saved);
});

test("saved extra tabs come back with their ids and selection", () => {
  const saved = parsePaneTabs({
    tabs: [
      { id: "data", kind: "data", ref: null },
      { id: "data#2", kind: "data", ref: null, pinned: true },
      // An id that does not match its kind falls back to the kind's own tab.
      { id: "tasks#2", kind: "library", ref: null },
    ],
    active: "data#2",
  });
  assert.deepEqual(ids(saved), ["data", "data#2", "library"]);
  assert.equal(saved.active, "data#2");
  assert.equal(saved.tabs[1].pinned, true);
  assert.deepEqual(parsePaneTabs(paneTabsSnapshot(saved)), saved);
});

test("a page opens in the tab that holds it, then in a tab with no live page, then in one more tab", () => {
  const live = new Set(["p1", "p2", "p3"]);
  let state = openPageTab(EMPTY_TABS, "browser", "p1", live);
  assert.deepEqual(state.tabs.map((t) => t.ref), ["p1"]);
  state = openPageTab(state, "browser", "p2", live);
  assert.deepEqual(state.tabs.map((t) => t.ref), ["p1", "p2"]);
  state = openPageTab(state, "browser", "p1", live);
  assert.equal(state.active, state.tabs[0]!.id);
  // The page p1 is gone, as after a restore of saved tabs: its tab takes the new page.
  state = openPageTab(state, "browser", "p3", new Set(["p2", "p3"]));
  assert.deepEqual(state.tabs.map((t) => t.ref), ["p3", "p2"]);
  assert.equal(state.active, state.tabs[0]!.id);
});

test("showOverview selects the open Overview tab, else opens one; an empty pane stays empty", () => {
  assert.equal(showOverview(EMPTY_TABS), EMPTY_TABS);
  const tasks = openTab(EMPTY_TABS, { kind: "tasks", ref: null, preview: false });
  const shown = showOverview(tasks);
  assert.deepEqual(ids(shown), ["tasks", "overview"]);
  assert.equal(shown.active, "overview");
  const back = showOverview({ ...shown, active: "tasks" });
  assert.deepEqual(ids(back), ["tasks", "overview"]);
  assert.equal(back.active, "overview");
});

test("replaceTab puts a tab in the place of the tab that leaves", () => {
  let state = EMPTY_TABS;
  for (const kind of ["overview", "tasks", "setup"] as const)
    state = openTab(state, { kind, ref: null, preview: false });
  const next = replaceTab(state, "overview", "setup");
  assert.deepEqual(ids(next), ["setup", "tasks"]);
  assert.equal(next.active, "setup");
  assert.equal(replaceTab(next, "overview", "tasks"), next);
});
