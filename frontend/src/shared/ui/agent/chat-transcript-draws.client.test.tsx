/*
 * Which turns of a chat draw again, and that a turn that does not draw still acts on the newest
 * chat. chat-transcript-draws.render.test.ts runs this file through jiti inside `npm run test:unit`.
 */
import assert from "node:assert/strict";
import { after, afterEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

import { buildActiveCatalog } from "@/shared/lib/messages.server";

import { drawnProps, drawnSince } from "./__fixtures__/drawn";
import { asWritten } from "./model-parts";
import type { AgentMessage, AgentToolCall } from "./types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
const copied: string[] = [];
Object.defineProperty(dom.window.navigator, "clipboard", {
  value: { writeText: async (text: string) => void copied.push(text) },
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  SVGElement: dom.window.SVGElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  MouseEvent: dom.window.MouseEvent,
  MutationObserver: dom.window.MutationObserver,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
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
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");

const { createRoot } = await import("react-dom/client");
await import("./message-markdown");
const { ChatTranscript } = await import("./chat-transcript");
const { ToolNamesContext } = await import("./tool-names");
const { setDevicePrefs } = await import("@/shared/lib/device-prefs");
const { LocaleProvider } = await import("@/shared/providers/locale-provider");

type Props = React.ComponentProps<typeof ChatTranscript>;

const open = new Set<() => Promise<void>>();
afterEach(async () => {
  for (const unmount of open) await unmount();
});
after(() => dom.window.close());

const call = (id: string, status: AgentToolCall["status"] = "done"): AgentToolCall => ({
  id,
  tool: "Bash",
  reason: "",
  status,
  startedAt: 0,
  endedAt: status === "running" ? null : 1,
  payload: {},
});
const user = (content: string, more: Partial<AgentMessage> = {}): AgentMessage => ({
  role: "user",
  content,
  ...more,
});
const reply = (content: string, more: Partial<AgentMessage> = {}): AgentMessage => ({
  role: "assistant",
  content,
  ...more,
});
const CHAT = [user("one"), reply("first", { toolCalls: [call("c1")] }), user("two"), reply("second")];

const renderToolCall: Props["renderToolCall"] = (c) => (
  <span data-call={c.id}>{`${c.id} ${c.status}`}</span>
);
const isStepCall = () => false;
const flush = () => React.act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));

/** Mount a transcript whose host passes new inline handlers and a new trailing slot each time. */
async function mount(first: Partial<Props> = {}) {
  let props: Partial<Props> = { messages: CHAT, streaming: false, ...first };
  let count = 0;
  /** What the turns called, with the number of the host's render that the handler came from. */
  const log: unknown[][] = [];
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const unmount = async () => {
    open.delete(unmount);
    await React.act(async () => root.unmount());
    container.remove();
  };
  open.add(unmount);
  const render = async (next: Partial<Props> = {}) => {
    props = { ...props, ...next };
    const nth = ++count;
    await React.act(async () =>
      root.render(
        <LocaleProvider initialLocale="en">
          <ChatTranscript
            messages={CHAT}
            streaming={false}
            animatePairs
            renderToolCall={renderToolCall}
            isStepCall={isStepCall}
            editAndResend={(index, content, tags) =>
              void log.push(["edit", nth, index, asWritten(content).text, tags])
            }
            onRewind={(index) => void log.push(["rewind", nth, index])}
            onFork={(index) => void log.push(["fork", nth, index])}
            trailing={<p>{`trailing ${nth}`}</p>}
            {...props}
          />
        </LocaleProvider>,
      ),
    );
    await flush();
  };
  await render();
  const turns = () => [...container.querySelectorAll("[data-user-message]")];
  /** The turns that draw at least one element again while `act` runs. */
  const drawn = async (act: () => Promise<unknown>) => {
    const before = turns().map(drawnProps);
    await act();
    return turns().flatMap((turn, i) =>
      drawnSince(turn, before[i] ?? new Map()).length ? [i] : [],
    );
  };
  const press = async (turn: number, label: string, nth = 0) => {
    const button = turns()[turn]!.querySelectorAll<HTMLElement>(`[aria-label="${label}"]`)[nth];
    assert.ok(button, `turn ${turn} shows ${label}`);
    await React.act(async () => button.click());
  };
  const text = () => container.textContent ?? "";
  return { render, turns, drawn, press, text, log, container };
}

void test("a render of the host draws no turn, only the trailing slot", async () => {
  const chat = await mount();
  assert.deepEqual(await chat.drawn(() => chat.render()), []);
  assert.match(chat.text(), /trailing 2/);
});

void test("a reply chunk draws only the turn that streams", async () => {
  const live = (content: string) => [...CHAT, user("three"), reply(content)];
  const chat = await mount({ messages: live("Hel"), streaming: true });
  assert.deepEqual(await chat.drawn(() => chat.render({ messages: live("Hello") })), [2]);
  assert.match(chat.turns()[2]!.textContent ?? "", /Hello/);
});

void test("a chunk draws no turn with a hidden follow-up or a compaction", async () => {
  const compaction = {
    summary: "s",
    keptTurns: 1,
    summarizedTurns: 1,
    reason: "manual",
  } as unknown as AgentMessage["compaction"];
  const live = (content: string) => [
    user("one"),
    reply("first"),
    user("go on", { hidden: true }),
    reply("second", { compaction }),
    user("three"),
    reply(content),
  ];
  const renderCompaction = () => <hr />;
  const chat = await mount({ messages: live("a"), streaming: true, renderCompaction });
  assert.equal(chat.turns().length, 2);
  assert.ok(chat.container.querySelector("hr"));
  assert.deepEqual(
    await chat.drawn(() => chat.render({ messages: live("a b"), renderCompaction })),
    [1],
  );
});

void test("a finished turn that did not draw again calls the newest handlers", async () => {
  const chat = await mount();
  assert.deepEqual(await chat.drawn(() => chat.render()), []);
  await chat.press(0, "Edit from here");
  await chat.press(0, "Fork from this response", 0);
  await chat.press(1, "Try again");
  assert.deepEqual(chat.log, [
    ["rewind", 2, 0],
    ["fork", 2, 1],
    ["edit", 2, 2, "two", undefined],
  ]);
});

void test("copy and regenerate use the text of an edited chat, not the one drawn first", async () => {
  const chat = await mount();
  const tags = [{ value: "m", label: "M" }];
  await chat.render({
    messages: [CHAT[0]!, CHAT[1]!, user("two again", { modelTags: tags }), reply("new answer")],
  });
  await chat.press(1, "Copy", 1);
  await chat.press(1, "Try again");
  assert.deepEqual(copied.splice(0), ["new answer"]);
  assert.deepEqual(chat.log, [["edit", 2, 2, "two again", tags]]);
});

void test("the buttons go while a turn streams and come back when it ends or drops", async () => {
  const chat = await mount();
  const buttons = (label: string) =>
    chat.container.querySelectorAll(`[aria-label="${label}"]`).length;
  const working = { streaming: true, rewindDisabled: true };
  await chat.render({ messages: [...CHAT, user("three"), reply("par")], ...working });
  assert.deepEqual([buttons("Edit from here"), buttons("Try again")], [3, 2]);
  await chat.press(0, "Edit from here");
  await chat.press(0, "Try again");
  assert.deepEqual(chat.log, [], "a rewind and a regenerate wait for the turn");
  // The connection drops: the partial reply stays.
  await chat.render({ streaming: false, rewindDisabled: false });
  assert.deepEqual([buttons("Edit from here"), buttons("Try again")], [3, 3]);
  // The stream starts again, with the whole reply so far.
  await chat.render({ messages: [...CHAT, user("three"), reply("partial")], ...working });
  assert.match(chat.turns()[2]!.textContent ?? "", /partial/);
  assert.deepEqual([buttons("Edit from here"), buttons("Try again")], [3, 2]);
});

void test("a tool call's new status draws its own turn only", async () => {
  const live = (status: AgentToolCall["status"]) => [
    ...CHAT,
    user("three"),
    reply("", { toolCalls: [call("c9", status)] }),
  ];
  const chat = await mount({ messages: live("running"), streaming: true });
  assert.match(chat.text(), /c9 running/);
  assert.deepEqual(await chat.drawn(() => chat.render({ messages: live("done") })), [2]);
  assert.match(chat.text(), /c9 done/);
});

void test("a new render function draws the turns again, as for a call that waits for approval", async () => {
  const chat = await mount();
  await chat.render({ renderToolCall: (c) => <span>{`${c.id} waits`}</span> });
  assert.match(chat.turns()[0]!.textContent ?? "", /c1 waits/);
});

void test("only the last message is drawn as the last one", async () => {
  const renderBeforeAnswer: Props["renderBeforeAnswer"] = (_msg, last) => (last ? <i /> : null);
  const lastTurns = () => chat.turns().map((turn) => turn.querySelectorAll("i").length);
  const chat = await mount({ renderBeforeAnswer });
  assert.deepEqual(lastTurns(), [0, 1]);
  await chat.render({ messages: [...CHAT, user("three")] });
  assert.deepEqual(lastTurns(), [0, 0, 0]);
  await chat.render({ messages: [...CHAT, user("three"), reply("third")] });
  assert.deepEqual(lastTurns(), [0, 0, 1]);
});

void test("another chat of the same length shows its own messages", async () => {
  const chat = await mount();
  const other = [user("uno"), reply("primero"), user("dos"), reply("segundo")];
  await chat.render({ messages: other });
  assert.match(chat.text(), /uno.*primero.*dos.*segundo/s);
  assert.doesNotMatch(chat.text(), /one|first|two|second/);
  await chat.press(0, "Try again");
  assert.deepEqual(chat.log, [["edit", 2, 0, "uno", undefined]]);
});

void test("the names of tools reach the turns that do not draw again", async () => {
  function Name() {
    const lookup = React.useContext(ToolNamesContext);
    return <b>{lookup ? "named" : "plain"}</b>;
  }
  const renderBeforeAnswer = () => <Name />;
  const chat = await mount({ renderBeforeAnswer });
  assert.equal(chat.turns()[0]!.querySelector("b")!.textContent, "plain");
  await chat.render({ toolNames: () => null });
  assert.equal(chat.turns()[0]!.querySelector("b")!.textContent, "named");
});

void test("the minute clock moves a turn's time on with no render of the host", async () => {
  const start = Date.parse("2026-12-06T10:00:00Z");
  mock.timers.enable({ apis: ["Date", "setInterval"], now: start });
  try {
    const chat = await mount({
      messages: [
        user("one", { createdAt: start }),
        reply("first", { createdAt: start }),
      ],
    });
    assert.equal(chat.container.querySelector('[role="separator"]'), null);
    // An hour later the first message opens with its time.
    await React.act(async () => mock.timers.tick(61 * 60_000));
    assert.ok(chat.container.querySelector('[role="separator"]'));
  } finally {
    mock.timers.reset();
  }
});

void test("background updates fold only with the switch on, and each turn's files stay", async () => {
  const notices: AgentMessage["notices"] = [
    { level: "info", kind: "notification", message: "Checks", retryInS: null, wake: true },
  ];
  const chat = await mount({
    messages: [
      user("Ship it"),
      reply("Launched the checks."),
      reply("Checks still run.", { notices }),
      reply("All merged.", { notices }),
    ],
    renderAfterContent: (message) => <i data-files="">{`files of ${message.content}`}</i>,
  });
  const blocks = () => chat.container.querySelectorAll("[data-agent-reply]").length;
  const files = () => chat.container.querySelectorAll("[data-files]").length;
  assert.equal(blocks(), 3);
  await React.act(async () => setDevicePrefs({ foldBackgroundUpdates: true }));
  await flush();
  assert.equal(blocks(), 1);
  assert.equal(files(), 3);
  const words = chat.text().replace(/files of [^.]*\./g, "");
  assert.match(words, /Launched the checks\./);
  assert.match(words, /All merged\./);
  assert.doesNotMatch(words, /Checks still run\./);
  // The work duration opens them again.
  const row = chat.container.querySelector<HTMLElement>("button[aria-expanded=false]");
  assert.ok(row);
  await React.act(async () => row.click());
  await flush();
  assert.match(chat.text().replace(/files of [^.]*\./g, ""), /Checks still run\./);
  await React.act(async () => setDevicePrefs({ foldBackgroundUpdates: false }));
});
