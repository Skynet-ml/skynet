/*
 * Mounts the T3 Connect settings in jsdom, with a fake backend. No service exists here.
 * t3-connect.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { ConnectLink, ConnectState, GuestLinkOverview, JoinRequest } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type * as Broadcast from "@/shared/lib/device-prefs";
import type * as Feature from "./index";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://127.0.0.1/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  DocumentFragment: dom.window.DocumentFragment,
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  customElements: dom.window.customElements,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://127.0.0.1", appVersion: "", localMode: true };

const root = `${process.cwd()}/src/`;
const jiti = createJiti(import.meta.url, {
  jsx: { runtime: "classic" },
  alias: { "@/": root },
  moduleCache: true,
});
function stub(id: string, exports: Record<string, unknown>, resolved = jiti.resolve(id)) {
  const module = new Module(resolved);
  module.exports = exports;
  module.loaded = true;
  jiti.cache[resolved] = module as (typeof jiti.cache)[string];
}

const toasts: string[] = [];
/** The notice that is open now. The person's own close calls `onClose`, and so does `dismiss`, as in the real package. */
let notice: { content: React.ReactNode; onClose: () => void } | null = null;
const closeNotice = () => {
  const open = notice;
  notice = null;
  open?.onClose();
};
const { ToastContainer, toast: realToast } = await import("react-toastify");
/** True when the real package shows the notices. */
let real = false;
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  {
    cssTransition: () => null,
    toast: {
      error: (message: string) => toasts.push(message),
      success: (message: string) => toasts.push(message),
      info: (content: React.ReactNode, options: { onClose: () => void }) => {
        if (real) return realToast.info(content, options);
        notice = { content, ...options };
        return "notice";
      },
      dismiss: (id: string) => (real ? realToast.dismiss(id) : closeNotice()),
    },
  },
  fileURLToPath(import.meta.resolve("react-toastify")),
);

/** Skynet's backend: `answers` has the reply of each engine method, and `lines` feeds the open watches. */
const calls: Array<{ method: string; args: unknown }> = [];
let answers: Record<string, () => unknown> = {};
let engineState = "ready";
const lines = new Map<string, ReadableStreamDefaultController<Uint8Array>>();
const json = (body: unknown, status = 200) => Response.json(body, { status });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname.split("/local/engine/")[1] ?? "";
  if (path === "status") return json({ state: engineState, message: null });
  const method = path.replace("v1/", "");
  const body = init?.body ? JSON.parse(String(init.body)) : null;
  if (method.endsWith("/watch")) {
    if (answers[method]) return answers[method]() as Response;
    return new Response(new ReadableStream<Uint8Array>({ start: (controller) => void lines.set(method, controller) }));
  }
  calls.push({ method, args: body?.args ?? body });
  const answer = answers[method]?.() ?? null;
  return answer instanceof Response ? answer : json({ result: answer, chatId: body?.chatId });
}) as typeof fetch;

const { act } = React;
const { createRoot } = await import("react-dom/client");
const host = document.body.appendChild(document.createElement("div"));
let view: ReturnType<typeof createRoot>;
const settle = () => act(async () => void (await new Promise((done) => setTimeout(done, 30))));
const send = async (method: string, value: unknown) => {
  await act(async () => lines.get(method)!.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value })}\n`)));
  await settle();
};
const text = () => document.body.textContent ?? "";
const button = (name: string) =>
  [...document.querySelectorAll("button")].find((each) => (each.getAttribute("aria-label") ?? each.textContent?.trim()) === name);
const press = async (name: string) => {
  const found = button(name);
  assert.ok(found, `no button "${name}" in: ${text()}`);
  await act(async () => found.click());
  await settle();
};
const called = (method: string) => calls.filter((call) => call.method === method).map((call) => call.args);

const { readDevicePrefs, setDevicePrefs } = await jiti.import<typeof Broadcast>("@/shared/lib/device-prefs");
const { ConnectSection, JoinNotice } = await jiti.import<typeof Feature>("./index.ts");

const NOT_SET_UP: ConnectState = {
  configured: false,
  service: null,
  signInHost: null,
  connectConfig: null,
  signIn: { status: "signed_out" },
  link: null,
  approveDevices: false,
  waiting: [],
  trusted: [],
  computers: null,
  joining: [],
  emailSignIn: { status: "off" },
};
const SIGNED_OUT: ConnectState = {
  ...NOT_SET_UP,
  configured: true,
  service: "relay.example.test",
  signInHost: "login.example.test",
};
const SIGNED_IN: ConnectState = { ...SIGNED_OUT, signIn: { status: "signed_in", account: "person@example.invalid" } };
const LINK: ConnectLink = {
  revoked: false,
  tunnel: true,
  publish: false,
  holdWebhooks: false,
  liveActivities: false,
  address: "https://computer.example.test",
  toolsUrl: "https://computer.example.test/mcp",
  reach: null,
};
const NO_GUESTS: GuestLinkOverview = { enabled: false, links: [] };

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  notice = null;
  answers = { "guestLinks/overview": () => NO_GUESTS };
  engineState = "ready";
  lines.clear();
  localStorage.clear();
  view = createRoot(host);
});
afterEach(async () => {
  await act(async () => setDevicePrefs({ coverPrivate: false, joinNotices: true, joinNoticesMutedUntil: 0 }));
  await act(async () => view.unmount());
});
after(() => dom.window.close());

const show = async (state?: ConnectState) => {
  await act(async () => view.render(<ConnectSection />));
  await settle();
  if (state) await send("connect/watch", state);
};
const toggle = (label: string) => {
  const found = [...document.querySelectorAll<HTMLButtonElement>('[role="switch"]')].find((each) => {
    const names = (each.getAttribute("aria-labelledby") ?? "").split(" ").map((id) => document.getElementById(id)?.textContent);
    return each.getAttribute("aria-label") === label || names.includes(label);
  });
  assert.ok(found, `no switch "${label}" in: ${text()}`);
  return found;
};
const flip = async (label: string) => {
  await act(async () => toggle(label).click());
  await settle();
};
const refused = (reason: string) => () => json({ code: "refused", message: "raw engine text", reason }, 409);

void test("nothing shows while the engine is off", async () => {
  engineState = "off";
  await show();
  assert.equal(text(), "");
});

void test("without a service it says so, offers no sign-in and sends nothing", async () => {
  await show(NOT_SET_UP);
  assert.ok(text().includes("T3 Connect is off: it needs an online service, and this version of the app has none. Nothing is sent."));
  assert.ok(text().includes("Guest links, webhooks from outside and sign-in to your other computers do not work."));
  assert.equal(button("Sign in"), undefined);
  assert.equal(toggle("Guest links").disabled, true);
  assert.deepEqual(calls.filter(({ method }) => method.startsWith("connect/")), []);
});

void test("a link that is still there can end without a service", async () => {
  await show({ ...NOT_SET_UP, link: { ...LINK, tunnel: false, publish: true } });
  assert.equal(toggle("Public address").disabled, true);
  await flip("Notices on your phone");
  assert.ok(text().includes("End the link of this computer?"));
  await press("Turn off");
  assert.deepEqual(called("connect/setAccess"), [[{ tunnel: false, publish: false, holdWebhooks: false }]]);
});

void test("the sign-in names the host that gets the account, shows the code and can stop", async () => {
  await show(SIGNED_OUT);
  assert.ok(text().includes("You sign in on login.example.test"));
  assert.equal(toggle("Public address").disabled, true);
  await press("Sign in");
  assert.deepEqual(called("connect/signIn"), [[]]);
  await send("connect/watch", {
    ...SIGNED_OUT,
    signIn: { status: "waiting", code: "ABCD-EFGH", url: "https://login.example.test/device", expiresAt: "2030-01-01T00:00:00.000Z" },
  });
  assert.ok(text().includes("ABCD-EFGH"));
  assert.equal(document.querySelector("a")?.getAttribute("href"), "https://login.example.test/device");
  await press("Cancel");
  assert.deepEqual(called("connect/cancelSignIn"), [[]]);
});

void test("the sign-out says that links to other computers stay, with and without a link of this computer", async () => {
  await show(SIGNED_IN);
  assert.ok(text().includes("Links to other computers stay when you sign out."));
  await send("connect/watch", { ...SIGNED_IN, link: LINK });
  assert.ok(text().includes("The link of this computer stays when you sign out."));
  assert.ok(text().includes("Links to other computers stay when you sign out."));
});

void test("on asks first and says what goes where, and only then changes", async () => {
  await show(SIGNED_IN);
  await flip("Notices on your phone");
  assert.ok(text().includes("relay.example.test gets the title, project name, model and status"));
  assert.deepEqual(called("connect/setAccess"), []);
  await press("Turn on");
  assert.deepEqual(called("connect/setAccess"), [[{ tunnel: false, publish: true }]]);
});

void test("the tunnel program downloads only after its own question", async () => {
  await show(SIGNED_IN);
  answers["connect/setAccess"] = refused("tunnel_program_missing");
  await flip("Public address");
  assert.ok(text().includes("Your chats then pass through Cloudflare"));
  await press("Turn on");
  assert.ok(text().includes("Download the tunnel program?") && text().includes("github.com"));
  assert.deepEqual(toasts, []);
  answers["connect/setAccess"] = () => null;
  await press("Download and turn on");
  assert.deepEqual(called("connect/setAccess"), [[{ tunnel: true, publish: false }], [{ tunnel: true, publish: false, download: true }]]);
});

void test("a refusal gives its own message and never the engine's text", async () => {
  await show(SIGNED_IN);
  answers["connect/setAccess"] = refused("tunnel_limit");
  await flip("Public address");
  await press("Turn on");
  assert.deepEqual(toasts, ["Your account has no free public address. Turn one off on another computer."]);
});

void test("with a public address: check, approval of devices, and the hold of webhooks", async () => {
  await show({ ...SIGNED_IN, link: LINK });
  assert.ok(text().includes("Not checked yet"));
  await press("Check");
  assert.deepEqual(called("connect/check"), [[]]);
  await flip("Approve new devices");
  assert.deepEqual(called("connect/setDeviceApproval"), [[true]]);
  await flip("Keep webhook requests while offline");
  assert.ok(text().includes("relay.example.test stores each request, with its content, for up to 24 hours"));
  await press("Turn on");
  assert.deepEqual(called("connect/setAccess"), [[{ tunnel: true, publish: false, holdWebhooks: true }]]);
});

void test("a service that cannot hold webhooks shows no switch for it", async () => {
  await show({ ...SIGNED_IN, link: { ...LINK, holdWebhooks: null } });
  assert.ok(!text().includes("Keep webhook requests"));
});

void test("a removed computer links again with the same choice", async () => {
  await show({ ...SIGNED_IN, link: { ...LINK, revoked: true } });
  await press("Link again");
  assert.deepEqual(called("connect/setAccess"), [[{ tunnel: true, publish: false, holdWebhooks: false }]]);
});

void test("a device waits with its code: approve or refuse it, and remove a trusted one after a question", async () => {
  await show({
    ...SIGNED_IN,
    link: LINK,
    approveDevices: true,
    waiting: [{ id: "wait-1", code: "42-17", label: "Phone" }],
    trusted: [{ id: "key-1", code: "11-22", label: "Tablet" }],
  });
  assert.ok(text().includes("Check that the device shows 42-17."));
  await press("Approve");
  await press("Refuse Phone");
  assert.deepEqual(called("connect/approveDevice"), [["wait-1"]]);
  assert.deepEqual(called("phoneAccess/cancelLink"), [["wait-1"]]);
  await press("Remove Tablet");
  assert.deepEqual(called("connect/revokeDevice"), []);
  await press("Remove");
  assert.deepEqual(called("connect/revokeDevice"), [["key-1"]]);
});

void test("guest links turn on with a public address, and each open link can stop", async () => {
  answers["guestLinks/overview"] = () => ({
    enabled: true,
    links: [{ chatId: "chat-1", id: "share-1", title: "Fix the parser", guestName: "Sam", expiresAt: "2099-01-01T00:00:00.000Z" }],
  });
  await show({ ...SIGNED_IN, link: LINK });
  assert.ok(text().includes("Sam follows this chat"));
  await press("Stop sharing Fix the parser");
  await press("Stop sharing");
  assert.deepEqual(called("guestLinks/close"), [["chat-1", "share-1"]]);
  await flip("Guest links");
  assert.ok(text().includes("Every guest link stops now."));
  await press("Turn off");
  assert.deepEqual(called("guestLinks/setEnabled"), [[false]]);
});

void test("a shared screen shows no account, address, device or guest", async () => {
  answers["guestLinks/overview"] = () => ({ enabled: true, links: [{ chatId: "c", id: "s", title: "Secret chat", guestName: "Sam", expiresAt: null }] });
  await show({ ...SIGNED_IN, link: LINK, trusted: [{ id: "key-1", code: "11-22", label: "Tablet" }] });
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  for (const name of ["person@example.invalid", "computer.example.test", "Tablet", "Secret chat", "Sam"])
    assert.ok(!document.body.innerHTML.includes(name), name);
  assert.ok(text().includes("Hidden while private details are hidden on screen."));
});

void test("a watch that fails offers another try", async () => {
  answers["connect/watch"] = () => json({ code: "unsupported", message: "raw engine text" }, 422);
  await show();
  await settle();
  assert.ok(text().includes("T3 Connect did not load."));
  delete answers["connect/watch"];
  await press("Try again");
  await send("connect/watch", NOT_SET_UP);
  assert.ok(text().includes("T3 Connect is off: it needs an online service"));
});

const JOIN: JoinRequest = {
  id: "join-1",
  code: "ABCD-1234",
  name: "Studio",
  system: "Linux",
  version: "1.2.3",
  seenFrom: "Example City",
  waits: true,
  createdAt: new Date(Date.now() - 1000).toISOString(),
  expiresAt: new Date(Date.now() + 600_000).toISOString(),
};
const asks = (...joining: JoinRequest[]): ConnectState => ({ ...SIGNED_IN, joining });
const watchJoins = async (state: ConnectState) => {
  await act(async () => view.render(<JoinNotice />));
  await settle();
  await send("connect/watch", state);
};
/** Presses Review in the open notice. */
const review = async () => {
  assert.ok(notice);
  const place = document.body.appendChild(document.createElement("div"));
  const shown = createRoot(place);
  await act(async () => shown.render(notice!.content));
  await press("Review");
  await act(async () => shown.unmount());
  place.remove();
};

void test("a computer that asks to join is added with the code that the person compared", async () => {
  await show(asks(JOIN));
  await press("Review Studio");
  assert.ok(text().includes("ABCD-1234"));
  assert.ok(text().includes("Seen from Example City"));
  answers["connect/allowJoin"] = () => asks({ ...JOIN, waits: false });
  await press("Add the computer");
  assert.deepEqual(called("connect/allowJoin"), [["join-1", "ABCD-1234"]]);
});

void test("a request that gets another key after it was opened can only be rejected", async () => {
  await show(asks(JOIN));
  await press("Review Studio");
  await send("connect/watch", asks({ ...JOIN, code: "WXYZ-9999" }));
  assert.ok(text().includes("The key of this request does not match. Reject it."));
  assert.ok(!text().includes("WXYZ-9999"));
  assert.equal(button("Add the computer"), undefined);
  await press("Reject");
  assert.deepEqual(called("connect/rejectJoin"), [["join-1"]]);
  assert.deepEqual(called("connect/allowJoin"), []);
});

void test("the notice of a join request opens the review, and Not now keeps others away for a day", async () => {
  await watchJoins(asks(JOIN));
  await review();
  assert.ok(text().includes("ABCD-1234"));
  await press("Not now");
  const until = readDevicePrefs().joinNoticesMutedUntil;
  assert.ok(until > Date.now() + 23 * 3_600_000);
  await send("connect/watch", asks({ ...JOIN, id: "join-2" }));
  assert.equal(notice, null);
  assert.deepEqual(called("connect/rejectJoin"), []);
});

void test("a closed notice is a not now, but a request that goes away is not", async () => {
  await watchJoins(asks(JOIN));
  assert.ok(notice);
  await send("connect/watch", asks());
  assert.equal(notice, null);
  assert.equal(readDevicePrefs().joinNoticesMutedUntil, 0);
  await send("connect/watch", asks({ ...JOIN, id: "join-2" }));
  await act(async () => closeNotice());
  assert.ok(readDevicePrefs().joinNoticesMutedUntil > Date.now());
});

void test("the notice of the next request shows while the one before still fades out", async () => {
  real = true;
  const container = createRoot(document.body.appendChild(document.createElement("div")));
  try {
    await act(async () => container.render(<ToastContainer />));
    await watchJoins(asks(JOIN));
    assert.ok(text().includes("Studio"), text());
    await send("connect/watch", asks({ ...JOIN, id: "join-2", name: "Laptop" }));
    assert.ok(text().includes("Laptop"), text());
    assert.equal(readDevicePrefs().joinNoticesMutedUntil, 0);
  } finally {
    await act(async () => view.render(null));
    await act(async () => container.unmount());
    real = false;
  }
});

void test("no notice comes with the setting off, on a shared screen, or for an old request", async () => {
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  await watchJoins(asks(JOIN));
  assert.equal(notice, null);
  await act(async () => setDevicePrefs({ coverPrivate: false, joinNotices: false }));
  await settle();
  assert.equal(notice, null);
  await act(async () => setDevicePrefs({ joinNotices: true }));
  await settle();
  await send("connect/watch", asks({ ...JOIN, expiresAt: new Date(Date.now() - 1).toISOString() }, { ...JOIN, id: "x", waits: false }));
  assert.equal(notice, null);
});
