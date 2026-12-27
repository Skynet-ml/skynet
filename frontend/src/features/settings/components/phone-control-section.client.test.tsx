/* Settings > Security > Phone control on a mounted page, with a fake backend and a fake desktop app. phone-control-section.render.test.ts runs it. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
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
  if (call === "GET ") return limits ? json(limits) : json({ detail: "Not Found" }, 404);
  calls.push(init?.body ? `${call} ${String(init.body)}` : call);
  if (routes[call]) return json(await routes[call]());
  return json({ change: null });
}) as typeof fetch;

type Power = {
  keepAwake: boolean;
  login: { supported: boolean; on: boolean; blocked: boolean };
};
let power: Power;
let powerAnswers: Array<(value: Power) => void> | null = null;
let keepAwakeFails = false;
let approvals = 0;
let approve = async () => true;
const bridge = {
  approve: async () => {
    approvals += 1;
    return approve();
  },
  confirm: async (id: string) => {
    confirmed.push(id);
    return dialogResult;
  },
  power: () =>
    powerAnswers
      ? new Promise<Power>((resolve) => powerAnswers!.push(resolve))
      : Promise.resolve(power),
  setKeepAwake: async (on: boolean) => {
    power = { ...power, keepAwake: on };
    if (keepAwakeFails) throw new Error("The disk is full.");
    return power;
  },
  // The system can refuse: the switch must show what the system says.
  setStartAtLogin: async () =>
    (power = { ...power, login: { supported: true, on: false, blocked: true } }),
};

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { forgetResource } = await import("@/shared/hooks/use-cached-resource");
const { msg } = await import("@/shared/lib/messages");
const { PhoneControlSection } = await import("./PhoneControlSection");
const { SecurityTab } = await import("./SecurityTab");

const settle = (ms = 0) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));
const click = async (element: Element | null | undefined) => {
  assert.ok(element, document.body.innerHTML);
  await React.act(async () => (element as HTMLElement).click());
  await settle();
};

const reset = () => {
  limits = LIMITS;
  calls = [];
  confirmed = [];
  dialogResult = "confirmed";
  routes = {};
  powerAnswers = null;
  keepAwakeFails = false;
  power = { keepAwake: false, login: { supported: true, on: false, blocked: false } };
  page.skynetDesktop = { phoneControl: bridge, pickPath: async () => "/work/app" };
};
reset();

const roots: Array<() => Promise<void>> = [];
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  forgetResource("local:remote-control");
  reset();
});
after(() => dom.window.close());

async function mount(state: Partial<RemoteControlState> | null = {}, node?: React.ReactElement) {
  limits = state && { ...LIMITS, ...state };
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        {node ?? <PhoneControlSection formatDate={(iso) => iso.slice(0, 10)} />}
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

type Key = Parameters<typeof msg>[0];
const rowSwitch = (key: Key) =>
  [...document.querySelectorAll<HTMLButtonElement>('button[role="switch"]')].find(
    (el) => document.getElementById(el.getAttribute("aria-labelledby")!)?.textContent === msg(key),
  );
const button = (text: string) =>
  [...document.querySelectorAll("button")].find((el) => el.textContent === text);
const waiting = (id: string) => () => ({ change: { id } });

void test("a page with no desktop app and a backend with no phone control show nothing", async () => {
  delete page.skynetDesktop;
  assert.equal((await mount()).innerHTML, "");
  page.skynetDesktop = { phoneControl: bridge };
  forgetResource("local:remote-control");
  assert.equal((await mount(null)).innerHTML, "");
});

void test("the Security tab of the desktop app shows phone control, and asks for no account data", async () => {
  await mount({}, <SecurityTab />);
  assert.ok(rowSwitch("settings.phone.label"));
  assert.ok(!document.body.textContent!.includes(msg("settings.security.totp.label")));
  assert.deepEqual(calls, []);
});

void test("while it is off, the section shows no limit and no pairing", async () => {
  const section = await mount({ enabled: false, connection: "off", supported_groups: ["git"] });
  assert.equal(rowSwitch("settings.phone.label")?.getAttribute("aria-checked"), "false");
  for (const key of ["settings.phone.all_chats.label", "settings.phone.git.label"] as const)
    assert.equal(rowSwitch(key), undefined);
  assert.equal(button(msg("settings.phone.pair.button")), undefined);
  assert.ok(rowSwitch("settings.phone.awake.label"), section.innerHTML);
});

void test("a switch that goes on asks in the native dialog, and stays off after Cancel", async () => {
  await mount({ enabled: false });
  routes["PUT /switches/enabled"] = waiting("change-1");
  dialogResult = "refused";
  await click(rowSwitch("settings.phone.label"));
  assert.deepEqual(calls, ['PUT /switches/enabled {"on":true}']);
  assert.deepEqual(confirmed, ["change-1"]);
  assert.equal(rowSwitch("settings.phone.label")?.getAttribute("aria-checked"), "false");

  dialogResult = "confirmed";
  limits = LIMITS;
  await click(rowSwitch("settings.phone.label"));
  assert.equal(rowSwitch("settings.phone.label")?.getAttribute("aria-checked"), "true");
});

void test("a switch that goes off needs no dialog, also while another dialog is open", async () => {
  await mount();
  let answer: (result: string) => void = () => {};
  const confirm = bridge.confirm;
  bridge.confirm = () => new Promise((resolve) => (answer = resolve));
  try {
    routes["PUT /switches/full_access"] = waiting("change-1");
    await click(rowSwitch("settings.phone.full_access.label"));
    // A second click asks nothing new.
    await click(rowSwitch("settings.phone.full_access.label"));
    assert.equal(calls.length, 1);
    limits = { ...LIMITS, enabled: false };
    await click(rowSwitch("settings.phone.label"));
    assert.deepEqual(calls.slice(1), ['PUT /switches/enabled {"on":false}']);
    assert.equal(rowSwitch("settings.phone.label")?.getAttribute("aria-checked"), "false");
    await React.act(async () => answer("change_ended"));
    await settle();
    assert.equal(rowSwitch("settings.phone.label")?.getAttribute("aria-checked"), "false");
  } finally {
    bridge.confirm = confirm;
  }
});

void test("only a supported group has a switch", async () => {
  await mount({ supported_groups: ["git", "someday"], git: true });
  assert.equal(rowSwitch("settings.phone.git.label")?.getAttribute("aria-checked"), "true");
  assert.ok(rowSwitch("settings.phone.session_approval.label"));
  assert.ok(document.body.textContent!.includes(msg("settings.phone.offline_note")));
  for (const group of ["terminal", "files", "route"] as const)
    assert.equal(rowSwitch(`settings.phone.${group}.label`), undefined);
});

void test("a computer without the approval of the server says so", async () => {
  await mount({ connection: "unapproved" });
  assert.ok(document.body.textContent!.includes(msg("settings.phone.state.unapproved")));
  assert.equal(button(msg("settings.phone.pair.button")), undefined);
  // One press opens one page, and a page that does not open says so.
  await click(button(msg("settings.phone.approve")));
  assert.equal(approvals, 1);
  const errors: unknown[] = [];
  const { error } = toast;
  toast.error = ((text: unknown) => errors.push(text)) as unknown as typeof toast.error;
  try {
    for (const answer of [async () => false, () => Promise.reject(new Error("gone"))]) {
      approve = answer;
      await click(button(msg("settings.phone.approve")));
    }
  } finally {
    toast.error = error;
    approve = async () => true;
  }
  assert.deepEqual(errors, [msg("settings.phone.approve_failed"), msg("settings.phone.approve_failed")]);
  await mount({ connection: "unapproved", other_account: true });
  assert.ok(document.body.textContent!.includes(msg("settings.phone.state.other_account")));
  assert.ok(button(msg("settings.phone.approve")));
  await mount({ connection: "online" });
  assert.equal(button(msg("settings.phone.approve")), undefined);
});

void test("an old backend that names no groups gets no group switch and no pairing", async () => {
  await mount({ supported_groups: undefined, connection: undefined, connected: undefined });
  assert.ok(rowSwitch("settings.phone.all_chats.label"));
  for (const group of ["terminal", "files", "git", "route", "session_approval"] as const)
    assert.equal(rowSwitch(`settings.phone.${group}.label`), undefined);
  assert.equal(button(msg("settings.phone.pair.button")), undefined);
});

void test("folders are asked with their path, and a path reads from left to right", async () => {
  await mount({ folders: [{ id: "f1", path: "/work/site", kind: "folder" }] });
  const path = document.querySelector('[title="/work/site"]');
  assert.equal(path?.getAttribute("dir"), "ltr");
  routes["POST /folders"] = waiting("change-2");
  await click(button(msg("settings.phone.folders.add")));
  await click(button(msg("settings.phone.folders.add_clones")));
  await click(path?.closest("div.flex-col")?.parentElement?.querySelector("button"));
  assert.deepEqual(calls, [
    'POST /folders {"path":"/work/app"}',
    'POST /folders {"path":null}',
    "DELETE /folders/f1",
  ]);
  assert.deepEqual(confirmed, ["change-2", "change-2"]);
});

void test("a connected phone shows its name one time, and disconnects", async () => {
  const phone = { phone_id: "p1", name: "My iPhone" };
  const section = await mount({
    phones: [{ ...phone, paired_at: "2026-12-01T00:00:00+00:00" }],
    connected: [
      { ...phone, conversation_id: "c1" },
      { ...phone, conversation_id: "c2" },
    ],
  });
  assert.equal(section.textContent!.split("Connected: \u2068My iPhone\u2069").length, 2);
  await click(button(msg("settings.phone.disconnect")));
  await click(
    document.querySelector(
      `[aria-label="${msg("settings.security.macs.remove_aria", { name: "\u2068My iPhone\u2069" })}"]`,
    ),
  );
  assert.deepEqual(calls, ["POST /phones/p1/disconnect", "DELETE /phones/p1"]);
  assert.deepEqual(confirmed, []);
});

void test("a pairing shows both codes, opens one dialog when the phone asks, and closes when it is paired", async () => {
  await mount();
  let state: unknown = { state: "waiting", change_id: null };
  routes["POST /pairing"] = () => ({ id: "x1", qr_text: "test-qr", typing_code: "TEST-CODE" });
  routes["GET /pairing/x1"] = () => state;
  await click(button(msg("settings.phone.pair.button")));
  const code = [...document.querySelectorAll("code")].find((el) => el.textContent === "TEST-CODE");
  assert.equal(code?.getAttribute("dir"), "ltr");
  assert.ok(document.querySelector(`[aria-label="${msg("settings.phone.pair.qr_aria")}"]`));

  state = { state: "asking", change_id: "change-3" };
  await settle(2_200);
  assert.deepEqual(confirmed, ["change-3"]);
  state = { state: "paired", change_id: null };
  await settle(1_100);
  assert.equal(document.querySelector('[role="dialog"]'), null);
  // A pairing that is over needs no end.
  assert.ok(!calls.includes("DELETE /pairing/x1"), calls.join());
});

void test("a closed pairing ends at the backend, also when its code comes late", async () => {
  await mount();
  let answer: (value: unknown) => void = () => {};
  routes["POST /pairing"] = () => new Promise((resolve) => (answer = resolve));
  await click(button(msg("settings.phone.pair.button")));
  await React.act(async () => {
    document.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
    );
  });
  await settle();
  assert.equal(document.querySelector('[role="dialog"]'), null);
  await React.act(async () => answer({ id: "x2", qr_text: "q", typing_code: "t" }));
  await settle();
  assert.deepEqual(calls, ["POST /pairing", "DELETE /pairing/x2"]);
});

void test("a code that is too old offers a new one", async () => {
  await mount();
  let count = 0;
  routes["POST /pairing"] = () => ({
    id: `x${++count}`,
    qr_text: "q",
    typing_code: `CODE-${count}`,
  });
  routes["GET /pairing/x1"] = () => ({ state: "expired", change_id: null });
  routes["GET /pairing/x2"] = () => ({ state: "waiting", change_id: null });
  await click(button(msg("settings.phone.pair.button")));
  assert.ok(document.body.textContent!.includes(msg("settings.phone.pair.expired")));
  await click(button(msg("settings.phone.pair.new_code")));
  assert.ok(document.body.textContent!.includes("CODE-2"));
});

void test("start at login shows what the system says, not the wish", async () => {
  const section = await mount();
  await click(rowSwitch("settings.phone.login.label"));
  assert.equal(rowSwitch("settings.phone.login.label")?.getAttribute("aria-checked"), "false");
  assert.ok(section.textContent!.includes(msg("settings.phone.login.blocked")));
  // The person allows it in the system settings and comes back.
  power = { ...power, login: { supported: true, on: true, blocked: false } };
  await React.act(async () => void dom.window.dispatchEvent(new dom.window.Event("focus")));
  await settle();
  assert.equal(rowSwitch("settings.phone.login.label")?.getAttribute("aria-checked"), "true");
});

void test("a switch shows what holds also when the change fails", async () => {
  await mount();
  await click(rowSwitch("settings.phone.awake.label"));
  keepAwakeFails = true;
  await click(rowSwitch("settings.phone.awake.label"));
  // The computer already lets go, although the desktop app could not store the choice.
  assert.equal(rowSwitch("settings.phone.awake.label")?.getAttribute("aria-checked"), "false");
});

void test("a late answer about the system does not replace a newer one", async () => {
  await mount();
  const answers: Array<(value: Power) => void> = (powerAnswers = []);
  await React.act(async () => void dom.window.dispatchEvent(new dom.window.Event("focus")));
  await React.act(async () => void dom.window.dispatchEvent(new dom.window.Event("focus")));
  assert.equal(answers.length, 2);
  await React.act(async () => answers[1]!({ ...power, keepAwake: true }));
  await React.act(async () => answers[0]!({ ...power, keepAwake: false }));
  assert.equal(rowSwitch("settings.phone.awake.label")?.getAttribute("aria-checked"), "true");
});

void test("the log lists the commands with the phone and the result", async () => {
  await mount();
  const entry = { command_id: "1", command: "chats.send", phone_name: "My iPhone" };
  routes["GET /log"] = () => ({
    commands: [{ ...entry, received_at: "2026-12-01T10:00:00+00:00", state: "done", result: "ok" }],
  });
  await click(button(msg("settings.phone.log.show")));
  const row = document.querySelector("li code")!.closest("li")!;
  assert.ok(row.textContent!.includes("My iPhonechats.sendok"), row.textContent!);
});

void test("each text of the section exists in Hebrew", () => {
  const he = buildActiveCatalog("he");
  const en = buildActiveCatalog("en");
  const keys = Object.keys(en).filter((key) => /^(settings|agent)\.phone\./.test(key));
  assert.ok(keys.length > 50);
  for (const key of keys) assert.match(he[key as Key]!, /[\u05d0-\u05ea]/, key);
});
