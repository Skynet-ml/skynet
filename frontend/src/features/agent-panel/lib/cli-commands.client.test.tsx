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
import { attachedFile, joinPastes } from "@/shared/ui/agent/pasted-text";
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
const { useCliCommands, useLocalAgentMenuModels, PROVIDERS_CHANGED_EVENT } = await import(
  "@/features/local-runtime"
);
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
  screens: {
    fast: "Model",
    usage: "Usage",
    mcp: "MCP",
    plan: "Plan mode",
    changes: "Changes",
    background: "Background tasks",
    terminal: "Terminal",
    theme: "Theme",
    sound: "Sound",
    providers: "Providers",
    voice: "Dictate",
    folder: "Folder",
    hooks: "Hooks",
    stop_terminals: "Stop",
    delete: "Delete",
  },
  instead: { permissions: "Use the menu.", attach: "Type @.", rewind: "Edit a message." },
  terminalOnly: (command: string) => `${command} works only in the terminal.`,
  noControl: (command: string) => `${command} has no control here.`,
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
  const rest: string[] = [];
  let shown = commands;
  let chat = "a";
  let put = (_text: string) => {};
  let update = () => {};
  function Chat() {
    const [draft, setDraft] = React.useState("");
    const [, redraw] = React.useReducer((n: number) => n + 1, 0);
    update = redraw;
    put = setDraft;
    return (
      <Composer
        value={draft}
        chatKey={chat}
        onChange={(text) => setDraft(text)}
        onSubmit={() => sent.push(draft)}
        streaming={streaming}
        midTurn={{
          ...midTurnOf(() => store, store.getSnapshot()),
          canSteer: true,
          steer: (m) => sent.push(`steer:${show(m)}`),
          queue: (m) => sent.push(`queue:${show(m)}`),
        }}
        slash={{
          commands: shown,
          run: (c, arg, _menu, typed) => {
            ran.push(`${c.as ?? c.name}:${arg}`);
            rest.push(typed.text);
          },
        }}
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
  // A chat change mounts a new editor.
  const box = () => container.querySelector(".ProseMirror") as HTMLElement & { pmView: EditorView };
  await React.act(async () => box().focus());
  return {
    ran,
    sent,
    rest,
    /** A draft with a card, which the editor does not hold. */
    put: (text: string) => React.act(async () => put(text)),
    open: (key: string, draft: string) =>
      React.act(async () => {
        chat = key;
        put(draft);
        update();
      }),
    value: () => serializeMarkdown(box().pmView.state.doc),
    rows: () =>
      [...document.querySelectorAll('[role="option"]')].map((option) => option.textContent),
    /** The name of the row that shows the highlight. */
    lit: () =>
      document.querySelector('[role="option"][aria-selected="true"] bdi')?.textContent ?? null,
    hover: (index: number) =>
      React.act(async () => {
        const move = new dom.window.MouseEvent("mousemove", { bubbles: true });
        document.querySelectorAll('[role="option"]')[index]!.dispatchEvent(move);
      }),
    replace: (next: readonly SlashCommand[]) =>
      React.act(async () => {
        shown = next;
        update();
      }),
    type: (text: string) =>
      React.act(async () => {
        const view = box().pmView;
        const tr = view.state.tr.replaceWith(
          0,
          view.state.doc.content.size,
          parseMarkdown(text).content,
        );
        view.dispatch(tr.setSelection(TextSelection.atEnd(tr.doc)));
      }),
    press: (key: string, ctrlKey = false) =>
      React.act(async () => {
        box().dispatchEvent(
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
  await chat.type("/sandb");
  assert.deepEqual(chat.rows(), []);
  await chat.type("/sandbox on");
  await chat.press("Enter");
  assert.deepEqual([chat.sent, chat.ran, chat.value()], [[], [], "/sandbox on"]);
  assert.match(document.body.textContent!, /sandbox works only in the terminal/);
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

const openCode = (...names: string[]) =>
  cliCommands(
    own,
    "opencode",
    "OpenCode",
    names.map((name) => row(name)),
    texts,
  );
type Chat = Awaited<ReturnType<typeof compose>>;
/** Moves the highlight down to a row. */
async function moveTo(chat: Chat, name: string) {
  for (let left = chat.rows().length; left && chat.lit() !== name; left -= 1)
    await chat.press("ArrowDown");
  assert.equal(chat.lit(), name);
}

for (const by of ["arrow keys", "mouse"])
  void test(`new rows keep the highlight that the ${by} put on a command`, async () => {
    const chat = await compose(openCode("init", "review", "goal"));
    await chat.type("/");
    if (by === "mouse") await chat.hover(chat.rows().findIndex((r) => r!.startsWith("/update")));
    else await moveTo(chat, "/update");
    await chat.replace(openCode("init", "review", "goal", "deploy", "canvas:draw", "rea:trace"));
    assert.equal(chat.lit(), "/update");
    await chat.press("Enter");
    assert.deepEqual([chat.ran, chat.sent], [["providers:"], []]);
  });

void test("new rows above the first row keep the highlight that the user sees", async () => {
  const chat = await compose(claude([row("deploy")]));
  await chat.type("/de");
  assert.equal(chat.lit(), "/deploy");
  await chat.replace(claude([row("debug:all"), row("deploy")]));
  assert.equal(chat.lit(), "/deploy");
  await chat.press("Enter");
  assert.equal(chat.value().trimEnd(), "/deploy");
});

void test("the highlight goes to the first row when its command is gone", async () => {
  const chat = await compose(claude([row("alpha"), row("beta"), row("gamma")]));
  await chat.type("/");
  await moveTo(chat, "/beta");
  await chat.replace(claude([row("alpha"), row("gamma")]));
  assert.equal(chat.lit(), "/new");
  // The same name of another CLI is another command.
  await chat.replace(claude([row("alpha"), row("gamma")]));
  await moveTo(chat, "/gamma");
  await chat.replace(openCode("alpha", "gamma"));
  assert.equal(chat.lit(), "/new");
});

void test("new rows keep the highlight on the CLI's command of two with one name", async () => {
  const chat = await compose(claude([row("compact")]));
  await chat.type("/compact");
  await chat.press("ArrowDown");
  await chat.replace(claude([row("compact:all"), row("compact")]));
  await chat.press("Enter");
  await chat.press("Enter");
  assert.deepEqual([chat.sent.map((s) => s.trim()), chat.ran], [["/compact"], []]);
});

void test("typed text keeps a moved highlight, but a whole name and a new menu start at the top", async () => {
  const chat = await compose(claude([row("build"), row("build-all"), row("bump")]));
  await chat.type("/");
  await moveTo(chat, "/build-all");
  await chat.type("/b");
  assert.equal(chat.lit(), "/build-all");
  await chat.type("/build");
  assert.equal(chat.lit(), "/build");
  await chat.type("/b");
  await moveTo(chat, "/bump");
  await chat.type("");
  await chat.type("/b");
  assert.equal(chat.lit(), "/build");
});

void test("a whole name takes the highlight when its row comes late, unless the user moved it", async () => {
  const before = claude([row("init"), row("deploy-all"), row("deploy-one")]);
  const late = claude([row("init"), row("deploy-all"), row("deploy-one"), row("deploy")]);
  const chat = await compose(before);
  await chat.type("/deploy");
  assert.equal(chat.lit(), "/deploy-all");
  await chat.replace(late);
  assert.equal(chat.lit(), "/deploy");
  await chat.press("Enter");
  assert.equal(chat.value().trimEnd(), "/deploy");
  await chat.replace(before);
  await chat.type("");
  await chat.type("/deploy");
  await moveTo(chat, "/deploy-one");
  await chat.replace(late);
  assert.equal(chat.lit(), "/deploy-one");
});

void test("a command typed by its alias takes the highlight", async () => {
  const chat = await compose(
    claude([row("cost-report"), row("reviewer"), row("restart", { aliases: ["re"] })]),
  );
  await chat.type("/re");
  assert.equal(chat.lit(), "/restart");
  await chat.type("/cost");
  await chat.press("Enter");
  assert.deepEqual([chat.ran, chat.sent], [["usage:"], []]);
});

void test("a highlight that the user did not move follows the best match of the typed text", async () => {
  const chat = await compose(claude([row("bump"), row("build"), row("build-all")]));
  await chat.type("/bu");
  assert.equal(chat.lit(), "/bump");
  await chat.type("/bui");
  assert.equal(chat.lit(), "/build");
  await chat.type("/bu");
  assert.equal(chat.lit(), "/bump");
});

void test("a pick of one chat does not change a typed command of the next chat", async () => {
  const chat = await compose(claude([row("compact")]));
  await chat.type("/compact");
  await chat.pick(1);
  await chat.open("b", "/compact");
  await chat.press("Enter");
  assert.deepEqual([chat.sent, chat.ran], [[], ["compact:"]]);
});

void test("a pick ends when the list no longer has the command", async () => {
  const chat = await compose(claude([row("compact")]));
  await chat.type("/compact");
  await chat.pick(1);
  await chat.replace(own);
  await chat.press("Enter");
  assert.deepEqual([chat.sent, chat.ran], [[], ["compact:"]]);
});

const withPaste = (text: string) =>
  joinPastes({ text, pastes: ["pasted ".repeat(200)], files: [] });
const notes = attachedFile("notes.txt", "notes");
const withFile = (text: string) => joinPastes({ text, pastes: [], files: [notes] });

for (const [kind, attach] of [
  ["a paste", withPaste],
  ["a file", withFile],
] as const) {
  void test(`with ${kind}, a command of this app or the terminal never goes to the CLI`, async () => {
    const chat = await compose(claude([row("deploy")]));
    for (const [text, notice] of [
      ["/clear", /Remove the pasted text and files to use .*\/clear/],
      ["/new", /Remove the pasted text and files to use .*\/new/],
      ["/theme dark", /Remove the pasted text and files to use .*\/theme/],
      ["/permissions", /Use the menu\./],
      ["/sandbox", /sandbox works only in the terminal/],
    ] as const) {
      await chat.put(attach(text));
      await chat.press("Enter");
      assert.deepEqual([chat.sent, chat.ran], [[], []], text);
      assert.equal(chat.value().trim(), text);
      assert.match(document.body.textContent!, notice);
    }
    // The CLI's own command and a message still take the card.
    await chat.put(attach("/deploy"));
    await chat.press("Enter");
    assert.deepEqual(chat.sent, [attach("/deploy")]);
  });

  void test(`/plan with ${kind} sends the text and the card without the command`, async () => {
    const chat = await compose(claude([]));
    await chat.put(attach("/plan look at this"));
    await chat.press("Enter");
    assert.deepEqual([chat.ran, chat.sent], [["plan:look at this"], [attach("look at this")]]);
  });
}

void test("/plan alone sends nothing, and with text it sends the text", async () => {
  const chat = await compose(claude([]));
  await chat.type("/plan");
  await chat.press("Enter");
  assert.deepEqual([chat.ran, chat.sent, chat.value().trim()], [["plan:"], [], ""]);
  await chat.type("/plan add a test");
  await chat.press("Enter");
  assert.deepEqual([chat.ran.at(-1), chat.sent], ["plan:add a test", ["add a test"]]);
});

void test("during a reply, the text after /plan waits in the queue", async () => {
  const chat = await compose(claude([]), true);
  await chat.type("/plan add a test");
  await chat.press("Enter", true);
  assert.deepEqual([chat.ran, chat.sent], [["plan:add a test"], ["queue:add a test"]]);
});

void test("/new and /clear with text both run this app's command and give it the text", async () => {
  const chat = await compose(claude([]));
  for (const name of ["new", "clear"]) {
    await chat.type(`/${name} an idea`);
    await chat.press("Enter");
  }
  assert.deepEqual([chat.sent, chat.ran], [[], ["new:an idea", "new:an idea"]]);
  assert.deepEqual(
    chat.rest.map((text) => text.trim()),
    ["an idea", "an idea"],
  );
});

void test("/voice does what the microphone button does", async () => {
  const chat = await compose(claude([]));
  const mic = document.querySelector<HTMLButtonElement>('[aria-label="Dictate"]');
  assert.ok(mic);
  let clicks = 0;
  mic.addEventListener("click", (e) => {
    clicks += 1;
    e.stopPropagation();
  });
  await chat.type("/voice");
  await chat.press("Enter");
  assert.deepEqual([clicks, chat.ran, chat.sent], [1, [], []]);
});

void test("a very long name does not push the description out of the row", async () => {
  const chat = await compose(claude([row("x".repeat(100), { description: "Long" })]));
  await chat.type("/xx");
  const name = document.querySelector('[role="option"] bdi')!.parentElement!;
  assert.match(name.className, /truncate/);
  assert.match(name.className, /max-w-/);
});

/** Answers each load with the next step of `answers`; a string is one command (with `+`, more can come), null a failure. */
function backend(answers: Array<string | null | Promise<string>>) {
  const asked: string[] = [];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const url = new URL(String(input instanceof Request ? input.url : input), "http://api.test");
    if (url.pathname !== "/local/host-cli/commands") return new Response("{}", { status: 404 });
    asked.push(url.search);
    const name = await answers.shift();
    if (name == null) return new Response("{}", { status: 422 });
    const more = name.endsWith("+");
    return Response.json({ label: "Kiro", commands: [row(name.replace("+", ""))], more });
  }) as typeof fetch;
  return asked;
}
let seen: string | null = null;
function Commands({ provider = "kiro", account = "first", turn = 0 }) {
  const list = useCliCommands(provider, account, "/repo", turn, undefined);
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

void test("a list that is not full loads again until it is, and not after the chat closed", async () => {
  const wait = () => React.act(async () => new Promise((done) => setTimeout(done, 1100)));
  const asked = backend(["one+", "two+", "three", "four+", "five"]);
  const { rerender } = await render(<Commands />);
  await settle();
  assert.equal(seen, "one");
  await wait();
  assert.equal(seen, "two");
  await wait();
  assert.equal(seen, "three");
  await wait();
  assert.equal(asked.length, 3);
  await rerender(<Commands turn={1} />);
  await settle();
  assert.equal(seen, "four");
  for (const unmount of mounted.splice(0)) await unmount();
  await wait();
  assert.equal(asked.length, 4);
});

void test("a failed poll does not end the polling of a list that is not full", async () => {
  const wait = (ms: number) => React.act(async () => new Promise((done) => setTimeout(done, ms)));
  const asked = backend(["one+", null, "two+", null, "three", "four"]);
  const { rerender } = await render(<Commands />);
  await settle();
  await wait(1100);
  assert.deepEqual([seen, asked.length], ["one", 2]);
  // Each failure doubles the delay, so a backend that is gone gets few requests.
  await wait(1100);
  assert.equal(asked.length, 2);
  await wait(1100);
  assert.equal(seen, "two");
  // The load of a new turn failed, and the list that shows is still not full.
  await rerender(<Commands turn={1} />);
  await settle();
  assert.deepEqual([seen, asked.length], ["two", 4]);
  await wait(2200);
  assert.equal(seen, "three");
  await wait(2200);
  assert.equal(asked.length, 5);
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

/** The commands with the chat's real model list, as the chat panel asks for them. */
function CommandsWithModels() {
  const { models } = useLocalAgentMenuModels("claude-code/opus", false);
  useCliCommands("claude-code", "first", null, false, models);
  return null;
}

void test("model lists that load again with the same models do not ask for the commands again", async () => {
  let asked = 0;
  let lists = 0;
  const models = ["opus"];
  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const { pathname } = new URL(String(input instanceof Request ? input.url : input), "http://api.test");
    if (pathname === "/local/host-cli/commands") {
      asked += 1;
      return Response.json({ label: "Claude Code", commands: [row("one")], more: false });
    }
    if (pathname !== "/local/host-cli/models") return new Response("{}", { status: 404 });
    lists += 1;
    return Response.json({
      models: models.map((name) => ({ value: `claude-code/${name}`, label: name, provider: "claude-code", reasoning_efforts: [] })),
    });
  }) as typeof fetch;
  await render(<CommandsWithModels />);
  await settle();
  const first = asked;
  assert.ok(first <= 2, `the first view asked ${first} times`);
  // Other screens that open the menu load the same models again.
  for (let i = 0; i < 3; i += 1) await render(<OtherMenu />);
  await settle();
  assert.equal(lists, 4);
  assert.equal(asked, first);
  // A new model of this CLI can come with new commands.
  models.push("sonnet");
  await render(<OtherMenu />);
  await settle();
  assert.equal(asked, first + 1);
  // One update is one request, although its model list goes away and comes back.
  await event(PROVIDERS_CHANGED_EVENT);
  assert.equal(asked, first + 2);
});

function OtherMenu() {
  useLocalAgentMenuModels(null, false);
  return null;
}
