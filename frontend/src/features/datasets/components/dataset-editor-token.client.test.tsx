/*
 * The 5-minute session check gives a new token while a dataset is open. The
 * unsaved cells stay, and the save uses the new token. Without unsaved cells the
 * rows load again. Another account never sees or saves the former user's rows.
 * dataset-editor-token.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { EditorLayout } from "./DatasetEditorSkeleton";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/chat",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  customElements: dom.window.customElements,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  MutationObserver: dom.window.MutationObserver,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  CSS: { escape: (value: string) => value },
  // An open channel would keep the test process alive.
  BroadcastChannel: undefined,
  // The motion package asks for it when the read-only table mounts.
  IntersectionObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.matchMedia = (() => ({
  matches: false,
  addEventListener() {},
  removeEventListener() {},
})) as never;
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

// CSS has no behavior in this DOM test; the real view still mounts.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { __NEXTAUTH } = await import("next-auth/react");
const { SessionProvider } = await import("@/shared/providers/session-provider");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DatasetEditorView } = await import("./DatasetEditorView");
const { editorLayoutKey } = await import("./DatasetEditorSkeleton");
const { layoutHint, rememberLayout } = await import("@/shared/lib/layout-hint");
const { msg } = await import("@/shared/lib/messages");

const sessionWith = (token: string, email = "user@example.test") => ({
  user: { email, name: "User" },
  expires: "2099-01-01T00:00:00.000Z",
  backendAccessToken: token,
});

let token = "";
let email: string | undefined;
let rows: Array<{ q: string }> | null = null;
let rowsStatus = 403;
let holdSave: Promise<void> | null = null;
let saveStatus = 200;
let rowsFail = false;
let holdRows: Promise<void> | null = null;
let library: Array<{ id: string; name: string; role: string }> = [];
let libraryFail = false;
let loads: string[] = [];
let saves: Array<{ url: string; auth: string | null; cell: unknown }> = [];
globalThis.fetch = async (input, init) => {
  const url = String(input);
  if (url.includes("/api/auth/session")) return Response.json(sessionWith(token, email));
  const dataset = /\/datasets\/library\/([^/]+)\/rows$/.exec(url)?.[1];
  if (dataset && init?.method === "PUT") {
    const body = JSON.parse(String(init.body)) as { rows: Array<{ q: unknown }> };
    const auth = new Headers(init.headers).get("Authorization");
    saves.push({ url: dataset, auth, cell: body.rows[0]?.q });
    const status = saveStatus;
    await holdSave;
    return Response.json({ id: dataset }, { status });
  }
  if (dataset) {
    loads.push(dataset);
    await holdRows;
    if (rowsFail) return Response.json({ detail: "no" }, { status: rowsStatus });
    return Response.json({
      columns: ["q"],
      rows: rows ?? [{ q: `saved ${dataset}` }],
      column_schema: null,
    });
  }
  if (url.includes("/optimizations")) return Response.json({ optimizations: [] });
  if (libraryFail) return Response.json({ detail: "no" }, { status: 500 });
  return Response.json({ datasets: library });
};

const wait = (ms: number) =>
  React.act(async () => void (await new Promise((resolve) => setTimeout(resolve, ms))));

let show = async (_id: string) => {};
let close = () => {};
beforeEach(() => {
  token = "old";
  email = undefined;
  rows = null;
  rowsStatus = 403;
  holdSave = null;
  saveStatus = 200;
  rowsFail = false;
  holdRows = null;
  library = [];
  libraryFail = false;
  loads = [];
  saves = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const session = sessionWith("old");
  show = async (id) => {
    await React.act(async () =>
      root.render(
        <SessionProvider session={session as never}>
          <LocaleProvider initialLocale="en">
            <TooltipProvider>
              <DatasetEditorView datasetId={id} onBack={() => {}} />
            </TooltipProvider>
          </LocaleProvider>
        </SessionProvider>,
      ),
    );
    await wait(20);
  };
  close = () => {
    React.act(() => root.unmount());
    container.remove();
  };
});
afterEach(() => close());
after(() => dom.window.close());

const cell = () => document.querySelector<HTMLInputElement>('[data-cell="0:q"]');

/** Double-click the cell and type, as a user does. */
async function type(text: string) {
  await React.act(async () => {
    cell()!.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
  });
  await wait(50); // The editor focuses the cell in the next frame.
  await React.act(async () => {
    const setValue = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    setValue.call(cell(), text);
    cell()!.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

/** Run the 5-minute session check of NextAuth; it returns this token. */
async function rotate(next: string) {
  token = next;
  __NEXTAUTH._lastSync = 0;
  await React.act(async () => void (await __NEXTAUTH._getSession({ event: "poll" })));
  await wait(20);
}

void test("a new token keeps the unsaved cell, and the save uses the new token", async () => {
  await show("a");
  assert.equal(cell()?.value, "saved a");
  await type("typed");
  await rotate("new");
  assert.equal(cell()?.value, "typed");
  await wait(900);
  assert.deepEqual(saves, [{ url: "a", auth: "Bearer new", cell: "typed" }]);
  assert.deepEqual(loads, ["a"]);
});

void test("another dataset still loads after a new token", async () => {
  await show("a");
  await rotate("new");
  await show("b");
  assert.equal(cell()?.value, "saved b");
  await show("a");
  assert.equal(cell()?.value, "saved a");
});

void test("a new token during the first load still opens the dataset", async () => {
  let release = () => {};
  holdRows = new Promise((resolve) => (release = resolve));
  await show("a");
  assert.equal(cell()?.value, undefined);
  await rotate("new");
  release();
  await wait(20);
  assert.equal(cell()?.value, "saved a");
});

void test("a new token loads a dataset that failed to load, also after a good one", async () => {
  await show("a");
  rowsFail = true;
  await show("b");
  assert.equal(cell()?.value, undefined);
  rowsFail = false;
  await rotate("new");
  assert.equal(cell()?.value, "saved b");
  rowsFail = true;
  await show("c");
  rowsFail = false;
  await show("b");
  assert.equal(cell()?.value, "saved b");
});

const OTHER = "other@example.test";
const cells = () =>
  [...document.querySelectorAll<HTMLInputElement>("[data-cell]")].map((input) => input.value);
const undoButton = () => document.querySelector<HTMLButtonElement>('button[aria-label="Undo"]');
const savesWithOtherToken = () => saves.filter((save) => save.auth !== "Bearer old");

/** Hold an answer until the returned function runs. */
function hold(set: (gate: Promise<void>) => void) {
  let release = () => {};
  set(new Promise((resolve) => (release = resolve)));
  return release;
}

void test("another account does not see the former user's rows or save them", async () => {
  await show("a");
  await type("typed by A");
  email = OTHER;
  rowsFail = true;
  await rotate("token-b");
  assert.equal(cell()?.value, undefined);
  await wait(900);
  assert.deepEqual(savesWithOtherToken(), []);
});

for (const status of [200, 500]) {
  void test(`a save that ends (${status}) after the account changed does not run again`, async (t) => {
    const release = hold((gate) => (holdSave = gate));
    saveStatus = status;
    await show("a");
    await type("first");
    await wait(900);
    assert.equal(saves.length, 1);
    await type("second");
    email = OTHER;
    await rotate("token-b");
    t.mock.timers.enable({ apis: ["setTimeout"] });
    release();
    await React.act(async () => {
      for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
    });
    await React.act(async () => t.mock.timers.tick(11_000));
    t.mock.timers.reset();
    assert.deepEqual(savesWithOtherToken(), []);
  });
}

void test("an expired token is not replaced by the token of another account", async () => {
  await show("a");
  await type("typed by A");
  saveStatus = 401;
  token = "token-b";
  email = OTHER;
  await wait(900);
  assert.equal(saves.length, 1);
  assert.deepEqual(savesWithOtherToken(), []);
});

void test("a new token loads fresh rows when nothing is unsaved, and clears the undo steps", async () => {
  await show("a");
  await type("mine");
  await React.act(async () => cell()!.blur());
  await wait(900);
  rows = [{ q: "mine" }];
  await rotate("same rows");
  assert.equal(undoButton()?.disabled, false);
  rows = [{ q: "mine" }, { q: "theirs" }];
  await rotate("new rows");
  assert.deepEqual(cells(), ["mine", "theirs"]);
  assert.equal(undoButton()?.disabled, true);
});

void test("fresh rows do not replace an edit made after the request, also when it is saved", async () => {
  await show("a");
  const release = hold((gate) => (holdRows = gate));
  rows = [{ q: "from the server" }];
  await rotate("new");
  assert.equal(loads.length, 2);
  await type("typed");
  await React.act(async () => cell()!.blur());
  await wait(900);
  assert.equal(saves.length, 1);
  release();
  await wait(20);
  assert.equal(cell()?.value, "typed");
});

void test("fresh rows do not replace a cell that is open for edit", async () => {
  await show("a");
  await React.act(async () => {
    cell()!.dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
  });
  await wait(50);
  rows = [{ q: "from the server" }];
  await rotate("new");
  assert.equal(cell()?.value, "saved a");
  await React.act(async () => cell()!.blur());
  await rotate("newer");
  assert.equal(cell()?.value, "from the server");
});

void test("a failed refresh keeps the rows, and lost access closes them", async () => {
  await show("a");
  rowsFail = true;
  rowsStatus = 503;
  await rotate("new");
  assert.equal(cell()?.value, "saved a");
  rowsStatus = 404;
  await rotate("newer");
  assert.equal(cell()?.value, undefined);
});

void test("the autosave state is announced, and its retry button saves again", async () => {
  await show("a");
  const live = () => document.querySelector('[aria-live="polite"]');
  assert.equal(live()?.textContent, "", "the live region is there before its first message");
  saveStatus = 500;
  await type("typed");
  await wait(900);
  assert.equal(saves.length, 1);
  assert.equal(live()?.textContent, msg("datasets.editor.autosave_error"));
  saveStatus = 200;
  await React.act(async () => live()!.querySelector("button")!.click());
  await wait(20);
  assert.equal(saves.length, 2);
  assert.equal(live()?.textContent, "");
});

void test("a long row count has digit groups, in the count line and in the pager", async () => {
  rows = Array.from({ length: 1200 }, (_, i) => ({ q: `row ${i}` }));
  await show("a");
  const text = document.body.textContent!;
  assert.match(text, /1,200 rows/);
  assert.match(text, /1–100 of 1,200/);
});

void test("no language has a plural rule in the messages that take a grouped count", () => {
  const folder = `${process.cwd()}/../i18n/locales/ui`;
  for (const file of readdirSync(folder)) {
    const catalog = JSON.parse(readFileSync(`${folder}/${file}`, "utf8")) as Record<string, string>;
    for (const key of [
      "datasets.count.rows",
      "datasets.count.columns",
      "datasets.editor.rows_range",
      "datasets.detail.rows_more",
      "datasets.detail.row_reader.counter",
    ])
      assert.doesNotMatch(catalog[key] ?? "", /plural/, `${file} ${key}`);
  }
});

for (const role of ["owner", "viewer"])
  void test(`the ${role}'s page has one export button`, async () => {
    library = [{ id: "a", name: "Tickets", role }];
    await show("a");
    // A viewer has no cells to edit, and the read-only table brings its own export button.
    assert.equal(cell() === null, role === "viewer");
    const label = `[aria-label="${msg("export.table.aria")}"]`;
    assert.equal(document.querySelectorAll(label).length, 1);
  });

for (const role of ["owner", "viewer"])
  void test(`the loading page of the next visit has the actions of the ${role}`, async () => {
    library = [{ id: `next-${role}`, name: "Tickets", role }];
    await show(`next-${role}`);
    const hint = layoutHint<EditorLayout>(editorLayoutKey(`next-${role}`));
    assert.equal(hint?.viewer, role === "viewer");
  });

void test("the loading page of the next visit has the rows of page 1", async () => {
  rows = Array.from({ length: 203 }, (_, i) => ({ q: `row ${i}` }));
  await show("paged");
  const next = document.querySelector<HTMLButtonElement>(
    `button[aria-label="${msg("datasets.editor.next_page")}"]`,
  );
  await React.act(async () => next!.click());
  await React.act(async () => next!.click());
  assert.equal(cells().length, 3, "page 3 is open");
  assert.equal(layoutHint<EditorLayout>(editorLayoutKey("paged"))?.rows, 100);
});

void test("a former viewer gets the export button when the role request fails", async () => {
  rememberLayout(editorLayoutKey("no-role"), { viewer: true });
  libraryFail = true;
  await show("no-role");
  // The cells are open for edit without a role, so the actions of an editor show with them.
  assert.ok(cell());
  assert.equal(document.querySelectorAll(`[aria-label="${msg("export.table.aria")}"]`).length, 1);
  assert.equal(layoutHint<EditorLayout>(editorLayoutKey("no-role"))?.viewer, true);
});
