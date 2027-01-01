/*
 * Mounts the links between computers in jsdom, with a fake backend.
 * computer-links.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { ConnectLink, ConnectState, LinkedComputer, PhoneAccessState, SshComputersState, ThisComputer } from "@/features/local-engine/types";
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
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  customElements: dom.window.customElements,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  SVGElement: dom.window.SVGElement,
  KeyboardEvent: dom.window.KeyboardEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
// jsdom does not lay out or scroll.
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
dom.window.HTMLElement.prototype.scrollTo = () => {};
dom.window.matchMedia = globalThis.matchMedia;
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

const opened: string[] = [];
const toasts: string[] = [];
stub("react", React as unknown as Record<string, unknown>);
// The package has another file for `import` than for `require`.
stub(
  "react-toastify",
  {
    cssTransition: () => () => null,
    toast: Object.fromEntries(
      ["error", "info", "success", "warning"].map((kind) => [kind, (message: string) => toasts.push(message)]),
    ),
  },
  fileURLToPath(import.meta.resolve("react-toastify")),
);
// The message list has its own tests, and it needs the whole chat panel.
stub("@/features/agent-panel/engine-thread", { __esModule: true, default: () => <div data-thread /> });
stub("@/features/agent-panel/engine-requests", { __esModule: true, default: () => null });
stub("@/features/agent-panel/engine-choices", { __esModule: true, default: () => null });
stub("@/features/agent-panel/linked-schedules", {
  __esModule: true,
  default: ({ environmentId, onOpenChat }: { environmentId: string; onOpenChat: (id: string) => void }) => (
    <button aria-label="Open the task chat" onClick={() => onOpenChat(`link:${environmentId}:t1`)} />
  ),
});
stub("@/features/experience/project-import", {
  __esModule: true,
  default: ({ environmentId }: { environmentId: string }) => <div>{`Import from ${environmentId}`}</div>,
});
const went: string[] = [];
stub("next/navigation", { useRouter: () => ({ push: (path: string) => went.push(path) }) });
stub("@/features/settings", { useSettingsActions: () => ({ openTo: (tab: string) => opened.push(tab), setOpen: () => {} }) });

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
  const answer = (await answers[method]?.()) ?? null;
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


const { setDevicePrefs } = await jiti.import<typeof Broadcast>("@/shared/lib/device-prefs");
const { ComputerLinksSection } = await jiti.import<typeof Feature>("./index.ts");

const access: PhoneAccessState = {
  network: true,
  tailscale: false,
  tailscalePort: 443,
  canChange: true,
  blocked: false,
  addresses: [{ kind: "network", url: "http://192.0.2.7:48140" }],
  browser: "open",
  links: [],
  devices: [],
  computers: [],
  apps: [],
};
const field = (name: string) => document.querySelector<HTMLInputElement>(`[aria-label="${name}"]`);

beforeEach(() => {
  calls.length = 0;
  went.length = 0;
  toasts.length = 0;
  answers = {};
  engineState = "ready";
  lines.clear();
  localStorage.clear();
  view = createRoot(host);
});
afterEach(() =>
  act(async () => {
    view.unmount();
    setDevicePrefs({ coverPrivate: false });
    delete (dom.window as { skynetDesktop?: unknown }).skynetDesktop;
  }),
);
after(() => dom.window.close());

const show = async () => {
  await act(async () => view.render(<ComputerLinksSection />));
  await settle();
};

const LAPTOP: LinkedComputer = {
  environmentId: "env-a",
  name: "Laptop",
  address: "http://192.0.2.9:48140",
  access: "approval-required",
  status: "online",
  expiresAt: "2099-01-01T00:00:00.000Z",
  lastSeenAt: null,
  unfinishedImport: false,
};
const GUEST = {
  id: "d-1",
  label: "Studio",
  kind: "desktop",
  connected: false,
  pairedAt: "2026-12-30T08:00:00.000Z",
  lastSeenAt: null,
} as const;
const open = async (state = access, linked: LinkedComputer[] = []) => {
  answers["computerLinks/list"] = () => linked;
  await show();
  await send("phoneAccess/watch", state);
};

void test("nothing shows while the engine is off", async () => {
  engineState = "off";
  await show();
  assert.equal(text(), "");
  assert.deepEqual(calls, []);
});

void test("an invite makes one code for the picked address, and cancels it", async () => {
  await open();
  answers["computerLinks/invite"] = () => ({ id: "link-1", code: "skynet-link:abc", expiresAt: new Date(Date.now() + 60_000).toISOString(), name: "My Mac" });
  await press("Create a code");
  assert.deepEqual(called("computerLinks/invite"), []);
  await press("Create the code");
  assert.deepEqual(called("computerLinks/invite"), [[{ address: "http://192.0.2.7:48140", access: "approval-required" }]]);
  assert.ok(text().includes("skynet-link:abc"));
  assert.ok(text().includes("The code works once, until"));
  assert.ok(text().includes("This code links to this computer: My Mac"));
  await press("Cancel the code");
  assert.deepEqual(called("phoneAccess/cancelLink"), [["link-1"]]);
  assert.ok(!text().includes("skynet-link:abc"));
});

void test("a code that expired leaves the screen, and a refusal shows no engine text", async () => {
  await open();
  answers["computerLinks/invite"] = () => ({ id: "link-1", code: "skynet-link:abc", expiresAt: new Date(Date.now() + 10).toISOString() });
  await press("Create a code");
  await press("Create the code");
  await settle();
  assert.ok(!text().includes("skynet-link:abc"));
  assert.ok(text().includes("The code expired. Create a new one."));
  answers["computerLinks/invite"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await press("Create the code");
  assert.ok(text().includes("The code was not created. Try again."));
  assert.ok(!text().includes("raw engine text"));
});

void test("without an address there is no invite, and the text names the switches", async () => {
  await open({ ...access, network: false, addresses: [] });
  assert.equal(button("Create a code"), undefined);
  assert.ok(text().includes("turn on network access or Tailscale HTTPS"));
  assert.ok(button("Paste a code"));
});

void test("a pasted code links the computer, and a refused code says why", async () => {
  await open();
  await press("Paste a code");
  assert.equal(button("Connect")?.disabled, true);
  const input = field("Link code")!;
  assert.equal(input.type, "password");
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, " skynet-link:xyz ");
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  answers["computerLinks/connect"] = () => json({ code: "refused", message: "raw engine text", reason: "code_refused" }, 409);
  await press("Connect");
  assert.ok(text().includes("The code expired or is used already."), text());
  assert.ok(!text().includes("raw engine text"));
  answers["computerLinks/connect"] = () => ({ environmentId: "env-a", name: "Laptop" });
  answers["computerLinks/list"] = () => [LAPTOP];
  await press("Connect");
  assert.deepEqual(called("computerLinks/connect"), [["skynet-link:xyz"], ["skynet-link:xyz"]]);
  assert.deepEqual(toasts, ["Laptop is linked."]);
  assert.ok(text().includes("Connected now"));
});

void test("the name and the picture of this computer change, and a refused change goes back", async () => {
  let mine: ThisComputer = { name: "Machine", ownName: false, kind: "laptop", foundKind: "laptop", previewTunnel: true };
  answers["computerLinks/here"] = () => mine;
  answers["computerLinks/looks"] = () => ({ "env-a": { name: "New name", kind: "server" } });
  answers["computerLinks/changeHere"] = () => (mine = { ...mine, name: "Studio", ownName: true });
  await open(access, [LAPTOP]);
  assert.match(text(), /New name/, "a linked computer shows the name that it has now");
  const name = field("Name of this computer")!;
  assert.deepEqual([name.value, name.placeholder, name.maxLength], ["", "Machine", 64]);
  const write = async (value: string) => {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(name, value);
      name.dispatchEvent(new window.Event("input", { bubbles: true }));
    });
    await act(async () => void name.dispatchEvent(new window.FocusEvent("focusout", { bubbles: true })));
    await settle();
  };
  await write(" Studio ");
  assert.deepEqual(called("computerLinks/changeHere"), [[{ name: "Studio" }]]);
  assert.equal(name.value, "Studio");
  answers["computerLinks/changeHere"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await write("Other");
  assert.equal(name.value, "Studio");
  assert.equal(toasts.length, 1);
  assert.doesNotMatch(toasts[0]!, /raw engine text/);
  const servers = () => document.querySelector<HTMLButtonElement>('[role="switch"]')!;
  assert.equal(servers().getAttribute("aria-checked"), "true");
  answers["computerLinks/changeHere"] = () => (mine = { ...mine, previewTunnel: false });
  await act(async () => servers().click());
  await settle();
  assert.deepEqual(called("computerLinks/changeHere").at(-1), [{ previewTunnel: false }]);
  assert.equal(servers().getAttribute("aria-checked"), "false");

  const failures: Array<() => void> = [];
  answers["computerLinks/changeHere"] = () =>
    new Promise((resolve) => failures.push(() => resolve(json({ code: "internal", message: "no" }, 500))));
  await act(async () => servers().click());
  assert.equal(servers().getAttribute("aria-checked"), "true");
  await write("Third");
  assert.equal(failures.length, 2);
  await act(async () => failures.forEach((fail) => fail()));
  await settle();
  assert.equal(servers().getAttribute("aria-checked"), "false", "two refused changes go back to what the engine saved");
  assert.equal(name.value, "Studio");

  const replies: Array<(answer: Response) => void> = [];
  answers["computerLinks/changeHere"] = () => new Promise((resolve) => replies.push(resolve));
  await act(async () => servers().click());
  await write("Fourth");
  await act(async () => replies[1]!(json({ code: "internal", message: "no" }, 500)));
  await settle();
  await act(async () => replies[0]!(json({ result: { ...mine, previewTunnel: true } })));
  await settle();
  assert.equal(servers().getAttribute("aria-checked"), "true", "a late answer shows after the newer change failed");
});

void test("schedules and imports open for a computer that is in use, and not for an expired link", async () => {
  const full = { ...LAPTOP, access: "full-access" } as const;
  await open(access, [full, { ...full, environmentId: "env-b", name: "Old one", status: "expired" }]);
  assert.equal(button("Schedules on Old one"), undefined);
  assert.equal(button("Import chats on Old one"), undefined);
  await press("Import chats on Laptop");
  assert.ok(text().includes("Import from env-a"));
  await act(async () => void document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
  await settle();
  assert.ok(!text().includes("Import from env-a"));
  await press("Schedules on Laptop");
  await press("Open the task chat");
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 2, "the chat opens over the tasks");
});

void test("a paired browser opens only the work of a linked computer that its link allows", async () => {
  const page = dom.window as unknown as { __APP_ENV__: unknown };
  const before = page.__APP_ENV__;
  const full = { ...LAPTOP, access: "full-access" } as const;
  page.__APP_ENV__ = { apiUrl: "http://127.0.0.1", appVersion: "", localMode: true, paired: true, pairedScopes: "orchestration:read access:read" };
  try {
    await open(access, [full]);
    assert.ok(button("Schedules on Laptop"));
    assert.equal(button("Import chats on Laptop"), undefined);
  } finally {
    page.__APP_ENV__ = before;
  }
});

void test("both directions list their computers, and each ends after a question", async () => {
  await open({ ...access, computers: [GUEST] }, [LAPTOP, { ...LAPTOP, environmentId: "env-b", name: "Old one", status: "expired" }]);
  assert.ok(text().includes("The link no longer works."));
  answers["computerLinks/disconnect"] = () => ({ endedThere: false });
  await press("Remove Laptop");
  assert.deepEqual(called("computerLinks/disconnect"), []);
  await press("Remove");
  assert.deepEqual(called("computerLinks/disconnect"), [["env-a"]]);
  assert.equal(toasts.length, 1);
  assert.ok(toasts[0]!.includes("the other computer did not answer"));
  await press("Remove Studio");
  await press("Remove");
  assert.deepEqual(called("phoneAccess/revokeDevice"), [["d-1"]]);
});

void test("an unfinished import shows, and the end of its link says what stays open", async () => {
  await open(access, [LAPTOP]);
  assert.doesNotMatch(text(), /broke off/);
  await press("Remove Laptop");
  assert.doesNotMatch(text(), /can have full access/);
  await press("Cancel");

  await act(async () => view.render(null));
  await open(access, [{ ...LAPTOP, access: "full-access", status: "offline", unfinishedImport: true }]);
  assert.match(text(), /An import on Laptop broke off/);
  await press("Remove Laptop");
  assert.match(text(), /some chats there can have full access/);
  answers["computerLinks/disconnect"] = () => ({ endedThere: false, unfinishedImport: true });
  await press("Remove");
  assert.deepEqual(called("computerLinks/disconnect"), [["env-a"]]);
  assert.equal(toasts.length, 1);
  assert.match(toasts[0]!, /Link the computer again with full access/);
});

void test("without a working link with full access, an unfinished import asks for one and promises no repair", async () => {
  for (const link of [{ access: "approval-required" }, { status: "expired" }] as const) {
    await open(access, [{ ...LAPTOP, ...link, unfinishedImport: true }]);
    assert.match(text(), /An import on Laptop did not end.*link the computer again with full access/);
    assert.doesNotMatch(text(), /Skynet makes sure/);
    await press("Remove Laptop");
    assert.match(text(), /The repair needs a new link with full access/);
    assert.doesNotMatch(text(), /Skynet tries to fix/);
    await press("Cancel");
    await act(async () => view.render(null));
  }
});

void test("a list that does not load can load again", async () => {
  answers["computerLinks/list"] = () => json({ code: "internal", message: "raw engine text" }, 500);
  await show();
  assert.ok(text().includes("The linked computers did not load."));
  answers["computerLinks/list"] = () => [LAPTOP];
  await press("Try again");
  await send("phoneAccess/watch", access);
  assert.ok(text().includes("Laptop"));
});

void test("a policy that closes remote access takes the codes away and says who did it", async () => {
  await open({ ...access, blocked: true }, [LAPTOP]);
  assert.ok(text().includes("The organization that manages this computer does not allow access from other devices."));
  assert.equal(button("Create a code"), undefined);
  assert.ok(text().includes("Laptop"));
});

void test("a policy without linked computers says so, and leaves only the way to end a link", async () => {
  answers["managedPolicy/get"] = () => ({
    organization: "Acme",
    supportUrl: null,
    values: {},
    limits: { linkedEnvironments: false },
    lockedSettings: [],
  });
  const STRONG: LinkedComputer = { ...LAPTOP, access: "full-access" };
  await open({ ...access, computers: [GUEST] }, [STRONG]);
  assert.ok(text().includes("Acme does not allow linked computers."));
  for (const name of ["Paste a code", "Create a code", "Chats on Laptop", "New chat"]) assert.equal(button(name), undefined, name);
  assert.equal(document.querySelector("[role=switch]"), null);
  assert.ok(button("Remove Studio"));
  await press("Remove Laptop");
  await press("Remove");
  assert.deepEqual(called("computerLinks/disconnect"), [["env-a"]]);
  // With no link left, the rows for links have nothing to do.
  await act(async () => view.unmount());
  view = createRoot(host);
  await open(access, []);
  assert.ok(text().includes("Acme does not allow linked computers."));
  assert.ok(!text().includes("Linked computers"));
});

void test("a shared screen shows no computer, no code and no way to remove one", async () => {
  await open({ ...access, computers: [GUEST] }, [LAPTOP]);
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  assert.ok(text().includes("Hidden while private details are hidden on screen."));
  for (const name of ["Laptop", "Studio"]) assert.ok(!text().includes(name));
  for (const name of ["Remove Laptop", "Create a code", "Paste a code"]) assert.equal(button(name), undefined);
});

void test("a shared screen hides the email of the account, also in an open dialog", async () => {
  await open();
  await send("connect/watch", { ...ACCOUNT, computers: [IN_ACCOUNT], emailSignIn: { status: "code_sent", email: "me@example.invalid" } });
  await press("Connect to Studio");
  assert.ok(text().includes("me@example.invalid"));
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  assert.ok(!text().includes("me@example.invalid") && !text().includes("Studio"));
  assert.equal(field("Code from the email"), null);
});

const STUDIO: LinkedComputer = { ...LAPTOP, environmentId: "env-b", name: "Studio", access: "full-access" };
const CHATS = [
  { id: "link:a:1", title: "Fix the login", folder: "/work/app", status: "running", needsAnswer: false, updatedAt: "2026-12-30T08:00:00.000Z" },
  { id: "link:a:2", title: "", folder: "/work/site", status: "waiting", needsAnswer: true, updatedAt: "2026-12-30T07:00:00.000Z" },
];

void test("only a full link offers the chats of its computer, and a lower one says what it needs", async () => {
  await open(access, [LAPTOP]);
  assert.equal(button("Chats on Laptop"), undefined);
  assert.equal(button("New chat"), undefined);
  assert.ok(text().includes("the link needs full access"));
  await act(async () => view.unmount());
  view = createRoot(host);
  await open(access, [{ ...STUDIO, status: "offline" }]);
  assert.equal(button("Chats on Studio"), undefined);
  assert.equal(button("New chat"), undefined);
  assert.ok(!text().includes("the link needs full access"));
});

void test("a linked computer with full access makes the code for a third one, and a refusal says why", async () => {
  await open(access, [LAPTOP, STUDIO]);
  assert.equal(button("Link another computer to Laptop"), undefined);
  answers["computerLinks/inviteTo"] = () => json({ code: "refused", message: "raw engine text", reason: "old_app" }, 409);
  await press("Link another computer to Studio");
  await press("Create the code");
  assert.ok(text().includes("The two computers have different Skynet versions"), text());
  assert.ok(!text().includes("raw engine text"));
  answers["computerLinks/inviteTo"] = () => ({ code: "skynet-link:third", expiresAt: new Date(Date.now() + 60_000).toISOString(), name: "Studio" });
  await press("Create the code");
  assert.deepEqual(called("computerLinks/inviteTo").at(-1), ["env-b", "approval-required"]);
  assert.ok(text().includes("skynet-link:third"));
  assert.ok(text().includes("This code links to Studio."));
  assert.equal(button("Cancel the code"), undefined);
  await press("Done");
  assert.ok(!text().includes("skynet-link:third"));
});

void test("the chats of a linked computer show their state, open live, and say why they do not load", async () => {
  await open(access, [STUDIO]);
  answers["computerLinks/chats"] = () => json({ code: "refused", message: "raw engine text", reason: "offline" }, 409);
  await press("Chats on Studio");
  assert.deepEqual(called("computerLinks/chats"), [["env-b"]]);
  assert.ok(text().includes("The other computer did not answer."), text());
  assert.ok(!text().includes("raw engine text"));
  answers["computerLinks/chats"] = () => CHATS;
  await press("Try again");
  for (const part of ["Fix the login", "Working · app", "Untitled chat", "Needs input · site"]) assert.ok(text().includes(part), `"${part}" is not in: ${text()}`);
  assert.equal(lines.has("movedChat/watch"), false);
  await press("Fix the loginWorking · app");
  await send("movedChat/watch", { title: "Fix the login", computer: "", messages: [], hasEarlier: false, working: true, canAnswer: false, model: { account: "codex", model: "m" }, permissionMode: "auto", interactionMode: "default" });
  assert.ok(text().includes("The agent works now on Studio"), text());
});

void test("a typed port of a linked computer opens here, is in the list, and closes again", async () => {
  const pages: unknown[] = [];
  dom.window.open = ((url: unknown) => void pages.push(url)) as unknown as typeof dom.window.open;
  let ports = [{ environmentId: "env-other", port: 1, localPort: 1 }];
  answers["computerLinks/ports"] = () => ports;
  await open(access, [LAPTOP, { ...STUDIO, status: "offline" }]);
  assert.equal(button("Ports of Laptop"), undefined, "the link has no full access");
  await press("Ports of Studio");
  assert.ok(text().includes("No port of Studio is open here."), text());
  const type = (value: string) =>
    act(async () => {
      const input = field("Port on Studio")!;
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  for (const wrong of ["0", "65536", "3e3", "-1"]) {
    await type(wrong);
    assert.equal((button("Open here") as HTMLButtonElement).disabled, true, wrong);
  }
  await type("5173");
  answers["computerLinks/openPort"] = () => json({ code: "refused", message: "raw engine text", reason: "tunnel_off" }, 409);
  await press("Open here");
  assert.match(toasts.at(-1)!, /^Studio does not let other computers open its servers/);
  answers["computerLinks/openPort"] = () => {
    ports = [...ports, { environmentId: "env-b", port: 5173, localPort: 49152 }];
    return { localPort: 49152 };
  };
  await press("Open here");
  assert.deepEqual(called("computerLinks/openPort"), [["env-b", 5173], ["env-b", 5173]]);
  assert.match(toasts.at(-1)!, /localhost:49152/);
  assert.equal(field("Port on Studio")!.value, "");
  await press("Open localhost:49152");
  assert.deepEqual(pages, ["http://localhost:49152"]);
  assert.ok(button("Copy localhost:49152"));
  answers["computerLinks/closePort"] = () => void (ports = []);
  await press("Stop opening localhost:49152 here");
  assert.deepEqual(called("computerLinks/closePort"), [["env-b", 5173]]);
  assert.ok(text().includes("No port of Studio is open here."));
});

void test("a computer without chats says so", async () => {
  await open(access, [STUDIO]);
  answers["computerLinks/chats"] = () => [];
  await press("Chats on Studio");
  assert.ok(text().includes("Studio has no chats yet."));
});

void test("a new chat starts with the picked project, model and mode, and then opens", async () => {
  await open(access, [STUDIO]);
  answers["computerLinks/startOptions"] = () => ({
    projects: [{ key: "p", name: "app", computers: ["env-b"] }],
    models: [
      { key: "x", name: "Elsewhere", accountName: "One", computers: ["env-z"] },
      { key: "m", name: "Large", accountName: "One", computers: ["env-b"] },
    ],
    missing: ["Tower"],
  });
  await press("New chat");
  assert.ok(text().includes("Computers that did not answer: Tower"));
  assert.ok(text().includes("Large · One"), "only a model of a computer with the project");
  assert.equal(button("Start the chat")!.disabled, true);
  const message = document.querySelector<HTMLTextAreaElement>('[aria-label="What must the agent do?"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(message), "value")!.set!.call(message, "Fix it");
    message.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
  answers["computerLinks/start"] = () => json({ code: "refused", message: "raw engine text", reason: "no_computer" }, 409);
  await press("Start the chat");
  assert.ok(text().includes("No computer with this project and model is free now."), text());
  assert.equal(message.value, "Fix it");
  answers["computerLinks/start"] = () => ({ id: "link:a:9", name: "Studio" });
  await press("Start the chat");
  const [first, second] = called("computerLinks/start") as Array<[{ chatId: string }]>;
  const { chatId, ...rest } = second![0];
  assert.deepEqual(rest, { project: "p", model: "m", text: "Fix it", permissionMode: "approval-required", computer: "env-b" });
  assert.notEqual(chatId, first![0].chatId, "a refused start gets a new chat id");
  await send("movedChat/watch", { title: "Fix it", computer: "Studio", messages: [], hasEarlier: false, working: true, canAnswer: true, model: { account: "codex", model: "m" }, permissionMode: "auto", interactionMode: "default" });
  assert.ok(text().includes("The agent works now on Studio"));
  assert.ok(document.querySelector('[aria-label="Write a message to the chat on Studio"]'));
});

void test("linked computers without a project say what helps", async () => {
  await open(access, [STUDIO]);
  answers["computerLinks/startOptions"] = () => ({ projects: [], models: [], missing: [] });
  await press("New chat");
  assert.ok(text().includes("Open a project on one of them first."), text());
});

const oneChoice = () => ({
  projects: [{ key: "p", name: "app", computers: ["env-b", "here"] }],
  models: [{ key: "m", name: "Large", accountName: "One", computers: ["env-b", "here"] }],
  missing: [],
});
const write = async (value: string) => {
  const message = document.querySelector<HTMLTextAreaElement>('[aria-label="What must the agent do?"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(message), "value")!.set!.call(message, value);
    message.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};

void test("a repeat after a lost answer keeps the chat id, and a changed message gets a new one", async () => {
  await open(access, [STUDIO]);
  answers["computerLinks/startOptions"] = oneChoice;
  answers["computerLinks/start"] = () => json({ code: "disconnected", message: "raw engine text" }, 503);
  await press("New chat");
  await write("Fix it");
  await press("Start the chat");
  answers["computerLinks/start"] = () => json({ code: "refused", reason: "offline", message: "raw engine text" }, 409);
  await press("Start the chat");
  await press("Start the chat");
  await write("Fix it now");
  await press("Start the chat");
  const ids = (called("computerLinks/start") as Array<[{ chatId: string }]>).map(([{ chatId }]) => chatId);
  assert.equal(ids.length, 4);
  assert.deepEqual(ids.slice(0, 3), [ids[0], ids[0], ids[0]]);
  assert.notEqual(ids[3], ids[0]);
  assert.ok(!text().includes("raw engine text"));
});

void test("when this computer has the lowest load, the chat starts here once and opens", async () => {
  await open(access, [STUDIO]);
  await press("Balance the load automatically");
  answers["computerLinks/startOptions"] = oneChoice;
  answers["computerLinks/start"] = () => ({ id: null, name: "Mine", here: { folder: "/work/app", model: { account: "one", model: "m" } } });
  answers["turns"] = () => json({ code: "disconnected", message: "raw engine text" }, 503);
  await press("New chat");
  await write("Fix it\nand test it");
  await press("Start the chat");
  assert.ok(text().includes("The chat did not start on this computer."), text());
  assert.deepEqual(went, []);
  delete answers["turns"];
  await press("Start the chat");
  assert.equal(called("computerLinks/start").length, 1, "the repeat does not choose a computer again");
  const [{ chatId }] = called("computerLinks/start")[0] as [{ chatId: string }];
  const sent = called("turns").map((args) => JSON.stringify(args));
  assert.equal(sent.length, 2);
  assert.equal(sent[0], sent[1]);
  for (const part of [chatId, "/work/app", '"title":"Fix it"', "approval-required"]) assert.ok(sent[1]!.includes(part), `"${part}" is not in ${sent[1]}`);
  assert.deepEqual(went, [`/chat?chat=${chatId}`]);
});

void test("a chat that starts after the user closed the dialog opens only from its message", async () => {
  await open(access, [STUDIO]);
  await press("Balance the load automatically");
  answers["computerLinks/startOptions"] = oneChoice;
  let release = (_: unknown) => {};
  const hold = () => new Promise((done) => (release = done));
  const close = () =>
    act(async () => {
      document.activeElement!.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
  const begin = async () => {
    await press("New chat");
    await write("Fix it");
    await press("Start the chat");
    await close();
    await settle();
    assert.equal(document.querySelector("textarea"), null);
  };
  answers["computerLinks/start"] = hold;
  await begin();
  release({ id: null, name: "Mine", here: { folder: "/work/app", model: { account: "one", model: "m" } } });
  await settle();
  assert.deepEqual(went, []);
  assert.equal(toasts.length, 1);
  const Message = toasts[0] as unknown as React.FC<{ closeToast: () => void }>;
  await act(async () => view.render(<Message closeToast={() => {}} />));
  assert.ok(text().includes("The chat started on Mine."), text());
  await press("Open chat");
  assert.equal(went.length, 1);

  await open(access, [STUDIO]);
  toasts.length = 0;
  await begin();
  release({ id: "link:a:9", name: "Studio" });
  await settle();
  assert.deepEqual(toasts, ["The chat started on Studio."]);
  assert.equal(document.querySelector("[data-thread]"), null);

  toasts.length = 0;
  await begin();
  release(json({ code: "refused", reason: "offline", message: "raw engine text" }, 409));
  await settle();
  assert.equal(toasts.length, 1);
  assert.doesNotMatch(toasts[0]!, /raw engine text/);
});

const pick = async (label: string, level: string) => {
  const trigger = button(label);
  assert.ok(trigger, text());
  const key = (target: Element, value: string) =>
    act(async () => void target.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: value, bubbles: true, cancelable: true })));
  await key(trigger, "Enter");
  await settle();
  const option = [...document.querySelectorAll('[role="option"]')].find((each) => each.textContent === level);
  assert.ok(option, text());
  await key(option, "Enter");
  await settle();
};

const pickWeight = (name: string, level: string) => pick(`How much to use ${name}`, level);
const balance = () => document.querySelector('[role="switch"][aria-label="Balance the load automatically"]')!;

void test("load balancing is off until the user turns it on, and off keeps the weights", async () => {
  await open(access, [STUDIO]);
  assert.equal(balance().getAttribute("aria-checked"), "false");
  assert.equal(button("How much to use Studio")!.disabled, true);
  await press("Balance the load automatically");
  await pickWeight("Studio", "Prefer");
  await press("Balance the load automatically");
  await act(async () => view.unmount());
  view = createRoot(host);
  await open(access, [STUDIO]);
  assert.equal(balance().getAttribute("aria-checked"), "false");
  assert.equal(button("How much to use Studio")!.disabled, true);
  assert.equal(button("How much to use Studio")!.textContent, "Prefer");
  // Off: this computer, or the one that the user picks.
  answers["computerLinks/startOptions"] = oneChoice;
  answers["computerLinks/start"] = () => json({ code: "refused", message: "raw engine text", reason: "no_computer" }, 409);
  await press("New chat");
  await write("Fix it");
  assert.equal(button("Computer")!.textContent, "This computer");
  await press("Start the chat");
  await pick("Computer", "Studio");
  await press("Start the chat");
  const sent = (called("computerLinks/start") as Array<[Record<string, unknown>]>).map(([{ computer, weights }]) => ({ computer, weights }));
  assert.deepEqual(sent, [{ computer: "here", weights: undefined }, { computer: "env-b", weights: undefined }]);
});

void test("with load balancing on, the user can still pick a computer", async () => {
  await open(access, [STUDIO]);
  await press("Balance the load automatically");
  answers["computerLinks/startOptions"] = oneChoice;
  answers["computerLinks/start"] = () => ({ id: "link:a:9", name: "Studio" });
  await press("New chat");
  await write("Fix it");
  assert.equal(button("Computer")!.textContent, "Automatic, the least busy computer");
  await pick("Computer", "Studio");
  await press("Start the chat");
  const [{ computer, weights }] = called("computerLinks/start")[0] as [Record<string, unknown>];
  assert.deepEqual([computer, weights], ["env-b", undefined]);
});

void test("the weight of each computer, this one included, goes with the start and survives a remount", async () => {
  await open(access, [STUDIO, { ...STUDIO, environmentId: "env-off", name: "Tower", status: "offline" }]);
  assert.equal(button("How much to use Studio")!.textContent, "Normal");
  assert.equal(button("How much to use Tower"), undefined);
  await press("Balance the load automatically");
  await pickWeight("Studio", "Prefer");
  await pickWeight("This computer", "Manual only");
  await act(async () => view.unmount());
  view = createRoot(host);
  await open(access, [STUDIO]);
  assert.equal(button("How much to use Studio")!.textContent, "Prefer");
  assert.equal(button("How much to use This computer")!.textContent, "Manual only");
  answers["computerLinks/startOptions"] = oneChoice;
  answers["computerLinks/start"] = () => ({ id: "link:a:9", name: "Studio" });
  await press("New chat");
  await write("Fix it");
  await press("Start the chat");
  const [{ weights }] = called("computerLinks/start")[0] as [{ weights: unknown }];
  assert.deepEqual(weights, { "env-b": 100, here: 0 });
});

const NO_SSH: SshComputersState = { computers: [], adding: null, prompt: null };
const OVER_SSH = {
  environmentId: "env-a",
  name: "Studio",
  wsl: false,
  host: "studio",
  username: "me",
  port: 2222,
  status: "connected",
  problem: null,
} as const;
const type = async (name: string, value: string) => {
  const input = field(name);
  assert.ok(input, `no field "${name}"`);
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};

void test("a computer is added by SSH only after the person reads what is installed and agrees", async () => {
  answers["sshComputers/hosts"] = () => [];
  await open();
  await send("sshComputers/watch", NO_SSH);
  await press("Add by SSH");
  assert.match(text(), /list no computers/);
  assert.match(text(), /downloads it from GitHub/);
  assert.equal((button("Agree and connect") as HTMLButtonElement).disabled, true);
  assert.deepEqual(called("sshComputers/add"), []);
  await type("Address or SSH name", " studio ");
  await type("Port (optional)", "2222");
  await press("Agree and connect");
  assert.deepEqual(called("sshComputers/add"), [[{ host: "studio", port: 2222, agreed: true }]]);

  await send("sshComputers/watch", { ...NO_SSH, adding: { host: "studio", wsl: false, problem: null } });
  assert.match(text(), /Connecting to studio/);
  const before = called("computerLinks/list").length;
  await send("sshComputers/watch", { ...NO_SSH, computers: [OVER_SSH] });
  assert.doesNotMatch(text(), /What happens on the other computer/);
  assert.match(text(), /me@studio:2222/);
  assert.ok(called("computerLinks/list").length > before);
});

void test("Stop ends an SSH connection that is under way", async () => {
  await open();
  await send("sshComputers/watch", { ...NO_SSH, adding: { host: "studio", wsl: false, problem: null } });
  await press("Stop");
  assert.equal(called("sshComputers/cancelAdd").length, 1);
});

void test("an unknown host key shows the command to run, and nobody answers for the person", async () => {
  await open();
  await send("sshComputers/watch", {
    ...NO_SSH,
    adding: { host: "studio", wsl: false, problem: { reason: "host_key", detail: null, command: "ssh studio" } },
  });
  assert.match(text(), /does not know studio yet/);
  assert.match(text(), /ssh studio/);
  assert.ok(button("Copy the command"));
});

void test("SSH asks for a password, sends it once and keeps nothing on the page", async () => {
  await open();
  const prompt = { id: "p1", destination: "studio", username: "me", attempt: 1 };
  await send("sshComputers/watch", { ...NO_SSH, adding: { host: "studio", wsl: false, problem: null }, prompt });
  assert.match(text(), /sign in to me@studio/);
  assert.equal(field("Password or passphrase")?.type, "password");
  await type("Password or passphrase", "made-up");
  await press("Sign in");
  assert.deepEqual(called("sshComputers/answer"), [["p1", "made-up"]]);
  assert.equal(field("Password or passphrase")?.value, "");
  await send("sshComputers/watch", { ...NO_SSH, prompt: { ...prompt, id: "p2", attempt: 2 } });
  assert.match(text(), /That did not work/);
  await press("Cancel");
  assert.deepEqual(called("sshComputers/dismissPrompt"), [["p2"]]);
});

void test("an SSH computer is in one list, connects again and is removed through SSH", async () => {
  answers["sshComputers/remove"] = () => ({ stoppedThere: false });
  await open(access, [LAPTOP]);
  await send("sshComputers/watch", {
    ...NO_SSH,
    computers: [{ ...OVER_SSH, status: "offline", problem: { reason: "unreachable", detail: null, command: null } }],
  });
  assert.doesNotMatch(text(), /192\.0\.2\.9/);
  assert.match(text(), /studio did not answer/);
  await press("Reconnect Studio");
  assert.deepEqual(called("sshComputers/reconnect"), [["env-a"]]);
  await press("Remove Studio");
  assert.match(text(), /stops the engine that it started there/);
  await press("Remove");
  assert.deepEqual(called("sshComputers/remove"), [["env-a"]]);
  assert.deepEqual(called("computerLinks/disconnect"), []);
  assert.match(toasts.join(), /can still run/);
});

void test("a Linux system in WSL is added after a yes, and a computer without WSL shows nothing of it", async () => {
  answers["sshComputers/distros"] = () => null;
  await open();
  await send("sshComputers/watch", NO_SSH);
  assert.equal(button("Add Linux"), undefined);

  await act(async () => view.unmount());
  view = createRoot(host);
  answers["sshComputers/distros"] = () => [
    { name: "Debian", isDefault: false },
    { name: "Ubuntu", isDefault: true },
  ];
  await open();
  await send("sshComputers/watch", NO_SSH);
  await press("Add Linux");
  assert.match(text(), /Linux downloads it from GitHub/);
  assert.deepEqual(called("sshComputers/addWsl"), []);
  await press("Agree and connect");
  assert.deepEqual(called("sshComputers/addWsl"), [[{ distro: "Ubuntu", agreed: true }]]);
  await send("sshComputers/watch", { ...NO_SSH, adding: { host: "Ubuntu", wsl: true, problem: null } });
  assert.match(text(), /Starting the engine in Ubuntu/);
  assert.doesNotMatch(text(), /Choose a computer from your SSH settings/);
  await send("sshComputers/watch", {
    ...NO_SSH,
    computers: [{ ...OVER_SSH, name: "Linux", wsl: true, host: "Ubuntu", username: null, port: null }],
  });
  assert.doesNotMatch(text(), /What happens in that Linux system/);
  assert.match(text(), /Connected now · Ubuntu/);
});

/** The app's own switch for the engine in WSL. */
const wslApp = (state: Record<string, unknown> | null) => {
  const sent: unknown[] = [];
  let now = state;
  Object.assign(dom.window, {
    skynetDesktop: {
      wslEngine: {
        state: async () => now,
        set: async (change: Record<string, unknown>) => {
          sent.push(change);
          return (now = { ...now, ...change });
        },
      },
    },
  });
  return sent;
};
const WSL = {
  wslOnly: false,
  distro: null,
  available: true,
  distros: [
    { name: "Debian", isDefault: false },
    { name: "Ubuntu", isDefault: true },
  ],
};
const ONLY = "Run chats only in Linux (WSL)";

void test("the engine moves to Linux and back only after a yes", async () => {
  const sent = wslApp(WSL);
  await open();
  await press(ONLY);
  assert.match(text(), /Chats that work now stop.*Ubuntu.*It downloads nothing/);
  await press("Cancel");
  assert.deepEqual(sent, []);
  await press(ONLY);
  await press("Restart");
  assert.deepEqual(sent, [{ wslOnly: true, distro: "Ubuntu" }]);
  assert.equal(button(ONLY)?.getAttribute("aria-checked"), "true");
  await press(ONLY);
  assert.match(text(), /Run chats in Windows again/);
  await press("Restart");
  assert.deepEqual(sent.at(-1), { wslOnly: false });
});

void test("the WSL-only row shows only where it can work, and a lost WSL can be cleared", async () => {
  for (const state of [null, { ...WSL, available: false }, { ...WSL, distros: [] }]) {
    wslApp(state);
    await open();
    assert.doesNotMatch(text(), /only in Linux/);
    await act(async () => view.unmount());
    view = createRoot(host);
  }
  wslApp({ ...WSL, wslOnly: true, available: false, managed: true });
  await open();
  assert.match(text(), /An organization manages this computer/);
  assert.equal(button(ONLY), undefined);
  await act(async () => view.unmount());
  view = createRoot(host);
  const sent = wslApp({ ...WSL, wslOnly: true, available: false, distros: [] });
  await open();
  assert.match(text(), /WSL is not available, so the engine runs in Windows now/);
  await press("Switch to Windows");
  await press("Restart");
  assert.deepEqual(sent, [{ wslOnly: false }]);
  assert.doesNotMatch(text(), /only in Linux/);
});

const ACCOUNT = {
  configured: true,
  service: "relay.example.test",
  signInHost: "login.example.test",
  connectConfig: null,
  signIn: { status: "signed_in", account: "person@example.invalid" },
  link: null,
  approveDevices: false,
  waiting: [],
  trusted: [],
  computers: null,
  joining: [],
  emailSignIn: { status: "off" },
} satisfies ConnectState;
const OWN_LINK = {
  revoked: false,
  tunnel: true,
  publish: false,
  holdWebhooks: false,
  liveActivities: false,
  address: "https://this.example.test",
  toolsUrl: null,
  reach: null,
} satisfies ConnectLink;

void test("the account's computers show without this one and the linked ones", async () => {
  await open(access, [LAPTOP]);
  const linkedAt = "2026-12-30T08:00:00.000Z";
  await send("connect/watch", {
    ...ACCOUNT,
    computers: [
      { id: "env-here", name: "My Mac", address: "https://this.example.test", linkedAt, here: true },
      { id: "env-a", name: "Laptop again", address: null, linkedAt, here: false },
      { id: "env-b", name: "Studio", address: "https://studio.example.test", linkedAt, here: false },
      { id: "env-c", name: "Attic", address: null, linkedAt, here: false },
    ],
  });
  assert.ok(text().includes("Computers in your T3 Connect account"));
  assert.ok(text().includes("studio.example.test"));
  assert.ok(text().includes("No public address."));
  assert.ok(!text().includes("Laptop again") && !text().includes("My Mac"));
});

void test("a code can use the public address of T3 Connect, and not after the account ended it", async () => {
  await open({ ...access, network: false, addresses: [] });
  assert.equal(button("Create a code"), undefined);
  await send("connect/watch", { ...ACCOUNT, link: OWN_LINK });
  answers["computerLinks/invite"] = () => ({ id: "link-1", code: "skynet-link:abc", expiresAt: new Date(Date.now() + 60_000).toISOString(), name: "My Mac" });
  await press("Create a code");
  await press("Create the code");
  assert.deepEqual(called("computerLinks/invite"), [[{ address: "https://this.example.test", access: "approval-required" }]]);
  await send("connect/watch", { ...ACCOUNT, link: { ...OWN_LINK, revoked: true } });
  assert.equal(button("Create a code"), undefined);
});

const IN_ACCOUNT = { id: "env-b", name: "Studio", address: "https://studio.example.test", linkedAt: "2026-12-30T08:00:00.000Z", here: false };
const fill = async (name: string, value: string) => {
  const input = field(name);
  assert.ok(input, `no field "${name}"`);
  await act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  });
};
const refusedFor = (reason: string) => () => json({ code: "refused", message: "raw engine text", reason }, 409);

void test("a computer of the account connects by a sign-in by email, without a code from there", async () => {
  const mine = { ...ACCOUNT, computers: [IN_ACCOUNT] };
  await open();
  await send("connect/watch", mine);
  await press("Connect to Studio");
  await fill("Email address", " me@example.invalid ");
  await press("Send a code");
  assert.deepEqual(called("connect/sendEmailCode"), [["me@example.invalid"]]);
  await send("connect/watch", { ...mine, emailSignIn: { status: "code_sent", email: "me@example.invalid" } });
  assert.ok(text().includes("Type the code that came to me@example.invalid."));

  answers["connect/confirmEmailCode"] = refusedFor("wrong_code");
  await fill("Code from the email", "000000");
  await press("Sign in");
  assert.ok(text().includes("The code is not right.") && !text().includes("raw engine text"));
  assert.equal(field("Code from the email")?.value, "");
  answers["connect/confirmEmailCode"] = () => null;
  await fill("Code from the email", "424242");
  await press("Sign in");
  assert.deepEqual(called("connect/confirmEmailCode"), [["000000"], ["424242"]]);
  await send("connect/watch", { ...mine, emailSignIn: { status: "signed_in", email: "me@example.invalid" } });

  answers["connect/connectComputer"] = () => ({ status: "waiting", code: "42-17" });
  await press("Connect");
  assert.ok(text().includes("approve the request that shows 42-17"));
  assert.deepEqual(toasts, []);
  answers["connect/connectComputer"] = () => ({ status: "connected", name: "Studio" });
  await press("Connect");
  assert.deepEqual(called("connect/connectComputer"), [["env-b", "approval-required"], ["env-b", "approval-required"]]);
  assert.deepEqual(toasts, ["Studio is linked."]);
  assert.equal(field("Code from the email"), null);
});

void test("a connection that fails says why, and another email is possible", async () => {
  await open();
  await send("connect/watch", { ...ACCOUNT, computers: [IN_ACCOUNT], emailSignIn: { status: "signed_in", email: "me@example.invalid" } });
  await press("Connect to Studio");
  answers["connect/connectComputer"] = refusedFor("other_account");
  await press("Connect");
  assert.ok(text().includes("That computer is not in the account of this email address."));
  await press("Another email or a new code");
  assert.ok(field("Email address"));
  assert.ok(!text().includes("That computer is not in the account"));
});

void test("a link that stays after the sign-in ended says so, and shows in the list", async () => {
  await open();
  await send("connect/watch", { ...ACCOUNT, computers: [IN_ACCOUNT], emailSignIn: { status: "signed_in", email: "me@example.invalid" } });
  await press("Connect to Studio");
  answers["connect/connectComputer"] = refusedFor("link_stays");
  answers["computerLinks/list"] = () => [STUDIO];
  await press("Connect");
  assert.deepEqual(toasts, ["Studio can still be linked. Check under “Computer links” and remove it there if you do not want it."]);
  assert.ok(button("Remove Studio"));
});

void test("an undone link that the other computer did not hear of says so", async () => {
  await open();
  await send("connect/watch", { ...ACCOUNT, computers: [IN_ACCOUNT], emailSignIn: { status: "signed_in", email: "me@example.invalid" } });
  await press("Connect to Studio");
  answers["connect/connectComputer"] = refusedFor("not_ended_there");
  await press("Connect");
  assert.deepEqual(toasts, ["The link is removed here, but the other computer did not answer. Remove this computer there too."]);
  assert.ok(text().includes("The sign-in by email ended."));
});

void test("a computer that is linked already says so, and each failure reads the list again", async () => {
  for (const [reason, said] of [["already_linked", ["Studio is linked."]], ["unknown", []]] as const) {
    toasts.length = 0;
    answers["computerLinks/list"] = () => [];
    await open();
    await send("connect/watch", { ...ACCOUNT, computers: [IN_ACCOUNT], emailSignIn: { status: "signed_in", email: "me@example.invalid" } });
    await press("Connect to Studio");
    answers["connect/connectComputer"] = refusedFor(reason);
    answers["computerLinks/list"] = () => [STUDIO];
    await press("Connect");
    assert.deepEqual(toasts, said);
    assert.ok(button("Remove Studio"));
    assert.ok(!text().includes("The connection did not work."));
    await act(async () => view.render(null));
  }
});

void test("a computer without a public address offers no connection", async () => {
  await open();
  await send("connect/watch", { ...ACCOUNT, computers: [{ ...IN_ACCOUNT, address: null }] });
  assert.ok(text().includes("No public address."));
  assert.equal(button("Connect to Studio"), undefined);
});
