/* The capture in the chat and in Settings, on a mounted page with a fake desktop bridge. snap-shot.render.test.ts spawns it. */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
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
  NodeFilter: dom.window.NodeFilter,
  HTMLInputElement: dom.window.HTMLInputElement,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  CustomEvent: dom.window.CustomEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  sessionStorage: dom.window.sessionStorage,
  localStorage: dom.window.localStorage,
  KeyboardEvent: dom.window.KeyboardEvent,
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

const env = { apiUrl: "https://api.example.test", localMode: true };
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = env;

let engine = "ready";
globalThis.fetch = (async (input: RequestInfo | URL) => {
  const path = new URL(String(input)).pathname;
  if (!path.endsWith("/status")) throw new Error(`unexpected request ${path}`);
  return Response.json({ state: engine, message: null });
}) as typeof fetch;

// CSS has no behavior in this DOM test; the real component and controls still mount.
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "export {};", shortCircuit: true };
    return nextLoad(url, context);
  },
});

const { createRoot } = await import("react-dom/client");
const { toast } = await import("react-toastify");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } = await import(
  "@/shared/ui/primitives/dropdown-menu"
);
const { msg } = await import("@/shared/lib/messages");
const { CaptureRows, SnapSources, requestSnapShot, useSnapShot } = await import("./index");
const { sourceOf } = await import("./sources");
const { takenKeys } = await import("./taken-keys");

type Shot = {
  status: string;
  name?: string;
  type?: string;
  bytes?: Uint8Array;
  source?: { app: string; title: string; capturedAt: string; text?: { text: string; truncated: boolean } };
  flies?: true;
};
const TAKEN: Shot = { status: "taken", name: "screenshot-1.png", type: "image/png", bytes: new Uint8Array([1, 2, 3]) };
const WINDOWS = { status: "ready", windows: [{ id: "window:7:0", app: "Notes", title: "Plan", preview: null }] };

/** The desktop app: it records what the page asks and answers as the test says. */
function desktop() {
  const calls: unknown[] = [];
  let shot: ((shot: Shot) => void) | null = null;
  const fake = {
    calls,
    settings: { enabled: true, shortcut: "Shift+Meta+Digit9", sound: "off" } as Record<string, unknown>,
    textAllowed: false,
    permission: "ready",
    area: undefined as boolean | undefined,
    windows: WINDOWS as unknown,
    taken: TAKEN,
    setup: async (_action?: string): Promise<unknown> => null,
    keysWork: true,
    press: (result: Shot) => React.act(async () => shot!(result)),
    receives: () => shot !== null,
  };
  const capture = {
    state: async () => ({ settings: fake.settings, permission: fake.permission, textAllowed: fake.textAllowed, area: fake.area }),
    windows: async () => {
      if (fake.windows instanceof Error) throw fake.windows;
      return fake.windows;
    },
    take: async (target: unknown) => {
      calls.push(["take", target]);
      return fake.taken;
    },
    save: async (change: object) => {
      calls.push(["save", change]);
      if (fake.keysWork) fake.settings = { ...fake.settings, ...change };
      return { ok: fake.keysWork, settings: fake.settings };
    },
    listen: async (on: boolean) => void calls.push(["listen", on]),
    openPermission: async () => void calls.push(["openPermission"]),
    openTextPermission: async () => void calls.push(["openTextPermission"]),
    land: async (place: unknown) => void calls.push(["land", place]),
    setup: async (action?: string) => {
      if (action) calls.push(["setup", action]);
      return fake.setup(action);
    },
    restart: async () => void calls.push(["restart"]),
    onShot: (listener: (shot: Shot) => void) => {
      shot = listener;
      return () => {
        shot = null;
      };
    },
  };
  (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop = { capture };
  return fake;
}

const roots: Array<() => Promise<void>> = [];
let errors: unknown[] = [];
toast.error = ((text: unknown) => errors.push(text)) as unknown as typeof toast.error;
afterEach(async () => {
  while (roots.length) await roots.pop()!();
  engine = "ready";
  env.localMode = true;
  errors = [];
  delete (dom.window as unknown as { skynetDesktop?: unknown }).skynetDesktop;
});
after(() => dom.window.close());

const settle = () => React.act(() => new Promise<void>((r) => setTimeout(r, 20)));

async function mount(node: React.ReactElement) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(<TooltipProvider>{node}</TooltipProvider>));
  await settle();
  roots.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return container;
}

function Chat({ onPicture }: { onPicture: ((files: File[]) => void) | undefined }) {
  const { item, dialog } = useSnapShot(onPicture);
  return (
    <>
      <DropdownMenu open modal={false}>
        <DropdownMenuTrigger />
        <DropdownMenuContent>{item}</DropdownMenuContent>
      </DropdownMenu>
      {dialog}
    </>
  );
}

type Key = Parameters<typeof msg>[0];
const byText = (text: string, selector: string) =>
  [...document.querySelectorAll<HTMLElement>(selector)].find((el) => el.textContent?.includes(text));
const item = () => byText(msg("snap_shot.take"), '[role="menuitem"]');
const button = (key: Key) => byText(msg(key), "button");
const click = async (el: HTMLElement | undefined) => {
  assert.ok(el, "the control is on the page");
  await React.act(async () => el.click());
  await settle();
};
const files = () => {
  const got: File[] = [];
  return { got, add: (list: File[]) => void got.push(...list) };
};

void test("a chosen window goes into the draft, and the dialog closes", async () => {
  const app = desktop();
  const draft = files();
  await mount(<Chat onPicture={draft.add} />);
  await click(item());
  await click(byText("Notes", "button"));
  assert.deepEqual(app.calls.at(-1), ["take", { kind: "window", id: "window:7:0" }]);
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.equal(draft.got.length, 1);
  assert.deepEqual([draft.got[0]!.name, draft.got[0]!.type, draft.got[0]!.size], ["screenshot-1.png", "image/png", 3]);
});

void test("a cancelled area changes nothing, and a failed capture says so", async () => {
  const app = desktop();
  const draft = files();
  await mount(<Chat onPicture={draft.add} />);
  app.taken = { status: "cancelled" };
  await click(item());
  await click(button("snap_shot.area"));
  assert.deepEqual(errors, []);
  app.taken = { status: "failed" };
  await click(item());
  await click(button("snap_shot.area"));
  assert.deepEqual(errors, [msg("snap_shot.failed" as Key)]);
  assert.equal(draft.got.length, 0);
});

void test("the Windows app offers windows only, and its own keys", async () => {
  const app = desktop();
  app.area = false;
  app.windows = { status: "ready", windows: [] };
  await mount(<Chat onPicture={() => {}} />);
  await click(item());
  assert.ok(document.body.textContent!.includes(msg("snap_shot.no_windows_only")));
  assert.equal(byText(msg("snap_shot.area"), "button"), undefined);
  // The page's own keys use Control there, and Windows keeps some for itself.
  assert.equal(takenKeys("Control+Shift+KeyD", false), "agent.hotkeys.dictate");
  assert.equal(takenKeys("Control+Digit3", false), "agent.hotkeys.jump_chat");
  assert.equal(takenKeys("Control+KeyC", false), "snap_shot.windows");
  assert.equal(takenKeys("Alt+F4", false), "snap_shot.windows");
  assert.equal(takenKeys("Control+Alt+KeyS", false), null);
});

void test("a missing permission shows the steps, and the windows after the user comes back", async () => {
  const app = desktop();
  app.windows = { status: "no-permission" };
  await mount(<Chat onPicture={() => {}} />);
  await click(item());
  assert.ok(byText(msg("snap_shot.permission_title"), '[role="dialog"]'));
  await click(button("snap_shot.open_settings"));
  assert.deepEqual(app.calls.at(-1), ["openPermission"]);

  app.windows = { status: "needs-restart" };
  await React.act(async () => void window.dispatchEvent(new Event("focus")));
  await settle();
  await click(button("snap_shot.restart"));
  assert.deepEqual(app.calls.at(-1), ["restart"]);

  app.windows = WINDOWS;
  await React.act(async () => void window.dispatchEvent(new Event("focus")));
  await settle();
  assert.ok(byText("Notes", "button"));
});

void test("a window list that fails closes the dialog and says so", async () => {
  const app = desktop();
  app.windows = new Error("raw desktop text");
  await mount(<Chat onPicture={() => {}} />);
  await click(item());
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.deepEqual(errors, [msg("snap_shot.failed" as Key)]);
});

void test("the shortcut's picture goes into the draft while the chat is open, and only then", async () => {
  const app = desktop();
  const draft = files();
  await mount(<Chat onPicture={draft.add} />);
  assert.deepEqual(app.calls, [["listen", true]]);
  await app.press(TAKEN);
  assert.equal(draft.got.length, 1);
  await app.press({ status: "no-permission" });
  assert.ok(byText(msg("snap_shot.permission_title"), '[role="dialog"]'));
  await app.press({ status: "shortcut-failed" });
  assert.deepEqual(errors, [msg("snap_shot.shortcut_lost" as Key)]);
  await roots.pop()!();
  assert.deepEqual(app.calls.at(-1), ["listen", false]);
  assert.equal(app.receives(), false);
});

void test("the web, a hosted chat, an old desktop app and an engine that is off show nothing", async () => {
  const gone = async (node: React.ReactElement, why: string) => {
    await mount(node);
    assert.equal(item(), undefined, why);
    assert.equal(document.body.textContent!.includes(msg("snap_shot.setting")), false, why);
    await roots.pop()!();
  };
  const both = (
    <>
      <Chat onPicture={() => {}} />
      <CaptureRows />
    </>
  );
  await gone(both, "no bridge");
  const app = desktop();
  engine = "off";
  await gone(both, "engine off");
  engine = "ready";
  env.localMode = false;
  await gone(both, "remote mode");
  env.localMode = true;
  await gone(<Chat onPicture={undefined} />, "hosted chat");
  assert.deepEqual(app.calls.filter((call) => (call as unknown[])[1] === true), []);
});

void test("Settings saves a change, and says when the keys do not work", async () => {
  const app = desktop();
  const tab = await mount(<CaptureRows />);
  const toggle = () => tab.querySelector<HTMLElement>('[role="switch"]')!;
  assert.equal(toggle().getAttribute("aria-checked"), "true");
  await click(toggle());
  assert.deepEqual(app.calls, [["save", { enabled: false }]]);
  assert.equal(toggle().getAttribute("aria-checked"), "false");
  app.keysWork = false;
  await click(toggle());
  assert.equal(toggle().getAttribute("aria-checked"), "false");
  assert.deepEqual(errors, [msg("snap_shot.shortcut_refused" as Key)]);
});

void test("new keys pause the shortcut, and keys of another command are not saved", async (t) => {
  Object.defineProperty(navigator, "userAgent", { configurable: true, value: "Macintosh" });
  t.after(() => void Reflect.deleteProperty(navigator, "userAgent"));
  const app = desktop();
  const tab = await mount(
    <>
      <Chat onPicture={() => {}} />
      <CaptureRows />
    </>,
  );
  const press = async (code: string, key: string, init: KeyboardEventInit) => {
    for (const type of ["keydown", "keyup"])
      await React.act(async () => {
        window.dispatchEvent(
          new dom.window.KeyboardEvent(type, { code, key, bubbles: true, cancelable: true, ...init }),
        );
      });
    await settle();
  };
  const change = [...tab.querySelectorAll("button")].find((b) =>
    (b.getAttribute("aria-label") ?? b.textContent ?? "").includes(msg("snap_shot.shortcut_change")),
  );
  await click(change);
  assert.deepEqual(app.calls.at(-1), ["listen", false]);
  await press("KeyN", "n", { metaKey: true });
  assert.ok(tab.textContent!.includes(msg("agent.hotkeys.new_chat")));
  assert.equal(app.calls.some((call) => (call as unknown[])[0] === "save"), false);
  await press("Digit8", "8", { metaKey: true, shiftKey: true });
  assert.ok(app.calls.some((call) => JSON.stringify(call) === '["save",{"shortcut":"Shift+Meta+Digit8"}]'));
  assert.deepEqual(app.calls.at(-1), ["listen", true]);
});

const SOURCE = { app: "Notes", title: "Plan", capturedAt: "2026-12-30T10:00:00.000Z" };

void test("the window's name and text stay with the picture, and the user can read them", async () => {
  const app = desktop();
  const draft = files();
  await mount(<Chat onPicture={draft.add} />);
  const source = { ...SOURCE, text: { text: "Buy milk", truncated: true } };
  await app.press({ ...TAKEN, name: "screenshot-text.png", source });
  assert.deepEqual(sourceOf("screenshot-text.png"), source);
  const row = await mount(<SnapSources names={["other.png", "screenshot-text.png"]} />);
  const shown = [...row.querySelectorAll("button")];
  assert.equal(shown.length, 1);
  assert.equal(shown[0]!.textContent, "Notes · Plan");
  await click(shown[0]);
  assert.equal(document.querySelector("pre")!.textContent, "Buy milk");
  assert.ok(byText(msg("snap_shot.source_cut" as Key), "p"));
});

void test("a picture that flies lands on its new tile, and goes away when the draft takes none", async () => {
  const app = desktop();
  const add = () => {
    const tile = document.createElement("div");
    tile.dataset.mediaTile = "";
    tile.getBoundingClientRect = () => ({ x: 5, y: 6, width: 70, height: 80 }) as DOMRect;
    document.body.append(tile);
  };
  const lands = () => app.calls.filter((call) => (call as unknown[])[0] === "land");
  const until = async (count: number) => {
    for (let turn = 0; turn < 100 && lands().length < count; turn += 1) await settle();
  };
  await mount(<Chat onPicture={add} />);
  await app.press({ ...TAKEN, flies: true });
  await until(1);
  assert.deepEqual(lands(), [["land", { x: 5, y: 6, width: 70, height: 80 }]]);
  await roots.pop()!();
  await mount(<Chat onPicture={() => {}} />);
  await app.press({ ...TAKEN, flies: true });
  await until(2);
  assert.deepEqual(lands()[1], ["land", null]);
  document.querySelector("[data-media-tile]")!.remove();
});

void test("the app search opens the window choice, also in a chat that opens after it", async () => {
  desktop();
  assert.equal(requestSnapShot(), false);
  await mount(<Chat onPicture={() => {}} />);
  assert.ok(byText("Notes", "button"));
  await roots.pop()!();
  await mount(<Chat onPicture={() => {}} />);
  assert.equal(byText("Notes", "button"), undefined);
  await React.act(async () => assert.equal(requestSnapShot(), true));
  await settle();
  assert.ok(byText("Notes", "button"));
});

void test("Settings turns the flash, the move and the window text off, and asks for the permission", async () => {
  const app = desktop();
  const old = await mount(<CaptureRows />);
  assert.equal(old.querySelectorAll('[role="switch"]').length, 1, "an older desktop app has no such parts");
  await roots.pop()!();
  app.settings = { ...app.settings, flash: true, fly: true, text: true };
  const tab = await mount(<CaptureRows />);
  const switches = () => [...tab.querySelectorAll<HTMLElement>('[role="switch"]')];
  assert.equal(switches().length, 4);
  await click(button("snap_shot.open_settings"));
  assert.deepEqual(app.calls.at(-1), ["openTextPermission"]);
  for (const [index, change] of [{ flash: false }, { fly: false }, { text: false }].entries()) {
    await click(switches()[index + 1]);
    assert.deepEqual(app.calls.at(-1), ["save", change]);
  }
  assert.equal(button("snap_shot.open_settings"), undefined);
});

void test("a Linux desktop shows its step, and an old answer does not replace the newest one", async () => {
  const app = desktop();
  let finishOld = (_setup: unknown) => {};
  let status = "not-installed";
  app.setup = async (action) => {
    if (action === "install") status = "restart-required";
    return { kind: "gnome", status };
  };
  const tab = await mount(<CaptureRows />);
  const button = (key: "snap_shot.setup_action_install") => [...tab.querySelectorAll("button")].find((b) => b.textContent === msg(key));
  assert.ok(tab.textContent!.includes(msg("snap_shot.setup_not_installed")));
  const answer = app.setup;
  app.setup = () => new Promise((resolve) => (finishOld = resolve));
  await React.act(async () => void window.dispatchEvent(new dom.window.Event("focus")));
  await settle();
  app.setup = answer;
  await click(button("snap_shot.setup_action_install"));
  await settle();
  assert.deepEqual(app.calls.at(-1), ["setup", "install"]);
  await React.act(async () => finishOld({ kind: "gnome", status: "not-installed" }));
  assert.ok(tab.textContent!.includes(msg("snap_shot.setup_restart_required")));
  assert.equal(button("snap_shot.setup_action_install"), undefined);
});

void test("a desktop without a step shows no row, and a step that fails keeps the true state", async () => {
  const app = desktop();
  const none = await mount(<CaptureRows />);
  assert.equal(none.textContent!.includes(msg("snap_shot.setup")), false);
  app.setup = async (action) => {
    if (action) throw new Error("refused");
    return { kind: "kde", status: "ready" };
  };
  await React.act(async () => void window.dispatchEvent(new dom.window.Event("focus")));
  await settle();
  const remove = [...none.querySelectorAll("button")].find((b) => b.textContent === msg("snap_shot.setup_action_remove"));
  await click(remove);
  await settle();
  assert.deepEqual(app.calls.at(-1), ["setup", "remove"]);
  assert.ok(none.textContent!.includes(msg("snap_shot.setup_ready")));
  assert.equal(remove!.disabled, false);
});
