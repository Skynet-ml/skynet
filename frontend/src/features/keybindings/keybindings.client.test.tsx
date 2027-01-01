import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { KeyBinding, KeyBindings, KeyRule } from "@/features/local-engine/types";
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
  KeyboardEvent: dom.window.KeyboardEvent,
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

const at = (command: string, key: string, custom = false): KeyBinding => ({
  command,
  key,
  when: "",
  custom,
});
const DEFAULTS = [at("chat.new", "ctrl+n"), at("sidebar.toggle", "ctrl+b")];
let saved: KeyBindings = { bindings: DEFAULTS, broken: false };
let fails = false;
/** The engine refuses every change after this many. */
let takes = Infinity;
const calls: Array<{ method: string; args: KeyRule[] }> = [];

/** The engine tells each window of a change. */
let sendKeys = () => {};

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = new URL(String(input)).pathname;
  if (path === "/local/engine/status") return json({ state: "on" });
  if (!path.includes("/v1/keybindings/")) return json({ result: null });
  if (fails) return json({ code: "failed", message: "no" }, 500);
  const method = path.split("/").at(-1)!;
  if (method === "watch") {
    return new Response(
      new ReadableStream<Uint8Array>({
        start(stream) {
          sendKeys = () =>
            stream.enqueue(new TextEncoder().encode(`${JSON.stringify({ type: "value", value: saved })}\n`));
          sendKeys();
        },
      }),
    );
  }
  const args = (JSON.parse(String(init!.body)) as { args: KeyRule[] }).args;
  if (method === "set") {
    if (takes-- <= 0) return json({ code: "failed", message: "no" }, 500);
    const [rule, old] = args as [KeyRule, KeyRule?];
    const next = { ...rule, custom: true, ...(old && { original: old }) } as KeyBinding;
    saved = {
      broken: false,
      bindings: [...saved.bindings.filter((b) => b.command !== old?.command || b.key !== old.key), next],
    };
  }
  if (method !== "list") calls.push({ method, args });
  return json({ result: saved });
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
const { formatMsg, msg } = await import("@/shared/lib/messages");
const { commandOf, hasKeyRules, isKeyCommand, KEY_COMMANDS, pageKeys, pressesCommand, sameKeys, setKeyRules } = await import("@/shared/lib/key-rules");
const { useChatShortcuts } = await import("@/features/sidebar/hooks/use-chat-shortcuts");
const { KeybindingsHost, KeybindingsSection } = await import("./index");
const { PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { commandName } = await import("./lib/command-names");
const { useCommandKey } = await import("@/shared/hooks/use-command-key");
const { offerUndo } = await import("@/shared/lib/undo-action");
const { SelectionCite } = await import("@/shared/ui/agent/selection-cite");
const { ComputerChip } = await import("@/features/agent-panel/components/ComputerChip");

const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
let unmount: (() => Promise<void>) | null = null;
afterEach(async () => {
  await unmount?.();
  unmount = null;
  saved = { bindings: DEFAULTS, broken: false };
  fails = false;
  takes = Infinity;
  calls.length = 0;
});
after(() => dom.window.close());

async function show() {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  unmount = async () => {
    await React.act(async () => root.unmount());
    host.remove();
  };
  await React.act(async () =>
    root.render(
      <LocaleProvider initialLocale="en">
        <KeybindingsHost />
        <KeybindingsSection />
      </LocaleProvider>,
    ),
  );
  await settle();
  return host;
}
type Key = Parameters<typeof msg>[0];
const field = (command: Parameters<typeof commandName>[0], keys: string) => {
  const name = commandName(command);
  const found = [...document.querySelectorAll("button[aria-pressed]")].find(
    (b) => b.textContent === keys && b.closest("div:has(> div)")?.parentElement?.textContent?.includes(name),
  );
  assert.ok(found, `a field for ${command} with ${keys}`);
  return found;
};
const click = async (node: Element) => {
  await React.act(async () => (node as HTMLElement).click());
  await settle();
};
const press = async (key: string, code: string, more: KeyboardEventInit = {}) => {
  const event = new KeyboardEvent("keydown", { key, code, bubbles: true, cancelable: true, ...more });
  await React.act(async () => void document.body.dispatchEvent(event));
  await settle();
  return event;
};
const open = async (host: HTMLElement) => click(host.querySelector("button[aria-expanded]")!);

void test("a recorded shortcut reaches the engine and works at once", async () => {
  const host = await show();
  await open(host);
  await click(field("chat.new", "Ctrl N"));
  // While it records, the old keys must not run their command.
  const old = new KeyboardEvent("keydown", { key: "b", code: "KeyB", ctrlKey: true });
  assert.equal(commandOf(old), null);
  await press("j", "KeyJ", { ctrlKey: true, altKey: true });
  assert.equal(calls.length, 1);
  assert.equal(calls[0]!.method, "set");
  assert.equal(calls[0]!.args[0]!.key, "mod+alt+j");
  assert.equal(calls[0]!.args[1]!.key, "ctrl+n");
  field("chat.new", "Ctrl Alt J");
  const now = new KeyboardEvent("keydown", { key: "j", code: "KeyJ", ctrlKey: true, altKey: true });
  assert.equal(commandOf(now), "chat.new");
});

void test("keys of another command are refused, and Esc leaves the keys as they are", async () => {
  const host = await show();
  await open(host);
  await click(field("chat.new", "Ctrl N"));
  await press("b", "KeyB", { ctrlKey: true });
  assert.equal(calls.length, 0);
  assert.match(host.textContent!, new RegExp(commandName("sidebar.toggle")));
  await press("Escape", "Escape");
  field("chat.new", "Ctrl N");
  assert.equal(calls.length, 0);
});

void test("Enter, Tab and Esc with a modifier are keys as all others; alone they stay with the app", async () => {
  const host = await show();
  await open(host);
  await click(field("chat.new", "Ctrl N"));
  await press("Enter", "Enter");
  await press("Escape", "Escape", { shiftKey: true });
  assert.ok(host.textContent!.includes(msg("keybindings.refused" as Key)));
  assert.equal(calls.length, 0);
  await press("Enter", "Enter", { ctrlKey: true, altKey: true });
  await click(field("sidebar.toggle", "Ctrl B"));
  assert.equal((await press("Tab", "Tab", { ctrlKey: true, altKey: true })).defaultPrevented, true);
  await click(field("sidebar.toggle", "Ctrl Alt Tab"));
  await press("Escape", "Escape", { ctrlKey: true, altKey: true });
  assert.deepEqual(
    calls.map(({ args }) => args[0]!.key),
    ["mod+alt+enter", "mod+alt+tab", "mod+alt+esc"],
  );
});

void test("the stop key and the recent-chat keys start as Skynet's own and take the user's keys", async () => {
  // The engine's own rules for the same commands and keys stay out.
  saved = {
    broken: false,
    bindings: [...DEFAULTS, at("thread.stop", "esc"), at("thread.next", "ctrl+tab")],
  };
  Object.assign(window, { skynetDesktop: {} });
  try {
    const host = await show();
    const tab = new KeyboardEvent("keydown", { key: "Tab", code: "Tab", ctrlKey: true });
    const escape = new KeyboardEvent("keydown", { key: "Escape", code: "Escape" });
    assert.equal(commandOf(tab), "thread.recent.next");
    assert.equal(commandOf(escape), "thread.stop");
    await open(host);
    field("thread.recent.next", "Ctrl Tab");
    field("thread.recent.previous", "Ctrl Shift Tab");
    await click(field("thread.stop", "Esc"));
    await press(".", "Period", { ctrlKey: true, altKey: true });
    // The engine has no such default, so there is no rule to replace.
    assert.deepEqual(calls, [
      { method: "set", args: [{ command: "thread.stop", key: "mod+alt+.", when: "!terminalFocus" }] },
    ]);
    assert.equal(commandOf(escape), null);
    const back = field("thread.stop", "Ctrl Alt .").parentElement!.lastElementChild!;
    await click(back);
    assert.equal(calls[1]!.method, "remove");
  } finally {
    Reflect.deleteProperty(window, "skynetDesktop");
  }
});

const rowButton = (does: "add" | "clear", command: Parameters<typeof commandName>[0]) => {
  const label = formatMsg(`keybindings.${does}` as Key, { name: commandName(command) });
  const found = [...document.querySelectorAll("button")].find((b) => b.getAttribute("aria-label") === label);
  assert.ok(found, label);
  return found;
};
const escape = new KeyboardEvent("keydown", { key: "Escape", code: "Escape" });
const more = new KeyboardEvent("keydown", { key: ".", code: "Period", ctrlKey: true, altKey: true });

for (const both of [true, false])
  void test(`a second shortcut keeps Skynet's own default, ${both ? "and works too" : "also when it is not saved"}`, async () => {
    const host = await show();
    await open(host);
    await click(rowButton("add", "thread.stop"));
    if (!both) takes = 1;
    await press(".", "Period", { ctrlKey: true, altKey: true });
    assert.deepEqual(
      calls.map(({ args }) => args),
      [
        [{ command: "thread.stop", key: "esc", when: "!terminalFocus" }],
        ...(both ? [[{ command: "thread.stop", key: "mod+alt+.", when: "!terminalFocus" }]] : []),
      ],
    );
    assert.equal(commandOf(escape), "thread.stop");
    assert.equal(commandOf(more), both ? "thread.stop" : null);
    assert.equal(host.textContent!.includes(msg("keybindings.save_failed" as Key)), !both);
  });

void test("new keys after Clear work in the same places as Skynet's own default", async () => {
  const host = await show();
  await open(host);
  await click(rowButton("clear", "thread.stop"));
  assert.equal(calls[0]!.args[0]!.when, "false");
  await click(field("thread.stop", msg("keybindings.none" as Key)));
  await press(".", "Period", { ctrlKey: true, altKey: true });
  assert.equal(calls[1]!.args[0]!.when, "!terminalFocus");
});

void test("the keys that send are in the list, and the engine's own keys do not refuse each other", async () => {
  const name = (text: string) => ({ type: "identifier", name: text }) as const;
  const both = (left: string, right: string) => ({ type: "and", left: name(left), right: name(right) }) as const;
  saved = {
    broken: false,
    bindings: [
      { ...at("composer.sendAlternate", "mod+enter"), when: "composerFocus && turnRunning", condition: both("composerFocus", "turnRunning") },
      { ...at("composer.sendBackground", "mod+enter"), when: "composerFocus && draftThreadRoute", condition: both("composerFocus", "draftThreadRoute") },
      { ...at("thread.editQueuedMessage", "alt+arrowup"), when: "composerFocus", condition: name("composerFocus") },
      at("composer.sendAndNextThread", "mod+enter"),
    ],
  };
  const host = await show();
  await open(host);
  field("composer.sendAndNextThread", "Ctrl Alt Shift ↵");
  field("thread.editQueuedMessage", "Alt ↑");
  assert.equal(sameKeys(saved.bindings[0]!, saved.bindings[1]!), false);
  await click(field("composer.sendAlternate", "Ctrl ↵"));
  await press("j", "KeyJ", { ctrlKey: true, altKey: true });
  assert.equal(calls[0]!.args[0]!.command, "composer.sendAlternate");
  assert.equal(calls[0]!.args[0]!.when, "composerFocus && turnRunning");
});

void test("a failed save says so and keeps the saved keys", async () => {
  const host = await show();
  await open(host);
  await click(field("chat.new", "Ctrl N"));
  fails = true;
  await press("j", "KeyJ", { ctrlKey: true, altKey: true });
  assert.ok(host.textContent!.includes(msg("keybindings.save_failed" as Key)));
  field("chat.new", "Ctrl N");
});

void test("a failed first read shows a retry, and the fixed keys stay", async () => {
  fails = true;
  const host = await show();
  assert.ok(host.textContent!.includes(msg("keybindings.load_failed" as Key)));
  assert.equal(hasKeyRules(), false);
});

const conditionButton = (command: Parameters<typeof commandName>[0], keys: string) =>
  field(command, keys).parentElement!.querySelector<HTMLElement>("button[aria-haspopup]")!;
const type = async (value: string) => {
  const input = document.querySelector<HTMLInputElement>("form input")!;
  await React.act(async () => {
    Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
};
const submit = () => click(document.querySelector('form button[type="submit"]')!);
const problem = () => document.querySelector('form [role="alert"]')?.textContent;

void test("a choice changes where a shortcut works, and the keys stay", async () => {
  const host = await show();
  await open(host);
  await click(conditionButton("chat.new", "Ctrl N"));
  const no = [...document.querySelectorAll('form [role="radio"]')][2]!;
  await click(no);
  assert.equal(document.querySelector<HTMLInputElement>("form input")!.value, "!terminalFocus");
  await submit();
  assert.deepEqual(calls, [
    {
      method: "set",
      args: [
        { command: "chat.new", key: "ctrl+n", when: "!terminalFocus" },
        { command: "chat.new", key: "ctrl+n", when: "" },
      ],
    },
  ]);
  assert.equal(document.querySelector("form"), null);
});

void test("a condition as text: a wrong one, one that never works and a taken one are not saved", async () => {
  saved = { broken: false, bindings: [at("chat.new", "ctrl+n"), { ...at("sidebar.toggle", "ctrl+n"), condition: { type: "identifier", name: "terminalFocus" } }] };
  const host = await show();
  await open(host);
  await click(conditionButton("chat.new", "Ctrl N"));
  await type("isDesktop &&");
  await submit();
  assert.equal(problem(), msg("keybindings.when.wrong" as Key));
  await type("terminalFocus && editableFocus");
  assert.equal(problem(), undefined);
  await submit();
  assert.equal(problem(), msg("keybindings.when.never" as Key));
  await type("terminalFocus || editableFocus");
  await submit();
  assert.ok(problem());
  assert.equal(calls.length, 0);
  // A name that Skynet does not know is only a note, because the engine takes it.
  const help = () => document.querySelector("form p")!.textContent;
  const before = help();
  await type("editableFocus && !paletteOpen");
  assert.notEqual(help(), before);
  await submit();
  assert.equal(calls[0]!.args[0]!.when, "editableFocus && !paletteOpen");
});

void test("a change of the keys elsewhere works at once in this window", async () => {
  await show();
  const now = new KeyboardEvent("keydown", { key: "k", code: "KeyK", ctrlKey: true, altKey: true });
  assert.equal(commandOf(now), null);
  saved = { broken: false, bindings: [at("chat.new", "mod+alt+k", true)] };
  await React.act(async () => sendKeys());
  await settle();
  assert.equal(commandOf(now), "chat.new");
});

void test("an engine that runs again gives its keys without a new page", async () => {
  fails = true;
  await show();
  assert.equal(hasKeyRules(), false);
  fails = false;
  await React.act(async () => void window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT)));
  await settle();
  assert.equal(hasKeyRules(), true);
});

void test("the user's keys open the chat's window and editor, and a condition keeps the terminal's keys free", async () => {
  const opened: string[] = [];
  const nothing = () => {};
  function List() {
    useChatShortcuts(true, {
      ids: ["a", "b"],
      activeId: "a",
      onNew: () => opened.push("new"),
      onPick: nothing,
      onTogglePin: nothing,
      onMarkUnread: nothing,
      onPopOut: (id) => opened.push(`window ${id}`) > 0,
      onRegenerateTitle: (id) => opened.push(`title ${id}`),
      onOpenEditor: () => false,
    });
    return <div className="xterm" tabIndex={0} />;
  }
  const outside = { type: "not", node: { type: "identifier", name: "terminalFocus" } } as const;
  setKeyRules([
    { command: "thread.popout", key: "alt+p" },
    { command: "editor.openFavorite", key: "mod+o" },
    { command: "thread.regenerateTitle", key: "alt+t" },
    { command: "chat.new", key: "mod+n", condition: outside },
    { command: "terminal.new", key: "mod+n", condition: outside.node },
  ]);
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  unmount = async () => {
    setKeyRules(null);
    await React.act(async () => root.unmount());
    host.remove();
  };
  await React.act(async () => root.render(<List />));
  // A Hebrew layout gives another letter for the same key.
  assert.equal((await press(String.fromCharCode(0x5e4), "KeyP", { altKey: true })).defaultPrevented, true);
  assert.equal((await press("o", "KeyO", { ctrlKey: true })).defaultPrevented, false, "no editor");
  assert.equal((await press("t", "KeyT", { altKey: true })).defaultPrevented, true);
  await press("n", "KeyN", { ctrlKey: true });
  assert.deepEqual(opened, ["window a", "title a", "new"]);
  const inTerminal = new KeyboardEvent("keydown", {
    key: "n",
    code: "KeyN",
    ctrlKey: true,
    bubbles: true,
  });
  await React.act(async () => void host.querySelector(".xterm")!.dispatchEvent(inTerminal));
  assert.deepEqual(opened, ["window a", "title a", "new"], "the terminal has this key");
});

void test("F6 and Cmd+K follow the user's rules, and are fixed keys without rules", () => {
  const f6 = new KeyboardEvent("keydown", { key: "F6", code: "F6" });
  const back = new KeyboardEvent("keydown", { key: "F6", code: "F6", shiftKey: true });
  const search = new KeyboardEvent("keydown", { key: "k", code: "KeyK", ctrlKey: true });
  const f9 = new KeyboardEvent("keydown", { key: "F9", code: "F9" });
  try {
    setKeyRules([
      { command: "workspace.focusNext", key: "f6" },
      { command: "workspace.focusPrevious", key: "shift+f6" },
      { command: "commandPalette.toggle", key: "mod+k" },
    ]);
    assert.equal(commandOf(f6), "workspace.focusNext");
    assert.equal(commandOf(back), "workspace.focusPrevious");
    assert.equal(commandOf(search), "commandPalette.toggle");
    setKeyRules([{ command: "workspace.focusNext", key: "f9" }]);
    assert.equal(pressesCommand(f6, "workspace.focusNext", true), false, "the user moved the key");
    assert.equal(pressesCommand(f9, "workspace.focusNext", false), true);
  } finally {
    setKeyRules(null);
  }
  assert.equal(pressesCommand(f6, "workspace.focusNext", true), true);
});

void test("the send commands have a row with a name, and the user can change their keys", async () => {
  const is = (name: string) => ({ type: "identifier" as const, name });
  const composer = (place: string): Partial<KeyBinding> => ({
    when: `composerFocus && ${place}`,
    condition: { type: "and", left: is("composerFocus"), right: is(place) },
  });
  saved = {
    broken: false,
    bindings: [
      { ...at("composer.sendAlternate", "mod+enter"), ...composer("turnRunning") },
      { ...at("composer.sendBackground", "mod+enter"), ...composer("draftThreadRoute") },
    ],
  };
  const host = await show();
  await open(host);
  assert.ok(host.textContent!.includes(commandName("composer.sendAlternate")));
  await click(field("composer.sendBackground", "Ctrl ↵"));
  await press("j", "KeyJ", { ctrlKey: true, altKey: true });
  assert.deepEqual(calls.at(-1)!.args[0], {
    command: "composer.sendBackground",
    key: "mod+alt+j",
    when: "composerFocus && draftThreadRoute",
  });
});

/** Mount one part with these keys; the test ends with no rules and no part. */
async function part(node: React.ReactNode, rules: Parameters<typeof setKeyRules>[0]) {
  setKeyRules(rules);
  const host = document.body.appendChild(document.createElement("div"));
  const root = createRoot(host);
  unmount = async () => {
    setKeyRules(null);
    await React.act(async () => root.unmount());
    host.remove();
  };
  await React.act(async () => root.render(node));
  return host;
}

void test("each command that takes keys has its own name", () => {
  const names = KEY_COMMANDS.map((command) => commandName(command));
  assert.equal(new Set(names).size, names.length);
  assert.ok(names.every((name) => name && !name.startsWith("keybindings.")));
  // The engine has keys for these from the start.
  for (const command of ["theme.select", "themeEditor.toggle", "usage.limits"])
    assert.equal(isKeyCommand(command), true, command);
});

void test("the keys of a page reach the desktop app, without a key that another command takes there", () => {
  const inPage = { type: "identifier", name: "previewFocus" } as const;
  assert.deepEqual(
    pageKeys([
      { command: "preview.refresh", key: "mod+r", condition: inPage },
      { command: "preview.find", key: "mod+f", condition: inPage },
      { command: "preview.zoomIn", key: "mod+i", condition: { type: "not", node: inPage } },
      { command: "preview.toggle", key: "mod+shift+u" },
      { command: "commandPalette.toggle", key: "mod+f" },
    ]),
    [{ command: "preview.refresh", key: "mod+r" }],
  );
});

void test("a page, the model menu and the usage page have their own keys, and Shift with = is also plus", () => {
  const when = (name: string) => ({ type: "identifier", name }) as const;
  const host = document.body.appendChild(document.createElement("div"));
  const at = (key: string, code: string, shiftKey = false) => {
    const event = new KeyboardEvent("keydown", { key, code, ctrlKey: true, shiftKey, bubbles: true });
    host.firstElementChild!.dispatchEvent(event);
    return commandOf(event);
  };
  setKeyRules([
    { command: "preview.zoomIn", key: "mod++", condition: when("previewFocus") },
    { command: "modelPicker.jump.1", key: "mod+1", condition: when("modelPickerOpen") },
    { command: "usage.period.day", key: "mod+shift+1", condition: when("usagePageOpen") },
  ]);
  try {
    host.innerHTML = "<div data-browser-pane></div>";
    assert.equal(at("+", "Equal", true), "preview.zoomIn");
    assert.equal(at("1", "Digit1"), null);
    host.innerHTML = '<div class="model-search-list"></div>';
    assert.equal(at("+", "Equal", true), null);
    assert.equal(at("1", "Digit1"), "modelPicker.jump.1");
    host.innerHTML = "<div data-usage-tokens></div>";
    assert.equal(at("!", "Digit1", true), "usage.period.day");
  } finally {
    setKeyRules(null);
    host.remove();
  }
});

void test("a command of a screen in a dialog works there, but not under a second dialog or in a field", async () => {
  let ran = 0;
  function Usage() {
    useCommandKey("usage.cost", () => void ran++, true, true);
    return (
      <div role="dialog" data-state="open">
        <input />
      </div>
    );
  }
  const host = await part(<Usage />, [{ command: "usage.cost", key: "c" }]);
  await press("c", "KeyC");
  assert.equal(ran, 1);
  const typed = new KeyboardEvent("keydown", { key: "c", code: "KeyC", bubbles: true, cancelable: true });
  host.querySelector("input")!.dispatchEvent(typed);
  assert.equal(typed.defaultPrevented, false);
  const second = document.body.appendChild(document.createElement("div"));
  second.setAttribute("role", "dialog");
  second.setAttribute("data-state", "open");
  await press("c", "KeyC");
  second.remove();
  assert.equal(ran, 1);
});

void test("a key cites the selected agent text, and stays free with no selection", async () => {
  const cited: string[] = [];
  function Chat() {
    const marker = React.useRef<HTMLSpanElement>(null);
    return (
      <div>
        <span ref={marker} />
        <div className="md-root">{"One two"}</div>
        <SelectionCite marker={marker} onCite={(text) => cited.push(text)} />
      </div>
    );
  }
  Object.assign(dom.window.Range.prototype, {
    getBoundingClientRect: () => ({ top: 50, bottom: 60, left: 0, width: 10 }),
  });
  const host = await part(<Chat />, [{ command: "chat.citeSelection", key: "mod+j" }]);
  assert.equal((await press("j", "KeyJ", { ctrlKey: true })).defaultPrevented, false);
  window.getSelection()!.selectAllChildren(host.querySelector(".md-root")!);
  document.dispatchEvent(new Event("keyup"));
  await settle();
  assert.equal((await press("j", "KeyJ", { ctrlKey: true })).defaultPrevented, true);
  assert.deepEqual(cited.map((text) => text.trim()), ["One two"]);
  assert.equal((await press("j", "KeyJ", { ctrlKey: true })).defaultPrevented, false);
});

void test("keys open the choice of the computer and take the next one", async () => {
  const picked: string[] = [];
  let reads = 0;
  const computer = {
    choices: [
      { key: "here", name: "Here" },
      { key: "far", name: "Far" },
    ],
    picked: "far",
    name: "Far",
    missing: [],
    pick: (key: string) => picked.push(key),
    reload: () => reads++,
  } as unknown as React.ComponentProps<typeof ComputerChip>["computer"];
  await part(<ComputerChip computer={computer} disabled={false} />, [
    { command: "composer.host", key: "alt+h" },
    { command: "composer.cycleHost", key: "alt+c" },
  ]);
  await press("c", "KeyC", { altKey: true });
  assert.deepEqual(picked, ["here"]);
  await press("h", "KeyH", { altKey: true });
  assert.equal(reads, 1);
  assert.equal(document.querySelectorAll('[role="menuitemradio"]').length, 2);
});

void test("the keys of the open chat copy its link, mark it as done, start beside it and undo one time", async () => {
  const did: string[] = [];
  let organised = true;
  const nothing = () => {};
  function List() {
    useChatShortcuts(true, {
      ids: ["a"],
      activeId: "a",
      onNew: () => did.push("new"),
      onPick: nothing,
      onTogglePin: nothing,
      onMarkUnread: nothing,
      onNewLocal: (id) => did.push(`local ${id}`) > 0,
      onCopyLink: (id) => did.push(`link ${id}`),
      onToggleDone: (id) => organised && did.push(`done ${id}`) > 0,
    });
    return null;
  }
  await part(<List />, [
    { command: "chat.newWithoutProject", key: "alt+n" },
    { command: "chat.newLocal", key: "alt+l" },
    { command: "thread.copyReference", key: "alt+c" },
    { command: "thread.settle", key: "alt+s" },
    { command: "thread.undo", key: "mod+z" },
  ]);
  for (const key of ["n", "l", "c", "s"])
    assert.equal((await press(key, `Key${key.toUpperCase()}`, { altKey: true })).defaultPrevented, true, key);
  assert.deepEqual(did, ["new", "local a", "link a", "done a"]);
  organised = false;
  assert.equal((await press("s", "KeyS", { altKey: true })).defaultPrevented, false);
  const undo = () => press("z", "KeyZ", { ctrlKey: true });
  assert.equal((await undo()).defaultPrevented, false, "nothing to undo");
  offerUndo(() => did.push("undo"));
  assert.equal((await undo()).defaultPrevented, true);
  assert.equal(did.at(-1), "undo");
  assert.equal((await undo()).defaultPrevented, false, "one time only");
});
