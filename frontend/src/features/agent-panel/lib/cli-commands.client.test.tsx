/*
 * Mounts the composer in jsdom with the commands of a CLI, and the hook that loads them.
 * cli-commands.render.test.ts spawns it through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { TextSelection } from "prosemirror-state";
import type { EditorView } from "prosemirror-view";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { SlashCommand } from "@/shared/ui/agent/slash-commands";
import { SteerQueue, midTurnOf } from "@/shared/ui/agent/steer-queue";
import { parseMarkdown, serializeMarkdown } from "@/shared/ui/agent/rich-markdown/markdown";
import { show } from "@/shared/ui/agent/__fixtures__/written";
import { cliCommands, type CliCommandRow } from "./cli-commands";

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
  HTMLTextAreaElement: dom.window.HTMLTextAreaElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  KeyboardEvent: dom.window.KeyboardEvent,
  MouseEvent: dom.window.MouseEvent,
  // The media tiles and the viewer need these.
  MutationObserver: dom.window.MutationObserver,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
// The provider logos' package reads these when a model tag loads it.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  DOMRect: dom.window.DOMRect,
  customElements: dom.window.customElements,
});
dom.window.HTMLElement.prototype.scrollIntoView = () => {};
// ProseMirror measures the caret; jsdom has no layout, so every box is empty.
const emptyRect = () => ({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });
for (const proto of [dom.window.Range.prototype, dom.window.Element.prototype] as never[]) {
  Object.assign(proto, { getClientRects: () => [], getBoundingClientRect: emptyRect });
}
dom.window.__APP_MESSAGES__ = buildActiveCatalog("en");

dom.window.__APP_ENV__ = { apiUrl: "http://api.test", localMode: true } as never;

const { createRoot } = await import("react-dom/client");
const { Composer } = await import("@/shared/ui/agent/composer");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");
const { UserPrefsProvider } = await import("@/features/settings/hooks/use-user-prefs");
const { useCliCommands, PROVIDERS_CHANGED_EVENT } = await import("@/features/local-runtime");
const { ToastContainer } = await import("react-toastify");

const realFetch = globalThis.fetch;
const mounted: Array<() => Promise<void>> = [];
afterEach(async () => {
  for (const unmount of mounted.splice(0)) await unmount();
  globalThis.fetch = realFetch;
});
after(() => dom.window.close());

const row = (name: string, more: Partial<CliCommandRow> = {}): CliCommandRow => ({
  name,
  description: "",
  hint: "",
  aliases: [],
  ...more,
});
const own: SlashCommand[] = [
  { name: "new", description: "New chat" },
  { name: "compact", description: "Compact the chat" },
];
const texts = {
  described: {},
  screens: { fast: "Model", usage: "Usage", mcp: "MCP" },
  instead: { permissions: "Use the menu.", attach: "Type @.", rewind: "Edit a message." },
  terminalOnly: (command: string) => `${command} works only in the terminal.`,
};
const claude = (rows: readonly CliCommandRow[]) =>
  cliCommands(own, "claude-code", "Claude Code", rows, texts);

async function render(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  mounted.push(async () => {
    await React.act(async () => root.unmount());
    container.remove();
  });
  return {
    container,
    rerender: (next: React.ReactNode) => React.act(async () => root.render(next)),
  };
}

async function compose(commands: readonly SlashCommand[], streaming = false) {
  const ran: string[] = [];
  const sent: string[] = [];
  const store = new SteerQueue();
  let shown = commands;
  let update = () => {};
  function Chat() {
    const [draft, setDraft] = React.useState("");
    const [, redraw] = React.useReducer((n: number) => n + 1, 0);
    update = redraw;
    return (
      <Composer
        value={draft}
        onChange={(text) => setDraft(text)}
        onSubmit={() => sent.push(draft)}
        streaming={streaming}
        midTurn={{
          ...midTurnOf(() => store, store.getSnapshot()),
          canSteer: true,
          steer: (m) => sent.push(`steer:${show(m)}`),
          queue: (m) => sent.push(`queue:${show(m)}`),
        }}
        slash={{ commands: shown, run: (c, arg) => ran.push(`${c.as ?? c.name}:${arg}`) }}
      />
    );
  }
  const { container } = await render(
    <LocaleProvider initialLocale="en">
      <UserPrefsProvider>
        <Chat />
        <ToastContainer />
      </UserPrefsProvider>
    </LocaleProvider>,
  );
  const editor = container.querySelector(".ProseMirror") as HTMLElement & { pmView: EditorView };
  await React.act(async () => editor.focus());
  return {
    ran,
    sent,
    value: () => serializeMarkdown(editor.pmView.state.doc),
    rows: () =>
      [...document.querySelectorAll('[role="option"]')].map((option) => option.textContent),
    replace: (next: readonly SlashCommand[]) =>
      React.act(async () => {
        shown = next;
        update();
      }),
    type: (text: string) =>
      React.act(async () => {
        const view = editor.pmView;
        const tr = view.state.tr.replaceWith(
          0,
          view.state.doc.content.size,
          parseMarkdown(text).content,
        );
        view.dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
      }),
    press: (key: string, ctrlKey = false) =>
      React.act(async () => {
        editor.dispatchEvent(
          new dom.window.KeyboardEvent("keydown", {
            key,
            ctrlKey,
            bubbles: true,
            cancelable: true,
          }),
        );
      }),
    pick: (index: number) =>
      React.act(async () => {
        const option = document.querySelectorAll('[role="option"]')[index]!;
        for (const type of ["mousedown", "click"])
          option.dispatchEvent(
            new dom.window.MouseEvent(type, { bubbles: true, cancelable: true }),
          );
      }),
  };
}

void test("the menu shows the CLI's commands under its name, with the hint, as left-to-right text", async () => {
  const chat = await compose(
    claude([row("deploy", { description: "<b>Ship it</b>", hint: "[target]" })]),
  );
  await chat.type("/dep");
  assert.deepEqual(chat.rows(), ["/deploy[target]<b>Ship it</b>"]);
  const list = document.querySelector('[role="listbox"]')!;
  assert.match(list.textContent!, /Claude Code/);
  assert.equal(list.querySelector("b"), null);
  assert.deepEqual(
    [...list.querySelectorAll('[role="option"] bdi')].map((b) => b.getAttribute("dir")),
    ["ltr", "ltr", "auto"],
  );
});

void test("one Enter sends a CLI command typed to its end, and a pick waits for its arguments", async () => {
  const chat = await compose(claude([row("deploy")]));
  await chat.type("/deploy");
  await chat.press("Enter");
  assert.deepEqual(chat.sent, ["/deploy"]);
  await chat.type("/dep");
  await chat.press("Enter");
  assert.deepEqual(chat.sent, ["/deploy"]);
  assert.equal(chat.value().trimEnd(), "/deploy");
  await chat.type("/deploy prod");
  await chat.press("Enter");
  assert.deepEqual([chat.sent.at(-1), chat.ran], ["/deploy prod", []]);
});

void test("the pick decides between two commands with one name; typed text runs this app's", async () => {
  const chat = await compose(claude([row("compact", { description: "Claude's" })]));
  await chat.type("/compact");
  assert.deepEqual(chat.rows(), ["/compactCompact the chat", "/compactClaude's"]);
  await chat.pick(1);
  await chat.press("Enter");
  assert.deepEqual([chat.sent.map((s) => s.trim()), chat.ran], [["/compact"], []]);
  await chat.type("");
  await chat.type("/compact");
  await chat.press("Enter");
  assert.deepEqual([chat.sent.length, chat.ran], [1, ["compact:"]]);
});

void test("a command of the CLI's terminal says so and stays in the box", async () => {
  const chat = await compose(claude([]));
  await chat.type("/vo");
  assert.deepEqual(chat.rows(), []);
  await chat.type("/voice on");
  await chat.press("Enter");
  assert.deepEqual([chat.sent, chat.ran, chat.value()], [[], [], "/voice on"]);
  assert.match(document.body.textContent!, /voice works only in the terminal/);
});

void test("a CLI's command waits for the end of a running turn", async () => {
  const chat = await compose(claude([row("deploy")]), true);
  // Ctrl+Enter steers a message, but not a command.
  await chat.type("hello");
  await chat.press("Enter", true);
  await chat.type("/deploy prod");
  await chat.press("Enter", true);
  assert.deepEqual(chat.sent, ["steer:hello", "queue:/deploy prod"]);
});

void test("an open menu takes the list of the new version", async () => {
  const chat = await compose(claude([row("alpha"), row("beta")]));
  await chat.type("/");
  const names = () => chat.rows().filter((r) => /alpha|beta|gamma/.test(r!));
  assert.deepEqual(names(), ["/alpha", "/beta"]);
  await chat.replace(claude([row("beta"), row("gamma")]));
  assert.deepEqual(names(), ["/beta", "/gamma"]);
});

/** Answers each load with the next step of `answers`; a string is one command, null a failure. */
function backend(answers: Array<string | null | Promise<string>>) {
  const asked: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input instanceof Request ? input.url : input), "http://api.test");
    if (url.pathname !== "/local/host-cli/commands") return new Response("{}", { status: 404 });
    asked.push(url.search);
    const name = await answers.shift();
    if (name == null) return new Response("{}", { status: 422 });
    return Response.json({ label: "Kiro", commands: [row(name)] });
  }) as typeof fetch;
  return asked;
}
let seen: string | null = null;
function Commands({ provider = "kiro", account = "first", turn = 0 }) {
  const list = useCliCommands(provider, account, "/repo", turn);
  seen = list && list.commands.map((c) => c.name).join();
  return null;
}
const settle = () => React.act(async () => new Promise((done) => setTimeout(done, 20)));
const event = async (name: string) => {
  window.dispatchEvent(new dom.window.Event(name));
  await settle();
};

void test("the list loads again after a CLI update, a focus and a turn, and a failure keeps it", async () => {
  const asked = backend(["one", "two", null, "three", "four"]);
  const { rerender } = await render(<Commands />);
  await settle();
  assert.equal(seen, "one");
  await event(PROVIDERS_CHANGED_EVENT);
  assert.equal(seen, "two");
  await event("focus");
  assert.equal(seen, "two");
  await event("focus");
  assert.equal(seen, "three");
  await rerender(<Commands turn={1} />);
  await settle();
  assert.equal(seen, "four");
  assert.equal(asked[0], "?provider=kiro&account=first&folder=%2Frepo");
});

void test("a late answer from before the update does not replace the new list", async () => {
  let late = (_name: string) => {};
  backend([new Promise<string>((done) => (late = done)), "new"]);
  await render(<Commands />);
  await event(PROVIDERS_CHANGED_EVENT);
  late("old");
  await settle();
  assert.equal(seen, "new");
});

void test("another CLI or account never shows the list of the one before", async () => {
  backend(["one", null, null]);
  const { rerender } = await render(<Commands />);
  await settle();
  await rerender(<Commands provider="copilot" />);
  await settle();
  assert.equal(seen, null);
  await rerender(<Commands account="work" />);
  await settle();
  assert.equal(seen, null);
});
