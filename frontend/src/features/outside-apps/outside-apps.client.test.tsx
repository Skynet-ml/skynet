/*
 * Mounts the outside agent apps in jsdom, with a fake backend.
 * outside-apps.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { Module } from "node:module";
import { after, afterEach, beforeEach, test } from "node:test";
import { fileURLToPath } from "node:url";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";
import type { OutsideAppsState, PhoneAccessState } from "@/features/local-engine/types";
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
/** New texts wait for the shared catalog until the orchestrator merges them. */
const waiting = `${process.cwd()}/../.engine-i18n/wave4-W10.json`;
const newTexts: Record<string, { en: string }> = existsSync(waiting) ? JSON.parse(readFileSync(waiting, "utf8")) : {};
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ = {
  ...buildActiveCatalog("en"),
  ...Object.fromEntries(Object.entries(newTexts).map(([key, text]) => [key, text.en])),
};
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
    cssTransition: () => null,
    toast: Object.fromEntries(
      ["error", "info", "success"].map((kind) => [kind, (message: string) => toasts.push(message)]),
    ),
  },
  fileURLToPath(import.meta.resolve("react-toastify")),
);
stub("@/features/settings", { useSettingsActions: () => ({ openTo: (tab: string) => opened.push(tab) }) });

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


const { setDevicePrefs } = await jiti.import<typeof Broadcast>("@/shared/lib/device-prefs");
const { OutsideAppsSection } = await jiti.import<typeof Feature>("./index.ts");

const access: PhoneAccessState = {
  network: true,
  tailscale: false,
  tailscalePort: 443,
  canChange: true,
  blocked: false,
  addresses: [{ kind: "network", url: "http://192.0.2.7:48140" }],
  links: [],
  devices: [],
  computers: [],
  apps: [],
};

beforeEach(() => {
  calls.length = 0;
  toasts.length = 0;
  answers = {};
  engineState = "ready";
  lines.clear();
  localStorage.clear();
  view = createRoot(host);
});
afterEach(async () => {
  await act(async () => setDevicePrefs({ coverPrivate: false }));
  await act(async () => view.unmount());
});
after(() => dom.window.close());

const show = async () => {
  await act(async () => view.render(<OutsideAppsSection />));
  await settle();
};

const msgText = (key: string) => (buildActiveCatalog("en") as unknown as Record<string, string>)[key]!;
const URL_ = "http://127.0.0.1:48200/mcp";
const off: OutsideAppsState = { enabled: false, url: null, portTaken: false, requests: [] };
const on: OutsideAppsState = { ...off, enabled: true, url: URL_ };
const APP: PhoneAccessState["apps"][number] = {
  id: "app-1",
  label: "OpenClaw",
  kind: "other",
  connected: false,
  pairedAt: "2026-12-30T08:00:00.000Z",
  lastSeenAt: null,
};
const toggle = () => document.querySelector<HTMLButtonElement>('[role="switch"]')!;
const open = async (state: OutsideAppsState, apps: PhoneAccessState["apps"] = []) => {
  await show();
  await send("outsideApps/watch", state);
  await send("phoneAccess/watch", { ...access, apps });
};

void test("nothing shows while the engine is off", async () => {
  engineState = "off";
  await show();
  assert.equal(text(), "");
});

void test("it is off until the user turns it on, and then shows the address and the commands", async () => {
  await open(off);
  assert.equal(toggle().getAttribute("aria-checked"), "false");
  assert.ok(!text().includes("127.0.0.1"));
  await act(async () => toggle().click());
  await settle();
  assert.deepEqual(called("outsideApps/setEnabled"), [[true]]);
  await send("outsideApps/watch", on);
  assert.ok(text().includes(`openclaw mcp add skynet --url ${URL_} --transport streamable-http --auth oauth`));
  assert.ok(text().includes(`hermes mcp add skynet --url ${URL_} --auth oauth`));
  assert.ok(text().includes("No connected apps."));
});

void test("apps in the cloud need the public address of T3 Connect", async () => {
  await open(on);
  await send("connect/watch", { configured: false, link: null });
  assert.ok(text().includes(msgText("t3_connect.not_set_up")));
  await send("connect/watch", { configured: true, link: null });
  assert.ok(text().includes(msgText("t3_connect.outside_apps.off")));
  await send("connect/watch", { configured: true, link: { toolsUrl: "https://computer.example.test/mcp" } });
  assert.ok(text().includes("https://computer.example.test/mcp"));
  assert.ok(text().includes(msgText("t3_connect.outside_apps.on")));
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  assert.ok(!document.body.innerHTML.includes("computer.example.test"));
});

void test("a port that another program has gives its own message", async () => {
  await open(off);
  answers["outsideApps/setEnabled"] = () => json({ code: "refused", message: "raw engine text", reason: "port_taken" }, 409);
  await act(async () => toggle().click());
  await settle();
  assert.equal(toasts.length, 1);
  assert.ok(toasts[0]!.includes("Another program uses the address."));
  await send("outsideApps/watch", { ...off, enabled: true, portTaken: true });
  assert.ok(text().includes("Another program uses the address."));
});

void test("an app waits for the user: allow sends the access, deny sends nothing else", async () => {
  const requests = [
    { id: "r-1", name: "OpenClaw", returnsTo: "http://127.0.0.1:9999/back?code=1" },
    { id: "r-2", name: "Other", returnsTo: "other-app://done" },
  ];
  await open({ ...on, requests });
  assert.ok(text().includes("OpenClaw asks to connect"));
  assert.ok(text().includes("goes back to 127.0.0.1:9999."));
  assert.ok(!text().includes("code=1"));
  await press("Allow");
  assert.deepEqual(called("outsideApps/allow"), [["r-1", "approval-required"]]);
  await send("outsideApps/watch", { ...on, requests: requests.slice(1) });
  answers["outsideApps/deny"] = () => json({ code: "not_found", message: "raw engine text" }, 404);
  await press("Do not allow");
  assert.deepEqual(called("outsideApps/deny"), [["r-2"]]);
  assert.deepEqual(toasts, ["The answer was not sent. Start the connection from the app again."]);
});

void test("a connected app loses its access after a question", async () => {
  await open(on, [APP]);
  await press("Revoke access for OpenClaw");
  assert.deepEqual(called("phoneAccess/revokeDevice"), []);
  await press("Revoke access");
  assert.deepEqual(called("phoneAccess/revokeDevice"), [["app-1"]]);
});

void test("a shared screen shows no app, no request and no address", async () => {
  await open({ ...on, requests: [{ id: "r-1", name: "Other", returnsTo: "other-app://done" }] }, [APP]);
  await act(async () => setDevicePrefs({ coverPrivate: true }));
  assert.ok(text().includes("Hidden while private details are hidden on screen."));
  assert.ok(!text().includes("OpenClaw") && !text().includes("127.0.0.1"));
  assert.equal(button("Allow"), undefined);
});
