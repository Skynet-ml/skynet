import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { ConnectState, PhoneAccessState } from "@/features/local-engine/types";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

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
  HTMLInputElement: dom.window.HTMLInputElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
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
dom.window.matchMedia = (query: string) => ({
  matches: false,
  media: query,
  onchange: null,
  addListener() {},
  removeListener() {},
  addEventListener() {},
  removeEventListener() {},
  dispatchEvent: () => true,
});
// The provider-logo styles read matchMedia from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
  HTMLStyleElement: dom.window.HTMLStyleElement,
  DocumentFragment: dom.window.DocumentFragment,
  ShadowRoot: dom.window.ShadowRoot,
});
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = {
  apiUrl: "https://api.example.test",
  localMode: true,
};

type Call = { path: string; args: unknown[] };
const calls: Call[] = [];
const encoder = new TextEncoder();
const closed: PhoneAccessState = {
  network: false,
  tailscale: false,
  tailscalePort: 443,
  canChange: true,
  blocked: false,
  addresses: [],
  browser: "open",
  links: [],
  devices: [],
  computers: [],
  apps: [],
};
const LAN = { kind: "network", url: "http://192.0.2.7:48140" } as const;
const TAIL = { kind: "tailscale", url: "https://mac.example.ts.net" } as const;
/** What T3 gives a link without another choice. */
const STANDARD = [
  "orchestration:read",
  "orchestration:operate",
  "settings:write",
  "providers:manage",
  "environment:maintain",
  "preview:operate",
  "diagnostics:read",
  "terminal:read",
  "terminal:operate",
  "source-control:write",
  "filesystem:read",
  "filesystem:write",
  "access:read",
  "access:write",
  "relay:read",
  "relay:write",
];
const SECRET = "one-time-code";
const PHONE = {
  id: "d1",
  label: "My phone",
  kind: "mobile",
  connected: true,
  pairedAt: "2026-12-30T08:00:00.000Z",
  lastSeenAt: "2026-12-30T08:00:00.000Z",
} as const;

let state = closed;
/** T3 Connect on this computer. Without a value its watch stays silent. */
let account: Partial<ConnectState> | null = null;
let stream: ReadableStreamDefaultController<Uint8Array> | null = null;
/** The answer to a call that the engine refuses. */
let refusal: { code: string; message: string; reason?: string } | null = null;
let linkLife = 300_000;
const send = (line: unknown) => stream!.enqueue(encoder.encode(`${JSON.stringify(line)}\n`));

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  if (path === "/local/engine/status") return json({ state: "on" });
  if (path.endsWith("/connect/watch"))
    return new Response(
      new ReadableStream<Uint8Array>({
        start: (controller) => void (account && controller.enqueue(encoder.encode(`${JSON.stringify({ type: "value", value: account })}\n`))),
      }),
    );
  if (path.endsWith("/phoneAccess/watch")) {
    return new Response(
      new ReadableStream<Uint8Array>({
        start(controller) {
          stream = controller;
          send({ type: "value", value: state });
        },
      }),
    );
  }
  calls.push({
    path: path.replace("/local/engine/v1/phoneAccess/", ""),
    args: (JSON.parse(String(init!.body)) as { args: unknown[] }).args,
  });
  if (refusal) return json(refusal, 409);
  if (path.endsWith("/createLink"))
    return json({
      result: {
        id: "l1",
        url: `${LAN.url}/pair#token=${SECRET}`,
        appUrl: "t3code://pair",
        expiresAt: new Date(Date.now() + linkLife).toISOString(),
      },
    });
  return json({ result: null });
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { createRoot } = await import("react-dom/client");
const { LocaleProvider } = await import("@/shared/providers");
const { PhoneAccessSection } = await import("./components/PhoneAccessSection");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
after(() => dom.window.close());

const settle = (ms = 0) =>
  React.act(async () => new Promise((done) => setTimeout(done, ms)));
/** The engine tells a new state. */
const tell = async (next: Partial<PhoneAccessState>) => {
  state = { ...state, ...next };
  await React.act(async () => send({ type: "value", value: state }));
  await settle();
};
const button = (label: string) =>
  [...document.querySelectorAll<HTMLButtonElement>("button")].findLast(
    (node) => (node.getAttribute("aria-label") ?? node.textContent) === label,
  );
const click = async (label: string) => {
  const found = button(label);
  assert.ok(found, `a button "${label}"`);
  await React.act(async () => found.click());
  await settle();
};
/** Open the dialog and make a code with the standard permissions. */
const pair = async () => {
  await click("Pair a device");
  await click("Create link");
};
const toggle = (index: number) =>
  document.querySelectorAll<HTMLButtonElement>('[role="switch"]')[index]!;
const flip = async (index: number) => {
  await React.act(async () => toggle(index).click());
  await settle();
};
const text = () => document.body.textContent!;

/** Mount the section on a state, run `body`, and unmount it. */
async function mounted(from: Partial<PhoneAccessState>, body: () => Promise<void>) {
  state = { ...closed, ...from };
  calls.length = 0;
  refusal = null;
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  try {
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <PhoneAccessSection />
        </LocaleProvider>,
      ),
    );
    await settle();
    await settle();
    await body();
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

void test("the network opens only after the confirmation, and a phone can pair only then", () =>
  mounted({}, async () => {
    assert.equal(toggle(0).getAttribute("aria-checked"), "false");
    assert.equal(button("Pair a device"), undefined);
    await flip(0);
    assert.deepEqual(calls, []);
    assert.match(text(), /Turn on network access\?/);
    await click("Restart and turn on");
    assert.deepEqual(calls, [{ path: "setNetworkAccess", args: [true] }]);
    await tell({ network: true, addresses: [LAN] });
    assert.equal(toggle(0).getAttribute("aria-checked"), "true");
    assert.ok(button("Pair a device"));
  }));

void test("a refused change keeps the switch and the dialog", () =>
  mounted({}, async () => {
    refusal = { code: "refused", message: "raw engine text", reason: "port_in_use" };
    await flip(0);
    await click("Restart and turn on");
    assert.equal(toggle(0).getAttribute("aria-checked"), "false");
    assert.ok(button("Restart and turn on"));
    assert.doesNotMatch(text(), /raw engine text/);
  }));

void test("Tailscale sends its port, and a silent Tailscale says what to check", () =>
  mounted({ tailscalePort: 8443 }, async () => {
    await flip(1);
    await click("Restart and turn on");
    assert.deepEqual(calls, [{ path: "setTailscale", args: [{ enabled: true, port: 8443 }] }]);
    await tell({ tailscale: true });
    assert.match(text(), /Tailscale did not answer yet/);
    await tell({ addresses: [TAIL] });
    assert.doesNotMatch(text(), /Tailscale did not answer yet/);
  }));

void test("the pairing code shows as a QR code, is never written out, and the dialog closes when a phone uses it", () =>
  mounted({ network: true, addresses: [LAN, TAIL] }, async () => {
    await pair();
    assert.deepEqual(calls, [{ path: "createLink", args: [{ address: LAN.url, scopes: STANDARD }] }]);
    assert.ok(document.querySelector('[role="dialog"] svg'));
    assert.ok(!document.body.innerHTML.includes(SECRET));
    const link = {
      id: "l1",
      createdAt: new Date().toISOString(),
      expiresAt: new Date(Date.now() + 300_000).toISOString(),
    };
    await tell({ links: [link] });
    assert.ok(document.querySelector('[role="dialog"]'));
    await tell({ links: [], devices: [PHONE] });
    await settle(300);
    assert.equal(document.querySelector('[role="dialog"]'), null);
    assert.match(text(), /My phone/);
    assert.match(text(), /Connected now/);
  }));

void test("an open link says what it gives, and a link from before the permissions still shows", () => {
  const link = { createdAt: new Date().toISOString(), expiresAt: new Date(Date.now() + 300_000).toISOString() };
  const links = [
    { ...link, id: "l1", label: "Tablet", scopes: ["terminal:read", "review:write"] },
    { ...link, id: "l2", label: "Old link" },
  ];
  return mounted({ network: true, addresses: [LAN], links }, async () => {
    assert.match(text(), /Tablet/);
    assert.match(text(), /Old link/);
    assert.equal(button("Permissions (1)"), undefined);
    await click("Permissions (2)");
    const shown = document.querySelector('[data-slot="popover-content"]')!.textContent!;
    assert.match(shown, /View terminals/);
    assert.match(shown, /review:write/, "a permission without a name of its own shows as T3 names it");
  });
});

const box = (title: string) =>
  [...document.querySelectorAll<HTMLInputElement>('[role="dialog"] input[type="checkbox"]')].find(
    ({ labels }) => labels![0]!.textContent!.startsWith(title),
  );
const tick = async (title: string) => {
  await React.act(async () => box(title)!.click());
  await settle();
};
const ticked = () =>
  [...document.querySelectorAll<HTMLInputElement>('[role="dialog"] input[type="checkbox"]')].filter(
    ({ checked }) => checked,
  ).length;

void test("the person chooses the permissions of a link before the code is made", () =>
  mounted({ network: true, addresses: [LAN] }, async () => {
    await click("Pair a device");
    assert.equal(ticked(), 16, "the standard choice leaves out only the relay setup");
    assert.equal(box("Configure T3 Connect")!.checked, false);
    assert.match(text(), /Terminal commands can read or change files/);
    await click("Read only");
    assert.equal(ticked(), 4);
    assert.doesNotMatch(text(), /Terminal commands can read or change files/);
    await tick("View terminals");
    await tick("Use terminals");
    assert.equal(box("View terminals")!.checked, true, "a terminal that takes input also shows its output");
    await tick("View terminals");
    assert.equal(box("Use terminals")!.checked, false);
    await tick("View diagnostics");
    await tick("Read files");
    await tick("View chats and projects");
    assert.match(text(), /Select at least one permission/);
    assert.equal(button("Create link")!.disabled, true);
    await tick("Read files");
    assert.deepEqual(calls, []);
    await click("Create link");
    assert.deepEqual(calls, [{ path: "createLink", args: [{ address: LAN.url, scopes: ["filesystem:read"] }] }]);
  }));

void test("a paired browser offers only the permissions that it has", async () => {
  const page = dom.window as unknown as { __APP_ENV__: Record<string, unknown> };
  const before = page.__APP_ENV__;
  page.__APP_ENV__ = { ...before, paired: true, pairedScopes: "orchestration:read access:read access:write" };
  try {
    await mounted({ network: true, addresses: [LAN], devices: [PHONE] }, async () => {
      assert.ok(button("Remove My phone"));
      await click("Pair a device");
      assert.equal(document.querySelectorAll('[role="dialog"] input[type="checkbox"]').length, 3);
      await click("Create link");
      assert.deepEqual(calls[0]!.args, [
        { address: LAN.url, scopes: ["orchestration:read", "access:read", "access:write"] },
      ]);
    });
    page.__APP_ENV__ = { ...page.__APP_ENV__, pairedScopes: "orchestration:read access:read" };
    const links = [{ id: "l2", createdAt: PHONE.pairedAt, expiresAt: new Date(Date.now() + 300_000).toISOString() }];
    await mounted({ network: true, addresses: [LAN], devices: [PHONE], links }, async () => {
      assert.match(text(), /My phone/);
      for (const label of ["Pair a device", "Remove My phone", "Remove all devices", "Cancel the pairing code"])
        assert.equal(button(label), undefined, label);
    });
  } finally {
    page.__APP_ENV__ = before;
  }
});

void test("the dialog offers a browser only when the web screens run", () =>
  mounted({ network: true, addresses: [LAN] }, async () => {
    await pair();
    assert.match(text(), /open the link in a browser/);
    await tell({ browser: "port_in_use" });
    assert.match(text(), /another program on this computer uses its port/);
    assert.doesNotMatch(text(), /open the link in a browser/);
    // The local network is open while Tailscale starts, fails and works again.
    await tell({ browser: "open", browserTailscale: "starting" });
    assert.match(text(), /open the link in a browser/);
    assert.match(text(), /Tailscale is not ready yet/);
    await tell({ browser: "open", browserTailscale: "failed" });
    assert.match(text(), /open the link in a browser/);
    assert.match(text(), /Tailscale did not publish/);
    await tell({ browser: "open", browserTailscale: undefined });
    assert.match(text(), /open the link in a browser/);
    assert.doesNotMatch(text(), /Tailscale (did not|is not)/);
    await tell({ browser: "none" });
    assert.match(text(), /a browser cannot open/);
  }));

void test("an expired code goes away and a new one is one click away", async () => {
  linkLife = 30;
  try {
    await mounted({ network: true, addresses: [LAN] }, async () => {
      await pair();
      await settle(60);
      assert.match(text(), /The code expired/);
      assert.equal(document.querySelector('[role="dialog"] svg[height="200"]'), null);
      linkLife = 300_000;
      await click("New code");
      assert.equal(calls.length, 2);
      assert.ok(document.querySelector('[role="dialog"] svg[height="200"]'));
    });
  } finally {
    linkLife = 300_000;
  }
});

void test("a device goes only after the confirmation", () =>
  mounted({ network: true, addresses: [LAN], devices: [PHONE] }, async () => {
    await click("Remove My phone");
    assert.deepEqual(calls, []);
    await click("Remove");
    assert.deepEqual(calls, [{ path: "revokeDevice", args: ["d1"] }]);
  }));

void test("an organization's rule stops new access, but not turning it off", () =>
  mounted({ network: true, blocked: true }, async () => {
    assert.match(text(), /does not allow access from other devices/);
    assert.equal(toggle(0).disabled, false);
    assert.equal(toggle(1).disabled, true);
  }));

void test("the restart of the engine keeps the section on the screen", () =>
  mounted({ network: true, addresses: [LAN] }, async () => {
    await React.act(async () => {
      send({ type: "error", error: { code: "disconnected", message: "gone" } });
    });
    await settle();
    assert.equal(toggle(0).getAttribute("aria-checked"), "true");
    state = { ...state, network: false, addresses: [] };
    await settle(700);
    assert.equal(toggle(0).getAttribute("aria-checked"), "false");
  }));

void test("a shared screen names no device and cannot remove or pair one", () =>
  mounted({ network: true, addresses: [LAN], devices: [PHONE] }, async () => {
    React.act(() => setDevicePrefs({ coverPrivate: true }));
    assert.doesNotMatch(text(), /My phone/);
    assert.equal(button("Remove My phone"), undefined);
    assert.equal(button("Pair a device"), undefined);
    React.act(() => setDevicePrefs({ coverPrivate: false }));
    assert.match(text(), /My phone/);
  }));

void test("a phone away from home pairs over the public address of T3 Connect, and not after the account ended it", async () => {
  const link = { revoked: false, tunnel: true, publish: false, holdWebhooks: false, liveActivities: false, address: "https://computer.example.test", toolsUrl: null, reach: null };
  const open = closed;
  try {
    account = { link };
    await mounted(open, async () => {
      await pair();
      assert.deepEqual(calls, [{ path: "createLink", args: [{ address: link.address, scopes: STANDARD }] }]);
      assert.match(text(), /a browser cannot open/, "the tunnel forwards only the port of the engine");
      assert.doesNotMatch(text(), /open the link in a browser/);
    });
    await mounted({ ...open, blocked: true }, async () => assert.equal(button("Pair a device"), undefined));
    account = { link: { ...link, revoked: true } };
    await mounted(open, async () => assert.equal(button("Pair a device"), undefined));
  } finally {
    account = null;
  }
});
