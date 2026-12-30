import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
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
  Element: dom.window.Element,
  Node: dom.window.Node,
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
};

const phone = (id: string, name: string, removed = false, signed_out = false) => ({
  id, name, created_at: "2026-12-01T10:00:00Z", removed, signed_out,
});
type Computer = ReturnType<typeof mac>;
const mac = (id: string, name: string, phones: Array<ReturnType<typeof phone>>) => ({
  id, name, phones, removal_id: `rc_${id}`, enabled: true, signed_out: false, removed: false, last_seen_at: "2026-12-02T10:00:00Z",
});
let computers: Computer[] = [];
let duringDelete = () => {};
let listAnswer: Promise<void> | null = null;
let linkAnswer: Promise<void> | null = null;
const calls: Array<{ call: string; body: unknown }> = [];
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const call = `${init?.method ?? "GET"} ${new URL(String(input)).pathname}`;
  calls.push({ call, body: init?.body ? JSON.parse(String(init.body)) : null });
  const json = (body: unknown, status = 200) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  if (call === "GET /remote-control/devices") {
    await listAnswer;
    return json(computers);
  }
  if (call === "DELETE /remote-control/phones/p1") {
    computers = computers.map((c) => ({ ...c, phones: c.phones.map((p) => ({ ...p, removed: p.removed || p.id === "p1" })) }));
    duringDelete();
    return new Response(null, { status: 204 });
  }
  if (call === "DELETE /remote-control/computers/rc_c1") {
    computers = computers.filter((c) => c.id !== "c1");
    return new Response(null, { status: 204 });
  }
  // The approval stops here, so the page never opens the app URL.
  if (call === "POST /desktop/link/authorize") await linkAnswer;
  if (call === "POST /desktop/link/authorize") return json({ code: "desktop.invalid_scope" }, 400);
  throw new Error(`unexpected request ${call}`);
}) as typeof fetch;
// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({ load(url, context, nextLoad) {
  if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
  return nextLoad(url, context);
} });
const { createRoot } = await import("react-dom/client");
const { SessionProvider } = await import("next-auth/react");
const { forgetResource, setResource } = await import("@/shared/hooks/use-cached-resource");
const { DesktopLinkConsent } = await import("./DesktopLinkConsent");
const { PairedPhonesSection } = await import("./PairedPhonesSection");
after(() => dom.window.close());

const OFFLINE =
  "Your computer is offline. To stop a direct connection now, remove the phone on the computer.";
const session = {
  user: { email: "fixture@example.test" }, expires: "2099-01-01", backendAccessToken: "token",
} as never;
const settle = () => React.act(async () => { await new Promise((done) => setTimeout(done, 20)); });

/** Mount one component, run the checks, and take it away. */
async function mounted(node: React.ReactNode, check: (box: HTMLElement) => Promise<void>) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  calls.length = 0;
  forgetResource("settings:paired-phones");
  try {
    await React.act(async () => root.render(
      <SessionProvider session={session} refetchOnWindowFocus={false}>{node}</SessionProvider>,
    ));
    await settle();
    await check(container);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}
const button = (scope: ParentNode, text: string) =>
  [...scope.querySelectorAll("button")].find((b) => (b.getAttribute("aria-label") ?? b.textContent) === text);
const query = (scope: string) => new URLSearchParams({
  response_type: "code", client_id: "skynet-desktop", redirect_uri: "skynet://link/callback",
  code_challenge: "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM", code_challenge_method: "S256",
  state: "s", scope, device_name: "Studio Mac",
}).toString();
const approvals = () => calls.filter(({ call }) => call === "POST /desktop/link/authorize");

void test("a request for phone control sends nothing before Allow", async () => {
  await mounted(<DesktopLinkConsent query={query("identity remote")} />, async (box) => {
    assert.match(box.textContent ?? "", /Allow phone control\?Studio Mac asks for phone control/);
    assert.match(box.textContent ?? "", /fixture@example\.test/, "the person sees which account approves");
    assert.equal(approvals().length, 0);
    await React.act(async () => button(box, "Allow")!.click());
    await settle();
    assert.equal(approvals().length, 1);
    assert.equal((approvals()[0]!.body as { scope: string }).scope, "identity remote");
  });
});

void test("every other link goes on by itself", async () => {
  await mounted(<DesktopLinkConsent query={query("identity sync")} />, async (box) => {
    assert.equal(button(box, "Allow"), undefined);
    assert.equal(approvals().length, 1);
  });
});

void test("the section is empty while no computer is known", async () => {
  computers = [];
  await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
    assert.equal(box.textContent, "");
  });
});

void test("a computer with no phone shows an empty list", async () => {
  computers = [mac("c1", "Studio Mac", [])];
  await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
    assert.match(box.textContent ?? "", /No phones are paired\./);
  });
});

void test("known computers show bones while they load, and an error with a retry", async () => {
  computers = [mac("c1", "Studio Mac", [phone("p1", "Ada's phone")])];
  const section = <PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />;
  await mounted(section, async () => {});
  let fail = (_: Error) => {};
  listAnswer = new Promise((_, reject) => (fail = reject));
  await mounted(section, async (box) => {
    assert.equal(box.querySelectorAll(".rounded-lg.border").length, 2, "a phone and a computer");
    assert.doesNotMatch(box.textContent ?? "", /Ada's phone/);
    await React.act(async () => fail(new Error("down")));
    listAnswer = null;
    await settle();
    assert.match(box.textContent ?? "", /Could not load security settings/);
    await React.act(async () => box.querySelector("button")!.click());
    await settle();
    assert.match(box.textContent ?? "", /Ada's phone/);
  });
});

void test("a slow first read of the phones shows its progress (SKY-1760)", async () => {
  computers = [mac("c1", "Studio Mac", [phone("p1", "Ada's phone")])];
  const section = <PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />;
  await mounted(section, async () => {});
  let now = performance.now();
  mock.method(performance, "now", () => now);
  let answer = () => {};
  listAnswer = new Promise((resolve) => (answer = resolve));
  try {
    await mounted(section, async (box) => {
      assert.equal(box.querySelectorAll('[role="progressbar"]').length, 0);
      now += 6000;
      await React.act(async () => void (await new Promise((done) => setTimeout(done, 1100))));
      assert.equal(box.querySelectorAll('[role="progressbar"]').length, 1);
      await React.act(async () => answer());
      await settle();
      assert.equal(box.querySelectorAll('[role="progressbar"]').length, 0);
      assert.match(box.textContent ?? "", /Ada's phone/);
    });
  } finally {
    listAnswer = null;
    mock.restoreAll();
  }
});

void test("a removal needs a confirmation and stays until the computer confirms it", async () => {
  computers = [mac("c1", "Studio Mac", [phone("p1", "Ada's phone"), phone("p2", "Old phone", true)])];
  await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
    assert.match(box.textContent ?? "", /Ada's phonePaired with Studio Mac on 2026-12-01/);
    const waiting = () => (box.textContent ?? "").split(OFFLINE).length - 1;
    assert.equal(waiting(), 1);
    assert.equal(button(box, "Remove Old phone"), undefined);
    await React.act(async () => button(box, "Remove Ada's phone")!.click());
    assert.equal(calls.some(({ call }) => call.startsWith("DELETE")), false);
    await React.act(async () => button(document, "Remove")!.click());
    await settle();
    assert.deepEqual(calls.filter(({ call }) => call.startsWith("DELETE")).map(({ call }) => call), [
      "DELETE /remote-control/phones/p1",
    ]);
    assert.equal(waiting(), 2);
    assert.equal(button(box, "Remove Ada's phone"), undefined);
  });
});

void test("a phone that signed out is not called removed, and can be removed", async () => {
  computers = [mac("c1", "Studio Mac", [phone("p1", "Ada's phone", false, true)])];
  await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
    assert.equal((box.textContent ?? "").includes(OFFLINE), false);
    assert.match(box.textContent ?? "", /This phone is signed out\./);
    assert.ok(button(box, "Remove Ada's phone"));
  });
});

void test("a late removal answer does not bring back an older list", async () => {
  computers = [mac("c1", "Studio Mac", [phone("p1", "Ada's phone"), phone("p2", "Old phone")])];
  let answer = () => {};
  await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
    // A newer answer lands while the removal runs, and the read after the removal stays open.
    duringDelete = () => {
      computers = [mac("c1", "Studio Mac", [phone("p1", "Ada's phone", true)])];
      setResource("settings:paired-phones", computers);
      listAnswer = new Promise((done) => { answer = done; });
    };
    try {
      await React.act(async () => button(box, "Remove Ada's phone")!.click());
      await React.act(async () => button(document, "Remove")!.click());
      await settle();
      assert.equal((box.textContent ?? "").includes("Old phone"), false);
    } finally {
      duringDelete = () => {};
      listAnswer = null;
      await React.act(async () => answer());
    }
  });
});

void test("a person removes a computer after a confirmation", async () => {
  computers = [mac("c1", "Old Mac", [phone("p1", "Ada's phone")]), mac("c2", "Studio Mac", [])];
  await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
    assert.match(box.textContent ?? "", /Old MacPhone control is on · Last used 2026-12-02/);
    await React.act(async () => button(box, "Remove Old Mac")!.click());
    assert.match(document.body.textContent ?? "", /No phone can control Old Mac any more\./);
    assert.equal(calls.some(({ call }) => call.startsWith("DELETE")), false);
    await React.act(async () => button(document, "Remove")!.click());
    await settle();
    assert.deepEqual(calls.filter(({ call }) => call.startsWith("DELETE")).map(({ call }) => call), [
      "DELETE /remote-control/computers/rc_c1",
    ]);
    assert.equal((box.textContent ?? "").includes("Old Mac"), false);
    assert.equal((box.textContent ?? "").includes("Ada's phone"), false);
    assert.ok(button(box, "Remove Studio Mac"));
  });
});

const REMOVED = "Removed. To stop a direct connection now, turn off phone control on the computer.";
const PHONE_SIGNED_OUT = "This phone is signed out. To use it again, pair it again.";
const on = { enabled: true, signed_out: false, removed: false };
const off = { ...on, enabled: false };
const signedOut = { ...off, signed_out: true };
const gone = { ...off, removed: true };
const LAST_USED = " · Last used 2026-12-02";

/**
 * One row for each state: the computer, its phone (removed, signed out), the text of the computer line, the text
 * below the phone, and which of the two has a "Remove" button.
 *
 * The web cannot know if a computer is online. A computer that hears of a removed phone confirms it, and the phone
 * leaves the list. So the offline text is only for a computer that can still confirm it. A removed computer cannot,
 * online or not, and a computer with a new key is a removed one here.
 */
const STATES: Array<[string, typeof on, [boolean, boolean], string, string, [boolean, boolean]]> = [
  ["on", on, [false, false], `Phone control is on${LAST_USED}`, "", [true, true]],
  ["off", off, [false, false], `Phone control is off${LAST_USED}`, "", [true, true]],
  ["computer signed out", signedOut, [false, false], `Signed out${LAST_USED}`, "", [true, true]],
  ["phone removed", on, [true, false], `Phone control is on${LAST_USED}`, OFFLINE, [true, false]],
  ["off, phone removed", off, [true, false], `Phone control is off${LAST_USED}`, OFFLINE, [true, false]],
  ["phone signed out", on, [false, true], `Phone control is on${LAST_USED}`, PHONE_SIGNED_OUT, [true, true]],
  ["computer signed out, phone removed", signedOut, [true, false], `Signed out${LAST_USED}`, OFFLINE, [true, false]],
  ["computer removed or with a new key", gone, [true, false], REMOVED, "", [false, false]],
];
for (const [state, computer, [removed, phoneSignedOut], line, note, buttons] of STATES) {
  void test(`each text is true: ${state}`, async () => {
    computers = [{ ...mac("c1", "Old Mac", [phone("p1", "Ada's phone", removed, phoneSignedOut)]), ...computer }];
    await mounted(<PairedPhonesSection formatDate={(iso) => iso.slice(0, 10)} />, async (box) => {
      const rows = [...box.querySelectorAll("li")].map((row) => row.textContent);
      assert.deepEqual(rows, [`Ada's phonePaired with Old Mac on 2026-12-01${note}`, `Old Mac${line}`]);
      assert.deepEqual([button(box, "Remove Old Mac"), button(box, "Remove Ada's phone")].map(Boolean), buttons);
    });
  });
}

void test("a slow sign-in approval shows its progress, and a refusal teaches no time", async (t) => {
  const { expectedWait } = await import("@/shared/lib/wait-estimate");
  let now = 0;
  t.mock.timers.enable({ apis: ["setInterval"] });
  t.mock.method(performance, "now", () => now);
  let answer = () => {};
  linkAnswer = new Promise((resolve) => (answer = resolve));
  try {
    await mounted(<DesktopLinkConsent query={query("identity sync")} />, async (box) => {
      assert.equal(box.querySelectorAll('[role="progressbar"]').length, 0);
      await React.act(async () => {
        now += 6000;
        t.mock.timers.tick(6000);
      });
      assert.equal(box.querySelectorAll('[role="progressbar"]').length, 1);
      await React.act(async () => answer());
      await settle();
      assert.equal(box.querySelectorAll('[role="progressbar"]').length, 0);
      assert.equal(expectedWait("desktop-link"), null);
    });
  } finally {
    linkAnswer = null;
  }
});
