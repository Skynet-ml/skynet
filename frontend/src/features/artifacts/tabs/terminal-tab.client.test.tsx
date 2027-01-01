/*
 * The pane's Terminal tabs in jsdom, with a fake Mac backend that keeps the shells and can
 * hold a request back. node --test cannot load .tsx, so a jiti child runs it. To run it by
 * hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, it, mock } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { act } from "react";

import { PHONE_MEDIA_QUERY } from "@/shared/lib/device-class";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

// Node cannot load a stylesheet.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

/** The device class; a change of it swaps the phone and desktop shells. */
let phoneNow = false;
const mediaListeners = new Set<() => void>();

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
Object.assign(dom.window, {
  __APP_MESSAGES__: buildActiveCatalog("en"),
  __APP_ENV__: { apiUrl: "http://mac.test", localMode: true },
  matchMedia: (query: string) => ({
    get matches() {
      return query === PHONE_MEDIA_QUERY && phoneNow;
    },
    addEventListener: (_: string, listener: () => void) =>
      query === PHONE_MEDIA_QUERY && mediaListeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => mediaListeners.delete(listener),
  }),
});
// xterm.js starts after the fonts load. jsdom has no canvas for it, so the fonts never do.
Object.assign(dom.window.document, {
  fonts: { load: async () => [], ready: new Promise(() => {}) },
});
dom.window.HTMLCanvasElement.prototype.getContext = () => null;
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  customElements: dom.window.customElements,
  matchMedia: (dom.window as unknown as { matchMedia: unknown }).matchMedia,
  HTMLElement: dom.window.HTMLElement,
  HTMLInputElement: dom.window.HTMLInputElement,
  CustomEvent: dom.window.CustomEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  Node: dom.window.Node,
  NodeFilter: dom.window.NodeFilter,
  Element: dom.window.Element,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
  requestAnimationFrame: (f: () => void) => setTimeout(f, 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  fetch: (url: string, init?: RequestInit) => {
    if (init?.body) bodies.push(JSON.parse(String(init.body)));
    return backend(new URL(String(url)), init?.method ?? "GET");
  },
});

/** The backend's shells by key (`chat#tab`), with an id for each shell that started. */
const shells = new Map<string, string>();
/** The body of each request that has one. */
const bodies: unknown[] = [];
/** The backend refuses a new shell because the chat's account cannot be used. */
let refuseStart = false;
/** Each start, stop and move that reached the backend, in order. */
const calls: string[] = [];
/** Requests to hold back: a pattern for `METHOD key`, and the promise that lets them pass. */
let hold: { match: RegExp; until: Promise<void> } | null = null;
let failAdopts = 0;
/** The backend starts no shell for a draft that a chat took. */
const taken = new Set<string>();
/** The test's name for each draft key, in the order they reach the backend: draft, draft2, ... */
const draftNames = new Map<string, string>();
/** What runs in each shell; null when the backend cannot tell. */
let activity: { running: boolean; command: string | null } | null = null;
/** The shells in which a command runs, so they take no line. */
const busy = new Set<string>();
let started = 0;
/** The backend cannot clear the engine's history. */
let failClear = false;
/** How many of the next shells end at once. */
let endAtOnce = 0;

const nameOf = (owner: string) => {
  if (!owner.startsWith("draft-")) return owner;
  const n = draftNames.size + 1;
  if (!draftNames.has(owner)) draftNames.set(owner, n === 1 ? "draft" : `draft${n}`);
  return draftNames.get(owner) as string;
};

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
const shell = (id: string) => ({ id, status: "running", exit_code: null });

/** Answer a Terminal route as `core/api/routers/local_terminal.py` does. */
async function backend(url: URL, method: string): Promise<Response> {
  const [, , root, owner = "", action] = url.pathname.split("/");
  if (root !== "terminal") return new Promise(() => {});
  const chat = nameOf(owner);
  const key = `${chat}#${url.searchParams.get("tab") ?? 0}`;
  const name = `${action ?? method} ${key}`;
  const held = hold;
  if (held?.match.test(name)) await held.until;
  calls.push(name);
  if (action === "adopt") {
    if (failAdopts > 0) {
      failAdopts--;
      return json({}, 404);
    }
    taken.add(chat);
    const to = url.searchParams.get("chat");
    const moved: Record<string, number> = {};
    for (const [from, id] of [...shells].filter(([k]) => k.startsWith(`${chat}#`))) {
      let tab = Number(from.split("#")[1]);
      if (shells.has(`${to}#${tab}`)) {
        const old = tab;
        for (tab = 1; shells.has(`${to}#${tab}`) || shells.has(`${chat}#${tab}`); ) tab++;
        moved[old] = tab;
      }
      shells.delete(from);
      shells.set(`${to}#${tab}`, id);
    }
    return json({ moved });
  }
  if (action === "run") {
    if (busy.has(key)) return json({ outcome: "busy" });
    if (!shells.has(key)) shells.set(key, `shell-${++started}`);
    return json({ outcome: "typed" });
  }
  if (action === "clear" || action === "input")
    return failClear && action === "clear" ? json({}, 404) : json(shell(shells.get(key) as string));
  if (action === "activity") return activity ? json(activity) : json({}, 502);
  if (method === "DELETE") {
    shells.delete(key);
    return json({ closed: true });
  }
  if (refuseStart) return json({ detail: "removed" }, 409);
  if (taken.has(chat)) return json({}, 503);
  if (!shells.has(key)) shells.set(key, `shell-${++started}`);
  const id = shells.get(key) as string;
  if (endAtOnce > 0) {
    endAtOnce--;
    shells.delete(key);
    return json({ id, status: "exited", exit_code: 0 });
  }
  return json(shell(id));
}

const { createRoot } = await import("react-dom/client");
const { PaneHost } = await import("../components/PaneHost");
const { openPaneTab } = await import("./registry");
const { runAction, runInTerminal, setTerminalAccounts } = await import("./terminal-tab");
const { msg } = await import("@/shared/lib/messages");
const { setKeyRules } = await import("@/shared/lib/key-rules");
const { TooltipProvider } = await import("@/shared/ui/primitives/tooltip");
const { AgenticIde } = await import("@/features/submit/agentic-ide/AgenticIde");
const { GeneralistPanelProvider, readPaneTabs, useGeneralistPanelStateOptional } = await import(
  "@/features/agent-panel"
);
const { adoptPaneTabs, notePaneTabs, paneTabsLoadMark } = await import(
  "@/features/agent-panel/lib/pane-tabs-api"
);
const { DeviceClassProvider, useIsPhone } = await import("@/shared/hooks/use-device-class");

let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
  shells.clear();
  calls.length = 0;
  hold = null;
  failAdopts = 0;
  endAtOnce = 0;
  taken.clear();
  draftNames.clear();
  phoneNow = false;
  mock.timers.reset();
});
after(() => dom.window.close());

const settle = () =>
  act(async () => {
    for (let i = 0; i < 30; i++) await new Promise((resolve) => setImmediate(resolve));
  });

/** How many times the pane lost its last tab, which closes the panel. */
let emptied = 0;

/** Show the pane of a chat; `turn` sends a blank chat's first message, `pick` shows another chat. */
async function pane(first: string | null = null) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = async (chat: string | null, adopted: string | null) => {
    await act(async () =>
      root.render(
        <TooltipProvider>
          <PaneHost
            changes={<p />}
            chatKey={chat}
            conversationId={chat}
            adoptedChatKey={adopted}
            saved={chat ? { tabs: [], active: null } : null}
            onEmpty={() => emptied++}
          />
        </TooltipProvider>,
      ),
    );
    await settle();
  };
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await render(first, null);
  const buttons = () => [...host.querySelectorAll("button")];
  const press = async (button: Element | undefined) => {
    assert.ok(button, "the button shows");
    await act(async () => (button as HTMLElement).click());
    await settle();
  };
  return {
    turn: (chat: string) => render(chat, chat),
    pick: (chat: string | null) => render(chat, null),
    show: async (kind: "terminal" | "tasks") => {
      await act(async () => openPaneTab({ kind, ref: null, preview: false }));
      await settle();
    },
    /** Add one more Terminal tab from an Overview tab. */
    more: async () => {
      await press(buttons().find((b) => b.getAttribute("aria-label") === msg("artifacts.new_tab")));
      await press(
        buttons().find(
          (b) => b.textContent === msg("agent.terminal.tab") && !b.closest('[role="group"]'),
        ),
      );
    },
    /** Close the Terminal tab at this place in the row. */
    close: async (at: number) => {
      const chips = [...host.querySelectorAll('[role="group"] > div')].filter((chip) =>
        chip.textContent?.includes(msg("agent.terminal.tab")),
      );
      await press([...(chips[at]?.querySelectorAll("button") ?? [])].at(-1));
    },
    host,
    /** The open tabs without an Overview. */
    names: () =>
      [...host.querySelectorAll('[data-chip]:not([data-chip^="overview"])')].map(
        (chip) => chip.textContent ?? "",
      ),
  };
}

const gate = () => {
  let open = () => {};
  const until = new Promise<void>((resolve) => (open = resolve));
  return { until, open };
};

void it("the first message moves a hidden tab's shell at once", async () => {
  const p = await pane();
  await p.show("terminal");
  const mine = shells.get("draft#0");
  assert.ok(mine);
  await p.show("tasks");
  await p.turn("A");
  assert.equal(shells.get("A#0"), mine);
  await p.show("terminal");
  assert.deepEqual(calls, ["POST draft#0", "adopt draft#0", "POST A#0"]);
  assert.equal(shells.size, 1);
});

void it("the agent's shell came first: the user's shell shows in one more tab", async () => {
  const p = await pane();
  await p.show("terminal");
  const mine = shells.get("draft#0");
  shells.set("A#0", "agents");
  await p.turn("A");
  assert.equal(shells.get("A#0"), "agents");
  assert.equal(shells.get("A#1"), mine);
  assert.equal(p.names().length, 2);
  assert.equal(calls.at(-1), "POST A#1", "the tab with the user's shell is on show");
});

void it("a close before or during the move stops the draft's shell", async () => {
  const p = await pane();
  await p.show("terminal");
  await p.more();
  await p.more();
  assert.deepEqual([...shells.keys()], ["draft#0", "draft#1", "draft#2"]);
  await p.close(2);
  assert.deepEqual([...shells.keys()], ["draft#0", "draft#1"]);
  const slow = gate();
  hold = { match: /^adopt/, until: slow.until };
  await p.turn("A");
  await p.close(1);
  slow.open();
  await settle();
  assert.deepEqual([...shells.keys()], ["A#0"]);
  assert.ok(!p.host.textContent?.includes(msg("agent.terminal.start_failed")));
});

void it("a slow close does not stop the shell of the same tab opened again", async () => {
  const p = await pane("A");
  await p.show("terminal");
  await p.more();
  const slow = gate();
  hold = { match: /^DELETE/, until: slow.until };
  await p.close(1);
  await p.more();
  slow.open();
  await settle();
  assert.deepEqual([...shells.keys()], ["A#0", "A#1"]);
  assert.ok(calls.lastIndexOf("POST A#1") > calls.indexOf("DELETE A#1"));
});

void it("a close while the shell still starts stops it", async () => {
  const p = await pane("A");
  await p.show("terminal");
  const slow = gate();
  hold = { match: /^POST A#1/, until: slow.until };
  await p.more();
  await p.close(1);
  slow.open();
  await settle();
  assert.deepEqual([...shells.keys()], ["A#0"]);
});

void it("a slow open with the draft key reaches the backend before the move", async () => {
  const p = await pane();
  const slow = gate();
  hold = { match: /^POST draft/, until: slow.until };
  await p.show("terminal");
  await p.turn("A");
  const run = runInTerminal("A", "true");
  await settle();
  assert.equal(calls.length, 0);
  slow.open();
  await act(async () => run);
  await settle();
  assert.deepEqual([...shells.keys()], ["A#0"]);
  assert.deepEqual(calls.slice(0, 2), ["POST draft#0", "adopt draft#0"]);
  assert.ok(calls.indexOf("run A#0") > 1);
});

void it("the move asks again after a failure", async () => {
  const p = await pane();
  await p.show("terminal");
  const mine = shells.get("draft#0");
  failAdopts = 2;
  mock.timers.enable({ apis: ["setTimeout"] });
  await p.turn("A");
  assert.equal(shells.has("A#0"), false);
  for (let i = 0; i < 2; i++) {
    mock.timers.tick(1000);
    await settle();
  }
  assert.deepEqual([...shells], [["A#0", mine]]);
});

void it("a pick of another chat leaves the draft's shells alone", async () => {
  const p = await pane();
  await p.show("terminal");
  await p.pick("B");
  assert.deepEqual(calls, ["POST draft#0"]);
  assert.deepEqual([...shells.keys()], ["draft#0"]);
});

const shown = (host: HTMLElement) =>
  [...host.querySelectorAll("[data-shell]")].map((each) => each.getAttribute("data-shell"));
const splitButton = (host: HTMLElement, key: string) =>
  [...host.querySelectorAll("button")].find(
    (b) => b.getAttribute("aria-label") === msg(key as Parameters<typeof msg>[0]),
  );
const click = async (button: HTMLElement | undefined) => {
  assert.ok(button, "the button shows");
  await act(async () => button.click());
  await settle();
};

void it("a split starts its own shell in the tab; its close stops only that shell", async () => {
  const p = await pane("A");
  await p.show("terminal");
  await click(splitButton(p.host, "keybindings.terminal_split"));
  assert.deepEqual(shown(p.host), ["0", "99"]);
  assert.deepEqual([...shells.keys()], ["A#0", "A#99"]);
  assert.equal(p.names().length, 1);
  await click(splitButton(p.host, "keybindings.terminal_split_vertical"));
  await click(splitButton(p.host, "keybindings.terminal_split"));
  assert.equal(shown(p.host).length, 4);
  assert.equal(splitButton(p.host, "keybindings.terminal_split")?.disabled, true, "four is the limit");
  await click(p.host.querySelector<HTMLElement>('[data-shell="99"] button:last-of-type') ?? undefined);
  assert.deepEqual([...shells.keys()], ["A#0", "A#98", "A#97"]);
  assert.equal(shown(p.host).includes("99"), false);
  await p.close(0);
  assert.deepEqual([...shells.keys()], ["A#0"], "the agent's shell stays, the splits stop");
});

void it("a split shell of a new chat moves with the first message", async () => {
  const p = await pane();
  await p.show("terminal");
  await click(splitButton(p.host, "keybindings.terminal_split"));
  const mine = shells.get("draft#99");
  assert.ok(mine);
  await p.turn("A");
  assert.equal(shells.get("A#99"), mine);
  assert.deepEqual(shown(p.host), ["0", "99"]);
  assert.equal(p.names().length, 1);
});

/** The X of one shell, or undefined. */
const closeOf = (host: HTMLElement, n: number) =>
  host.querySelector<HTMLElement>(`[data-shell="${n}"] button:last-of-type`) ?? undefined;

void it("the first shell closes alone, and the agent's shell runs on behind it", async () => {
  const p = await pane("first");
  await p.show("terminal");
  assert.equal(closeOf(p.host, 0), undefined, "a shell alone closes with its tab");
  await click(splitButton(p.host, "keybindings.terminal_split"));
  await click(closeOf(p.host, 0));
  assert.deepEqual(shown(p.host), ["99"]);
  assert.equal(p.names().length, 1);
  assert.deepEqual([...shells.keys()], ["first#0", "first#99"]);
  assert.equal(closeOf(p.host, 99), undefined);
  await click(splitButton(p.host, "keybindings.terminal_split"));
  assert.deepEqual(shown(p.host), ["99", "98"], "a new split does not bring the first shell back");
  await act(async () => runInTerminal("first", "true"));
  await settle();
  assert.deepEqual(shown(p.host), ["0", "99", "98"], "a command shows the shell that it goes to");
  await click(closeOf(p.host, 0));
  await p.close(0);
  assert.deepEqual([...shells.keys()], ["first#0"]);
  await p.show("terminal");
  assert.deepEqual(shown(p.host), ["0"]);
});

void it("the first shell of an extra tab stops when it closes alone", async () => {
  const p = await pane("extra");
  await p.show("terminal");
  await p.more();
  // The first tab stays mounted behind this one, with its own split buttons.
  const tab = p.host.querySelector('[data-shell="1"]')?.parentElement?.parentElement;
  await click(splitButton(tab as HTMLElement, "keybindings.terminal_split"));
  assert.deepEqual([...shells.keys()], ["extra#0", "extra#1", "extra#99"]);
  await click(closeOf(p.host, 1));
  assert.deepEqual([...shells.keys()], ["extra#0", "extra#99"]);
  await p.more();
  assert.equal(calls.at(-1), "POST extra#2", "the closed shell's tab keeps its number");
  await p.close(1);
  assert.deepEqual([...shells.keys()], ["extra#0", "extra#2"]);
});

/** Press a key on the element with the focus, as the browser does. */
const hit = async (init: KeyboardEventInit) => {
  const event = new dom.window.KeyboardEvent("keydown", { bubbles: true, cancelable: true, ...init });
  await act(async () => void (document.activeElement ?? document.body).dispatchEvent(event));
  await settle();
  return event.defaultPrevented;
};

/** Put the focus in a shell. jsdom has no xterm.js, so the test adds its text area. */
const focusShell = async (host: HTMLElement, n: number) => {
  const view = host.querySelector(`[data-shell="${n}"] [dir="ltr"]`);
  assert.ok(view, `shell ${n} shows`);
  let area = view.querySelector<HTMLElement>(".xterm textarea");
  if (!area) {
    const xterm = document.createElement("div");
    xterm.className = "xterm";
    area = document.createElement("textarea");
    xterm.append(area);
    view.append(xterm);
  }
  const target = area;
  await act(async () => target.focus());
};

void it("the close key closes shells one by one and never reaches the window", async () => {
  const when = { type: "identifier", name: "terminalFocus" } as const;
  setKeyRules([{ command: "terminal.close", key: "mod+w", condition: when }]);
  // `mod` is Ctrl here, as jsdom is not a Mac.
  const close = { key: "w", code: "KeyW", ctrlKey: true };
  try {
    const p = await pane("close-key");
    assert.equal(await hit(close), false, "without a terminal the key is the window's");
    await p.show("terminal");
    await click(splitButton(p.host, "keybindings.terminal_split"));
    await focusShell(p.host, 0);
    assert.equal(await hit(close), true);
    assert.deepEqual(shown(p.host), ["99"], "the first shell closes, not the tab");
    await focusShell(p.host, 99);
    assert.equal(await hit(close), true);
    assert.equal(p.names().length, 0, "the last shell closes the tab");
    assert.equal(await hit({ ...close, repeat: true }), true, "a held key stops at the terminal");
    assert.equal(await hit(close), false);
  } finally {
    setKeyRules(null);
  }
});

void it("the close key closes the tab in front, and the last one closes the panel", async () => {
  const outside = {
    type: "not",
    node: { type: "identifier", name: "terminalFocus" },
  } as const;
  setKeyRules([{ command: "rightPanel.close", key: "mod+w", condition: outside }]);
  const close = { key: "w", code: "KeyW", ctrlKey: true };
  emptied = 0;
  try {
    const p = await pane("panel-key");
    await p.show("terminal");
    await focusShell(p.host, 0);
    assert.equal(await hit(close), false, "in a terminal the key is the terminal's");
    (document.activeElement as HTMLElement).blur();
    await p.show("tasks");
    assert.equal(p.names().length, 2);
    assert.equal(await hit({ ...close, repeat: true }), true, "a held key closes nothing more");
    assert.equal(p.names().length, 2);
    assert.equal(await hit(close), true);
    assert.deepEqual(p.names(), [msg("agent.terminal.tab")]);
    assert.equal(emptied, 0);
    p.host.setAttribute("inert", "");
    assert.equal(await hit(close), false, "a closed panel leaves the key alone");
    p.host.removeAttribute("inert");
    await hit(close);
    assert.equal(p.names().length, 0);
    assert.equal(emptied, 1);
  } finally {
    setKeyRules(null);
  }
});

void it("Cmd+K in a terminal clears the engine's history and then the screen", async () => {
  Object.defineProperty(navigator, "userAgent", { value: "Mac", configurable: true });
  const key = { key: "k", code: "KeyK", metaKey: true };
  const sent = () => calls.filter((call) => /^(clear|input) /.test(call));
  try {
    const p = await pane("clear-key");
    await p.show("terminal");
    assert.equal(await hit(key), false, "outside the terminal the key is the search's");
    await focusShell(p.host, 0);
    bodies.length = 0;
    assert.equal(await hit(key), true);
    assert.deepEqual(sent(), ["clear clear-key#0", "input clear-key#0"]);
    assert.deepEqual(bodies, [{ data: "\u000c" }]);
    failClear = true;
    await hit(key);
    assert.equal(sent().at(-1), "input clear-key#0", "the screen clears without the engine");
  } finally {
    failClear = false;
    // The prototype's own value shows again.
    Reflect.deleteProperty(navigator, "userAgent");
  }
});

void it("the user's keys open, split, walk and close terminals", async () => {
  setKeyRules(
    (
      [
        ["terminal.toggle", "alt+j"],
        ["terminal.new", "alt+n"],
        ["terminal.split", "alt+d"],
        ["terminal.close", "alt+w"],
        ["terminal.next", "alt+]"],
      ] as const
    ).map(([command, key]) => ({ command, key })),
  );
  try {
    const p = await pane("keys");
    const press = async (key: string, code: string) => {
      const event = new dom.window.KeyboardEvent("keydown", {
        key,
        code,
        altKey: true,
        bubbles: true,
        cancelable: true,
      });
      await act(async () => void document.body.dispatchEvent(event));
      await settle();
      return event.defaultPrevented;
    };
    assert.equal(p.names().length, 0, "the pane opens no terminal by itself");
    assert.equal(await press("d", "KeyD"), false, "no terminal in front: the key stays free");
    assert.equal(calls.length, 0);
    assert.equal(await press("j", "KeyJ"), true);
    assert.equal(p.names().length, 1);
    await press("d", "KeyD");
    assert.deepEqual([...shells.keys()], ["keys#0", "keys#99"]);
    await press("w", "KeyW");
    assert.deepEqual([...shells.keys()], ["keys#0"], "the split in front closes, not the tab");
    await press("n", "KeyN");
    assert.equal(p.names().length, 2);
    const front = () => p.host.querySelector('[aria-current="true"]')?.closest<HTMLElement>("[data-chip]")?.dataset
        .chip;
    const second = front();
    await press("]", "BracketRight");
    assert.notEqual(front(), second);
    await press("]", "BracketRight");
    assert.equal(front(), second);
    await press("w", "KeyW");
    assert.equal(p.names().length, 1);
    assert.deepEqual([...shells.keys()], ["keys#0"]);
  } finally {
    setKeyRules(null);
  }
});

let showChat: (chat: string | null) => void = () => {};

/** The chat page as `app/chat/page.tsx` mounts it: a switch to another chat mounts a new IDE. */
function ChatPage() {
  const panel = useGeneralistPanelStateOptional();
  const chat = panel?.activeChatId ?? null;
  const report = panel?.reportChats;
  React.useEffect(() => {
    showChat = (next) => report?.(next, new Set(), new Set());
  }, [report]);
  const [mount, setMount] = React.useState({ chat, n: 0 });
  if (mount.chat !== chat) {
    const adopted = mount.chat === null && readPaneTabs().adopted === chat;
    setMount({ chat, n: adopted ? mount.n : mount.n + 1 });
  }
  const ide = (
    <AgenticIde
      key={mount.n}
      chat={<div />}
      texts={{}}
      repo={null}
      busy={false}
      onWrite={() => {}}
      account="acct"
    />
  );
  return useIsPhone() ? <div>{ide}</div> : <main>{ide}</main>;
}

/** Show the chat page on a blank chat. */
async function page() {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  await act(async () =>
    root.render(
      <TooltipProvider>
        <DeviceClassProvider initial="desktop">
          <GeneralistPanelProvider>
            <ChatPage />
          </GeneralistPanelProvider>
        </DeviceClassProvider>
      </TooltipProvider>,
    ),
  );
  await settle();
  return {
    /** Pick a chat in the sidebar, or a new chat with null. */
    pick: async (chat: string | null) => {
      await act(async () => {
        if (chat && !readPaneTabs().tabs.has(chat))
          notePaneTabs(chat, undefined, paneTabsLoadMark(chat));
        showChat(chat);
      });
      await settle();
    },
    /** Send the blank chat's first message, which saves it as this chat. */
    turn: async (chat: string) => {
      await act(async () => {
        adoptPaneTabs(chat);
        showChat(chat);
      });
      await settle();
    },
    /** Resize across the phone width. */
    flip: async () => {
      await act(async () => {
        phoneNow = !phoneNow;
        for (const listener of [...mediaListeners]) listener();
      });
      await settle();
    },
    terminal: async () => {
      await act(async () => openPaneTab({ kind: "terminal", ref: null, preview: false }));
      await settle();
    },
    /** The open tabs without an Overview. */
    names: () =>
      [...host.querySelectorAll('[data-chip]:not([data-chip^="overview"])')].map(
        (chip) => chip.textContent ?? "",
      ),
  };
}

void it("a later new chat gets its own shell and never takes the older one", async () => {
  const p = await page();
  await p.terminal();
  const old = shells.get("draft#0");
  await p.pick("page-b");
  await p.pick(null);
  await p.terminal();
  assert.deepEqual([...shells.keys()], ["draft#0", "draft2#0"]);
  const mine = shells.get("draft2#0");
  await p.turn("page-c");
  assert.equal(shells.get("page-c#0"), mine);
  assert.equal(shells.get("draft#0"), old, "the older shell stays with its own draft");
});

void it("a new chat keeps its shell over swaps of the phone and desktop shells", async () => {
  const p = await page();
  await p.terminal();
  const mine = shells.get("draft#0");
  await p.flip();
  await p.flip();
  assert.deepEqual([...shells], [["draft#0", mine]]);
  await p.turn("page-d");
  assert.deepEqual([...shells], [["page-d#0", mine]]);
});

void it("a new chat after a swap does not take the older new chat's shell", async () => {
  const p = await page();
  await p.terminal();
  await p.flip();
  await p.pick("page-b");
  await p.pick(null);
  await p.terminal();
  await p.flip();
  assert.deepEqual([...shells.keys()], ["draft#0", "draft2#0"]);
});

for (const [when, back] of [
  ["after", false],
  ["before", true],
] as const)
  void it(`the moved shell has a tab when the user comes back ${when} the move`, async () => {
    const chat = `page-back-${when}`;
    const p = await page();
    await p.terminal();
    const mine = shells.get("draft#0");
    shells.set(`${chat}#0`, "agents");
    const slow = gate();
    hold = { match: /^adopt/, until: slow.until };
    await p.turn(chat);
    await p.pick("page-b");
    if (back) await p.pick(chat);
    slow.open();
    await settle();
    if (!back) {
      assert.equal(p.names().length, 0, "the other chat gets no tab");
      await p.pick(chat);
    }
    assert.equal(shells.get(`${chat}#1`), mine);
    assert.equal(p.names().length, 2);
    // The tab is in the chat's saved tabs, so it stays on the next visit.
    await p.pick("page-b");
    await p.pick(chat);
    assert.equal(p.names().length, 2);
  });

void it("a closed first shell stays closed when a new chat is saved and shown again", async () => {
  const p = await pane();
  await p.show("terminal");
  await p.show("tasks");
  await p.close(0);
  await p.turn("D");
  await p.pick("B");
  await p.pick("D");
  await p.show("tasks");
  await p.more();
  assert.equal(calls.at(-1), "POST D#1");
});

void it("a new shell gets the account picks of its own chat only", async () => {
  setTerminalAccounts("acc-1", { "claude-code": "work" });
  bodies.length = 0;
  const p = await pane("acc-1");
  await p.show("terminal");
  assert.deepEqual(bodies, [{ accounts: { "claude-code": "work" } }]);
  await act(async () => runInTerminal("acc-1", "true"));
  assert.deepEqual(bodies.at(-1), { command: "true", accounts: { "claude-code": "work" } });
  await act(async () => runInTerminal("acc-2", "true"));
  assert.deepEqual(bodies.at(-1), { command: "true" });
  setTerminalAccounts(null, {});
});

void it("a shell with an account that is not known or cannot be used says to choose one", async () => {
  const refused = msg("cli_accounts.terminal_refused");
  setTerminalAccounts("acc-3", { "claude-code": "" });
  calls.length = 0;
  const p = await pane("acc-3");
  await p.show("terminal");
  assert.ok(p.host.textContent?.includes(refused), p.host.textContent ?? "");
  await act(async () => runInTerminal("acc-3", "true"));
  assert.deepEqual(calls.filter((call) => /^(POST|run) /.test(call)), []);
  setTerminalAccounts(null, {});
  refuseStart = true;
  try {
    await p.pick("acc-4");
    await p.show("terminal");
    assert.ok(p.host.textContent?.includes(refused), p.host.textContent ?? "");
  } finally {
    refuseStart = false;
  }
});

void it("starts a new shell when one ends, and shows no exit line", async () => {
  endAtOnce = 1;
  const view = await pane("chat-end");
  await view.show("terminal");
  assert.equal(calls.filter((c) => c === "POST chat-end#0").length, 2);
  // The backend reads the ended shell to keep its owner, so the tab must not delete it.
  assert.ok(!calls.includes("DELETE chat-end#0"));
  assert.ok(!view.host.textContent?.includes(msg("agent.terminal.restart")));
});

void it("stops after shells that end at once, and offers a restart", async () => {
  endAtOnce = 100;
  const view = await pane("chat-loop");
  await view.show("terminal");
  assert.equal(calls.filter((c) => c === "POST chat-loop#0").length, 3);
  assert.ok(view.host.textContent?.includes(msg("agent.terminal.restart")));
});

void it("in the installed app, a close asks only while a program runs and the choice is on", async () => {
  const env = window as unknown as { __APP_ENV__?: unknown; skynetDesktop?: unknown };
  const before = env.__APP_ENV__;
  env.__APP_ENV__ = { ...(before as object), localMode: true };
  let ask = true;
  env.skynetDesktop = { behaviour: { get: async () => ({ askBeforeTerminalClose: ask }) } };
  const dialog = () => document.querySelector('[role="dialog"]')?.textContent ?? "";
  const answer = async (label: string) => {
    const button = [...document.querySelectorAll<HTMLElement>('[role="dialog"] button')].find(
      (each) => each.textContent === label,
    );
    assert.ok(button, document.body.innerHTML);
    await act(async () => button.click());
    await settle();
  };
  const stops = () => calls.filter((call) => call.startsWith("DELETE")).length;
  try {
    const p = await pane("A");
    await p.show("terminal");
    await p.more();
    await p.more();
    await p.more();
    assert.equal(p.names().length, 4);

    activity = { running: true, command: "npm run dev" };
    await p.close(3);
    assert.ok(dialog().includes(msg("desktop_behaviour.terminal_title")), document.body.innerHTML);
    assert.ok(dialog().includes("npm run dev"));
    await answer(msg("desktop_behaviour.cancel"));
    assert.equal(p.names().length, 4);
    assert.equal(stops(), 0, "Cancel leaves the program alone");
    await p.close(3);
    await answer(msg("desktop_behaviour.terminal_confirm"));
    assert.equal(p.names().length, 3);
    assert.equal(stops(), 1);

    activity = { running: false, command: null };
    await p.close(2);
    assert.equal(p.names().length, 2, "an idle shell closes at once");

    activity = null;
    await p.close(1);
    assert.equal(p.names().length, 1, "a check that fails does not keep the tab open");

    activity = { running: true, command: "vim" };
    ask = false;
    await p.close(0);
    assert.equal(p.names().length, 0, "with the question off, a busy shell closes at once");
  } finally {
    env.__APP_ENV__ = before;
    delete env.skynetDesktop;
    activity = null;
  }
});

void it("an action takes the chat's shell while it is free, else a new tab", async () => {
  const p = await pane("act-1");
  assert.equal(await act(async () => runAction("act-1", "npm run dev", false)), true);
  await settle();
  assert.deepEqual([calls[0], [...shells.keys()]], ["run act-1#0", ["act-1#0"]]);
  busy.add("act-1#0");
  assert.equal(await act(async () => runAction("act-1", "npm test", false)), true);
  await settle();
  assert.deepEqual([...shells.keys()], ["act-1#0", "act-1#1"]);
  assert.equal(p.names().length, 2);
  assert.ok(calls.indexOf("run act-1#1") < calls.indexOf("POST act-1#1"), "the line starts the shell");
});

void it("an action that stops with the chat always has a shell of its own", async () => {
  const p = await pane("act-2");
  await p.show("terminal");
  bodies.length = 0;
  await act(async () => runAction("act-2", "npm run dev", true));
  await settle();
  assert.deepEqual([...shells.keys()], ["act-2#0", "act-2#1"]);
  assert.deepEqual(bodies, [{ command: "npm run dev", stop_on_settle: true }]);
});
