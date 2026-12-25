/*
 * While the panel is closed, the inbox polls only the counts and reads the list
 * when they change. use-inbox.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
let hidden = false;
Object.defineProperty(dom.window.document, "hidden", { configurable: true, get: () => hidden });
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
};

let requests: string[] = [];
let ids: string[] = [];
let counts = { focused: 0, everything: 0 };
let listDown = false;
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const { pathname } = new URL(String(input));
  if (pathname.endsWith("/notifications/unread-count")) {
    requests.push("counts");
    return Response.json(counts);
  }
  if (pathname.endsWith("/read")) return Response.json({});
  assert.ok(pathname.endsWith("/notifications"), `unexpected request ${pathname}`);
  requests.push("list");
  if (listDown) return Response.json({ detail: "down" }, { status: 500 });
  return Response.json({
    items: ids.map((id) => ({
      id,
      event_type: "finished",
      title: id,
      facts: {},
      link: null,
      focused: true,
      urgent: false,
      read_at: null,
      created_at: "2026-10-09T12:00:00Z",
    })),
    next_cursor: null,
  });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { useInbox } = await import("./use-inbox");

type Props = Parameters<typeof useInbox>[0];
const CLOSED: Props = { account: "a@example.test", enabled: true, open: false, tab: "focused" };
let inbox: ReturnType<typeof useInbox>;
function Probe(props: Props) {
  inbox = useInbox(props);
  return null;
}

let root: ReturnType<typeof createRoot>;
/** Let the pending requests finish and return the ones sent since the last call. */
async function settle() {
  await React.act(async () => {
    for (let i = 0; i < 5; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
  const sent = requests.sort();
  requests = [];
  return sent;
}
async function render(props: Partial<Props> = {}) {
  await React.act(async () => root.render(<Probe {...CLOSED} {...props} />));
  return settle();
}
async function tick() {
  await React.act(async () => mock.timers.tick(30_000));
  return settle();
}
const shown = () => inbox.items.map((item) => item.id);

beforeEach(() => {
  mock.timers.enable({ apis: ["setInterval"] });
  requests = [];
  ids = ["one"];
  counts = { focused: 1, everything: 1 };
  listDown = false;
  hidden = false;
  root = createRoot(document.createElement("div"));
});
afterEach(() => {
  React.act(() => root.unmount());
  mock.timers.reset();
});
after(() => dom.window.close());

void test("a closed panel reads the list once and then polls only the counts", async () => {
  assert.deepEqual(await render(), ["counts", "list"]);
  assert.deepEqual(shown(), ["one"]);
  assert.deepEqual(await tick(), ["counts"]);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("a count change reads the list at once, before the panel opens", async () => {
  await render();
  ids = ["two", "one"];
  counts = { focused: 1, everything: 2 };
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
  assert.equal(inbox.counts.everything, 2);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("a change that came while the tab was hidden shows when the tab returns", async () => {
  await render();
  const flip = async (value: boolean) => {
    hidden = value;
    await React.act(async () => document.dispatchEvent(new dom.window.Event("visibilitychange")));
  };
  await flip(true);
  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  assert.deepEqual(await tick(), []);
  await flip(false);
  assert.deepEqual(await settle(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
});

void test("an open panel reads both, and the first poll after it closes too", async () => {
  await render();
  assert.deepEqual(await render({ open: true }), ["counts", "list"]);
  assert.deepEqual(await tick(), ["counts", "list"]);
  // One read here and one arrival leave the server counts as they were.
  await React.act(async () => inbox.markRead(inbox.items[0]!));
  ids = ["two"];
  assert.deepEqual(await render(), []);
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two"]);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("a failed list read is repaired by the next poll", async () => {
  listDown = true;
  await render();
  assert.equal(inbox.status, "error");
  listDown = false;
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.equal(inbox.status, "ready");

  ids = ["two", "one"];
  counts = { focused: 2, everything: 2 };
  listDown = true;
  await tick();
  assert.deepEqual(shown(), ["one"]);
  listDown = false;
  assert.deepEqual(await tick(), ["counts", "list"]);
  assert.deepEqual(shown(), ["two", "one"]);
  assert.deepEqual(await tick(), ["counts"]);
});

void test("another tab or another account starts over, also with equal counts", async () => {
  await render();
  assert.deepEqual(await render({ tab: "everything" }), ["counts", "list"]);
  ids = ["theirs"];
  assert.deepEqual(await render({ tab: "everything", account: "b@example.test" }), [
    "counts",
    "list",
  ]);
  assert.deepEqual(shown(), ["theirs"]);
});
