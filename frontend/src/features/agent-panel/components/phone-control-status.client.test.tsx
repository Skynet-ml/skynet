/* The phone control part of the chat header on a mounted page, with a fake backend and a fake desktop app. phone-control-status.render.test.ts runs it. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { RemoteControlState } from "@/shared/lib/api";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1:3000/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  PointerEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  FocusEvent: dom.window.FocusEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  DocumentFragment: dom.window.DocumentFragment,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  BroadcastChannel: undefined,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
const matchMedia = (query: string) => ({
  matches: false,
  media: query,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
});
Object.assign(dom.window, { matchMedia });
Object.assign(globalThis, { matchMedia });
const page = dom.window as unknown as Record<string, unknown>;
page.__APP_MESSAGES__ = buildActiveCatalog("en");
page.__APP_ENV__ = { apiUrl: "http://127.0.0.1:8000", localMode: true };

// CSS has no behavior in this DOM test.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const LIMITS: RemoteControlState = {
  enabled: true,
  all_chats: true,
  max_mode: "supervised",
  full_access: false,
  terminal: false,
  files: false,
  git: false,
  route: false,
  session_approval: false,
  folders: [],
  chats: {},
  phones: [],
  supported_groups: [],
  connection: "online",
  connected: [],
};
let limits: RemoteControlState | null = LIMITS;
let calls: string[] = [];
/** The reads of the state. */
let reads = 0;
let confirmed: string[] = [];
/** How the person ends the native dialog. */
let dialogResult = "confirmed";
/** Answers of the routes that a test needs, by method and path. */
let routes: Record<string, () => unknown> = {};

const json = (body: unknown, status = 200) =>
  new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.replace("/local/remote-control", "");
  const call = `${init?.method ?? "GET"} ${path}`;
  if (call === "GET ") reads += 1;
  if (call === "GET ") return limits ? json(limits) : json({ detail: "Not Found" }, 404);
  calls.push(init?.body ? `${call} ${String(init.body)}` : call);
  if (routes[call]) return json(await routes[call]());
  return json({ change: null });
}) as typeof fetch;

const { createRoot } = await import("react-dom/client");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { forgetResource, prefetchResource } = await import("@/shared/hooks/use-cached-resource");
const { getRemoteTerminals } = await import("@/shared/lib/api");
const { msg } = await import("@/shared/lib/messages");
const { PhoneControlStatus } = await import("./PhoneControlStatus");
const { usePhoneChats } = await import("../hooks/use-phone-chats");

const settle = (ms = 0) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));
const click = async (element: Element | null | undefined) => {
  assert.ok(element, document.body.innerHTML);
  await React.act(async () => (element as HTMLElement).click());
  await settle();
};

const bridge = {
  confirm: async (id: string) => {
    confirmed.push(id);
    return dialogResult;
  },
};
const reset = () => {
  limits = LIMITS;
  calls = [];
  confirmed = [];
  dialogResult = "confirmed";
  routes = {};
  page.skynetDesktop = { phoneControl: bridge };
};
reset();

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  forgetResource("local:remote-control");
  forgetResource("local:remote-terminals");
  page.__APP_MESSAGES__ = buildActiveCatalog("en");
  reset();
});
after(() => dom.window.close());

async function mount(state: Partial<RemoteControlState> | null, conversationId: string | null) {
  limits = state && { ...LIMITS, ...state };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <PhoneControlStatus conversationId={conversationId} />
      </TooltipProvider>,
    ),
  );
  await settle();
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}

const toggle = () =>
  document.querySelector<HTMLButtonElement>(
    `button[aria-label="${msg("agent.phone.not_on_phone")}"]`,
  );

void test("the header shows nothing while phone control is off, and in a web browser", async () => {
  assert.equal((await mount({ enabled: false }, "c1")).innerHTML, "");
  delete page.skynetDesktop;
  assert.equal((await mount({}, "c1")).innerHTML, "");
});

void test("a new chat and a cloud chat show that phone control is on, with no switch", async () => {
  for (const id of [null, "hosted:c1"]) {
    const header = await mount({}, id);
    assert.ok(header.querySelector(`[aria-label="${msg("agent.phone.on")}"]`), header.innerHTML);
    assert.equal(toggle(), null);
    await roots.pop()!();
  }
});

void test("Not on the phone takes the chat out with no dialog, and a dialog puts it back", async () => {
  await mount({}, "c1");
  assert.equal(toggle()?.getAttribute("aria-pressed"), "false");
  limits = { ...LIMITS, chats: { c1: false } };
  await click(toggle());
  assert.deepEqual(calls, ['PUT /chats/c1 {"on":false}']);
  assert.deepEqual(confirmed, []);
  assert.equal(toggle()?.getAttribute("aria-pressed"), "true");
  assert.equal(toggle()?.textContent, msg("agent.phone.not_on_phone"));

  routes["PUT /chats/c1"] = () => ({ change: { id: "change-1" } });
  dialogResult = "refused";
  await click(toggle());
  assert.deepEqual(confirmed, ["change-1"]);
  assert.equal(toggle()?.getAttribute("aria-pressed"), "true");
});

void test("a chat with no own choice follows the setting for all chats", async () => {
  await mount({ all_chats: false, chats: { c2: true } }, "c1");
  assert.equal(toggle()?.getAttribute("aria-pressed"), "true");
});

void test("each connected phone shows one time, with Disconnect now", async () => {
  const phone = { phone_id: "p1", name: "Dana’s phone" };
  const header = await mount(
    {
      connected: [
        { ...phone, conversation_id: "c1" },
        { ...phone, conversation_id: null },
      ],
    },
    "c1",
  );
  const lines = header.querySelectorAll('[role="status"]');
  assert.deepEqual(
    [...lines].map((line) => line.textContent),
    ["Connected: \u2068Dana’s phone\u2069"],
  );
  limits = { ...LIMITS, connected: [] };
  await click(
    [...header.querySelectorAll("button")].find((b) => b.textContent === "Disconnect now"),
  );
  assert.deepEqual(calls, ["POST /phones/p1/disconnect"]);
  assert.equal(header.querySelector('[role="status"]'), null);
});

void test("two answers in the wrong order leave the newer state", async () => {
  await mount({}, "c1");
  const answers: Array<(value: unknown) => void> = [];
  routes["PUT /chats/c1"] = () => new Promise((resolve) => answers.push(resolve));
  // Two clicks before the first answer.
  await click(toggle());
  await click(toggle());
  assert.equal(answers.length, 2);
  limits = { ...LIMITS, chats: { c1: false } };
  await React.act(async () => answers[1]!({ change: null, limits }));
  await settle();
  await React.act(async () => answers[0]!({ change: null, limits: LIMITS }));
  await settle();
  assert.equal(toggle()?.getAttribute("aria-pressed"), "true");
});

const TERMINAL = {
  id: "t1",
  phone_id: "p1",
  phone_name: "Dana’s phone",
  folder_name: "app",
  opened_at: "2026-01-01T00:00:00+00:00",
};
const statuses = (header: Element) =>
  [...header.querySelectorAll('[role="status"]')].map((line) => line.textContent);

void test("an open phone terminal shows the phone, and End closes it", async () => {
  let terminals = [TERMINAL];
  routes["GET /terminals"] = () => terminals;
  // The phone has no session now, and its terminal goes on.
  const header = await mount({ terminal: true, connected: [] }, "c1");
  assert.deepEqual(statuses(header), ["Phone terminal open: \u2068Dana’s phone\u2069"]);
  const end = header.querySelector(
    'button[aria-label="End the terminal of \u2068Dana’s phone\u2069"]',
  );
  assert.equal(end?.textContent, "End");
  routes["DELETE /terminals/t1"] = () => {
    terminals = [];
    return undefined;
  };
  await click(end);
  assert.deepEqual(calls, ["GET /terminals", "DELETE /terminals/t1", "GET /terminals"]);
  assert.deepEqual(statuses(header), []);
  assert.deepEqual(confirmed, []);
});

void test("the header asks for no terminals while their switch is off", async () => {
  const header = await mount({ terminal: false }, "c1");
  assert.deepEqual(calls, []);
  assert.deepEqual(statuses(header), []);
});

void test("a late list does not bring an ended terminal back", async () => {
  const lists: Array<(value: unknown) => void> = [];
  routes["GET /terminals"] = () => [TERMINAL];
  const header = await mount({ terminal: true }, "c1");
  routes["GET /terminals"] = () => new Promise((resolve) => lists.push(resolve));
  // A read that began before the end.
  const late = prefetchResource("local:remote-terminals", getRemoteTerminals);
  await settle();
  await click(header.querySelector('button[aria-label^="End the terminal"]'));
  assert.equal(lists.length, 2);
  await React.act(async () => lists[1]!([]));
  await settle();
  assert.deepEqual(statuses(header), []);
  await React.act(async () => lists[0]!([TERMINAL]));
  await late;
  await settle();
  assert.deepEqual(statuses(header), []);
});

void test("a terminal that did not end stays in the header", async () => {
  routes["GET /terminals"] = () => [TERMINAL];
  const header = await mount({ terminal: true }, "c1");
  routes["DELETE /terminals/t1"] = () => {
    throw new TypeError("network");
  };
  await click(header.querySelector('button[aria-label^="End the terminal"]'));
  assert.equal(statuses(header).length, 1);
});

void test("the line keeps the direction of the name in a Hebrew page", async () => {
  page.__APP_MESSAGES__ = buildActiveCatalog("he");
  routes["GET /terminals"] = () => [TERMINAL];
  const header = await mount({ terminal: true }, "c1");
  // Hebrew text, and then the name with its own direction.
  assert.match(statuses(header)[0]!, /^[\u05d0-\u05ea ]+: \u2068Dana’s phone\u2069$/);
  const line = header.querySelector('[role="status"]')!.parentElement!;
  // No class with a fixed side, so the row turns with the page.
  assert.doesNotMatch(line.innerHTML + line.className, /\b(?:left|right|ml|mr|pl|pr)-/);
  assert.match(line.querySelector("button")!.textContent, /^[\u05d0-\u05ea]+$/);
});

const OPEN_CHATS = new Map([["k", { conversationId: "c1" }]]);
const ignorePlan = () => {};
/** The part of the chat panel that follows the phones, with the header only in some layouts. */
function Panel({ header }: { header: boolean }) {
  const { chats } = usePhoneChats(OPEN_CHATS, ignorePlan);
  return (
    <TooltipProvider>
      <output>{chats.get("k")?.model}</output>
      {header && <PhoneControlStatus conversationId="c1" />}
    </TooltipProvider>
  );
}
const settingsOf = (change: number, model: string) => ({
  c1: { change, model, effort: null, fast: false, ultrafast: false, mode: "supervised" as const, plan: false },
});

void test("the panel follows the phones in each layout, with one read in a period", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const show = async (header: boolean) => {
    await React.act(async () => root.render(<Panel header={header} />));
    await settle();
  };
  const period = async () => {
    reads = 0;
    await React.act(async () => mock.timers.tick(5_000));
    await settle();
    return reads;
  };
  const model = () => container.querySelector("output")?.textContent;
  try {
    limits = { ...LIMITS, chat_settings: settingsOf(1, "codex-cli/a") };
    await show(false);
    assert.equal(model(), "codex-cli/a");
    limits = { ...LIMITS, chat_settings: settingsOf(2, "codex-cli/b") };
    assert.equal(await period(), 1);
    assert.equal(model(), "codex-cli/b");

    await show(true);
    assert.equal(await period(), 1);
    // The header goes away, and the panel still reads.
    await show(false);
    assert.equal(await period(), 1);

    limits = { ...LIMITS, enabled: false };
    await period();
    assert.equal(await period(), 0);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
    mock.timers.reset();
  }
});

void test("the panel reads nothing on the web", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  const env = page.__APP_ENV__;
  page.__APP_ENV__ = { apiUrl: "http://127.0.0.1:8000", localMode: false };
  const root = createRoot(document.createElement("div"));
  try {
    reads = 0;
    await React.act(async () => root.render(<Panel header={false} />));
    await settle();
    await React.act(async () => mock.timers.tick(15_000));
    await settle();
    assert.equal(reads, 0);
  } finally {
    await React.act(async () => root.unmount());
    page.__APP_ENV__ = env;
    mock.timers.reset();
  }
});
