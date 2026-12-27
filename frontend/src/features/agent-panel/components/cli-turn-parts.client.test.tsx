/*
 * Mounts the local CLI turn parts in jsdom.
 * cli-turn-parts.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import type { AgentMessage, AskAnswer } from "@/shared/ui/agent/types";

import type { UserInputRequestPayload } from "../lib/types";

// The question picker's imports reach a stylesheet that Node cannot load.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.endsWith(".css")) return { shortCircuit: true, url: "data:text/javascript," };
    return nextResolve(specifier, context);
  },
});

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  // The subagent model chip loads provider logos, which read these at import.
  customElements: dom.window.customElements,
  matchMedia: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent: () => true,
  }),
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  HTMLButtonElement: dom.window.HTMLButtonElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  MouseEvent: dom.window.MouseEvent,
  KeyboardEvent: dom.window.KeyboardEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: (cb: FrameRequestCallback) => setTimeout(() => cb(0), 0),
  cancelAnimationFrame: (id: number) => clearTimeout(id),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
(dom.window as unknown as { __APP_MESSAGES__: unknown }).__APP_MESSAGES__ =
  buildActiveCatalog("en");
(dom.window as unknown as { __APP_ENV__: unknown }).__APP_ENV__ = { apiUrl: "http://api.test", appVersion: "0", localMode: true };

const { createRoot } = await import("react-dom/client");
const parts = await import("./CliTurnParts");
const { cliAccountSignedIn } = await import("@/features/local-runtime");
const { UserInputCard } = await import("./UserInputCard");
const { ProposedPlanCard } = await import("./ProposedPlanCard");
const { ToolCallRow } = await import("./ToolCallRow");
const { SubagentDefaultsContext, subagentFallbacks, subagentTurnModels } = await import("@/shared/ui/agent/subagent-model");
const { publishSubagents } = await import("@/features/artifacts/tabs/subagents-tab");

after(() => dom.window.close());

async function mount(node: React.ReactNode) {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  await React.act(async () => root.render(node));
  return {
    container,
    unmount: () => React.act(async () => root.unmount()),
  };
}

const click = (el: Element | null | undefined) =>
  React.act(async () => {
    assert.ok(el, "the element exists");
    el.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));
  });

void test("a CLI turn shows its progress text and notices before the answer", async () => {
  const message: AgentMessage = {
    role: "assistant",
    content: "Done.",
    commentary: "Reading the tests first.",
    notices: [{ level: "warning", kind: "rate_limit", message: "Rate limited", retryInS: 4.2 }],
  };
  const view = await mount(<parts.CliTurnParts message={message} streaming />);
  const text = view.container.textContent ?? "";
  assert.match(text, /Reading the tests first\./);
  assert.match(text, /Rate limited/);
  assert.match(text, /Retrying in 5s/);
  assert.equal(
    view.container.querySelector("[data-kind=rate_limit] .font-medium")?.textContent,
    "Rate limited",
  );
  assert.equal(
    view.container.querySelector("[data-kind=rate_limit]")?.getAttribute("role"),
    "status",
  );
  await view.unmount();

  const empty = await mount(<parts.CliTurnParts message={{ role: "assistant", content: "Hi" }} />);
  assert.equal(empty.container.innerHTML, "");
  await empty.unmount();
});

void test("a turn with no CLI parts adds nothing before the answer", () => {
  const plain: AgentMessage = { role: "assistant", content: "Done" };
  assert.equal(parts.hasCliTurnParts(plain), false);
  assert.equal(parts.hasCliTurnParts({ ...plain, commentary: "  " }), false);
  assert.equal(parts.hasCliTurnParts({ ...plain, commentary: "Reading" }), true);
  // With narration, each part heads its steps in the history, so the block would repeat it.
  const narrated = { ...plain, commentary: "Reading", narration: [{ text: "Reading", toolsBefore: 0 }] };
  assert.equal(parts.hasCliTurnParts(narrated), false);
});

void test("a retry notice reads as recovered once the turn goes on, and drops its countdown", async () => {
  const retry = {
    level: "warning" as const,
    kind: "retry",
    message: "Reconnecting",
    retryInS: 3,
    at: 100,
  };
  const message: AgentMessage = { role: "assistant", content: "Done.", notices: [retry] };
  const live = await mount(<parts.CliTurnParts message={message} streaming />);
  assert.equal(
    live.container.querySelector("[data-kind=retry]")?.getAttribute("data-recovered"),
    null,
  );
  assert.match(live.container.textContent ?? "", /Retrying in 3s/);
  await live.unmount();
  const done = await mount(<parts.CliTurnParts message={message} />);
  const row = done.container.querySelector("[data-kind=retry]");
  assert.ok(row?.hasAttribute("data-recovered"), done.container.innerHTML);
  assert.match(row?.textContent ?? "", /Provider recovered/);
  assert.doesNotMatch(row?.textContent ?? "", /Retrying/);
  await done.unmount();
});

void test("a notice that code mode did not start reads in the user's language", async () => {
  const notice = { level: "warning" as const, kind: "code", message: "backend text", retryInS: null, at: 100 };
  const message: AgentMessage = { role: "assistant", content: "Done.", notices: [notice] };
  const { container, unmount } = await mount(<parts.CliTurnParts message={message} />);
  assert.match(container.textContent ?? "", /Code mode did not start/);
  assert.doesNotMatch(container.textContent ?? "", /backend text/);
  await unmount();
});

const limited: AgentMessage = {
  role: "assistant",
  content: "",
  notices: [
    {
      level: "warning",
      kind: "account_limit",
      message: "",
      retryInS: null,
      limit: {
        id: "",
        provider: "claude-code",
        account: { id: "first", name: "" },
        others: [
          { id: "a1", name: "" },
          { id: "a2", name: "" },
        ],
        resetsAt: 1_800_000_000_000,
      },
    },
  ],
};

/** Each account's sign-in state; an account with none answers 500. */
const signedIn: Record<string, boolean | null> = {};
let asked: string[] = [];
globalThis.fetch = async (input) => {
  const id = String(input).split("/").at(-2)!;
  asked.push(id);
  return id in signedIn ? new Response(JSON.stringify({ signed_in: signedIn[id] })) : new Response("{}", { status: 500 });
};
const flush = () =>
  React.act(async () => {
    for (let i = 0; i < 20; i++) await new Promise((resolve) => setImmediate(resolve));
  });
const rows = ["first", "a1", "a2"].map((id) => ({
  id,
  name: { first: "", a1: "work@example.com", a2: "x".repeat(64) }[id]!,
  disabled: false,
}));

void test("an account limit offers the choice and continues only on a click", async () => {
  Object.assign(signedIn, { a1: true, a2: null });
  const picks: string[] = [];
  const m = await mount(
    <parts.CliTurnParts
      message={limited}
      accounts={rows}
      onContinueWith={(limit, id) => picks.push(`${limit.provider}:${id}`)}
    />,
  );
  await flush();
  const labels = () => [...m.container.querySelectorAll("button")].map((b) => b.textContent);
  try {
    const text = m.container.textContent ?? "";
    assert.match(text, /^Account 1 reached its Claude Code usage limit\. Limit resets: /);
    assert.match(text, /starts a new session with the text of this chat/);
    assert.deepEqual(labels(), ["Wait", "Continue with Account 2 (work@example.com)", `Continue with Account 3 (${"x".repeat(64)})`]);
    assert.deepEqual(picks, []);
    await click(m.container.querySelectorAll("button")[1]);
    await flush();
    assert.deepEqual(picks, ["claude-code:a1"]);
    await click(m.container.querySelectorAll("button")[0]);
    assert.deepEqual(labels(), []);
    assert.match(m.container.textContent ?? "", /reached its Claude Code usage limit/);
    assert.deepEqual(picks, ["claude-code:a1"]);
  } finally {
    await m.unmount();
  }
});

void test("a limit notice shows the numbers and emails of the accounts that this computer knows now", async () => {
  Object.assign(signedIn, { a1: true, a2: true });
  const show = async (message: AgentMessage, accounts?: typeof rows) => {
    const m = await mount(<parts.CliTurnParts message={message} accounts={accounts} onContinueWith={() => {}} />);
    await flush();
    const text = m.container.querySelector("p")?.textContent ?? "";
    const labels = [...m.container.querySelectorAll("button")].map((b) => b.textContent);
    await m.unmount();
    return { text, labels };
  };
  const emails = ["home@example.com", "", ""];
  const known = await show(
    limited,
    rows.map((row, i) => ({ ...row, name: emails[i]! })),
  );
  assert.match(known.text, /^Account 1 \(home@example\.com\) reached its Claude Code usage limit/);
  assert.deepEqual(known.labels, ["Wait", "Continue with Account 2", "Continue with Account 3"]);
  // The account is gone, or the list did not load.
  assert.match((await show(limited)).text, /^This account reached its Claude Code usage limit/);
  // A notice that an older version stored still names its account.
  const [notice] = limited.notices!;
  const old = { ...notice!, limit: { ...notice!.limit!, account: { id: "gone", name: "Old name" } } };
  assert.match((await show({ ...limited, notices: [old] }, rows)).text, /^Old name reached its/);
});

void test("an account limit offers only the accounts that can take the chat now", async () => {
  const picks: string[] = [];
  const show = (accounts: typeof rows) =>
    mount(<parts.CliTurnParts message={limited} accounts={accounts} onContinueWith={(_, id) => picks.push(id)} />);
  const labels = (m: Awaited<ReturnType<typeof show>>) =>
    [...m.container.querySelectorAll("button")].map((b) => b.textContent);
  // Signed out, no answer, paused or removed: there is only "Wait", and no word about a switch.
  for (const [states, accounts] of [
    [{ a1: false }, rows],
    [{ a1: true, a2: true }, rows.map((row) => ({ ...row, disabled: true }))],
    [{ a1: true, a2: true }, rows.slice(0, 1)],
  ] as const) {
    for (const id of Object.keys(signedIn)) delete signedIn[id];
    Object.assign(signedIn, states);
    const m = await show([...accounts]);
    await flush();
    assert.deepEqual(labels(m), ["Wait"]);
    assert.doesNotMatch(m.container.textContent ?? "", /new session/);
    await m.unmount();
  }
  // Signed out between the offer and the click: the click asks again and does not continue.
  signedIn.a1 = true;
  const m = await show(rows.slice(0, 2));
  await flush();
  assert.deepEqual(labels(m), ["Wait", "Continue with Account 2 (work@example.com)"]);
  signedIn.a1 = false;
  asked = [];
  await click(m.container.querySelectorAll("button")[1]);
  await flush();
  // The click finds the change and tells every list, this card too, which asks one more time.
  assert.deepEqual(asked, ["a1", "a1"]);
  assert.deepEqual(picks, []);
  assert.deepEqual(labels(m), ["Wait"]);
  await m.unmount();
});

void test("the reset time reads well after its label in every language", async () => {
  const messages = dom.window as unknown as { __APP_MESSAGES__: unknown };
  for (const locale of ["en", "he", "de", "es", "fr", "it", "pt", "ru", "tr", "uk"] as const) {
    messages.__APP_MESSAGES__ = buildActiveCatalog(locale);
    const m = await mount(<parts.CliTurnParts message={limited} />);
    const text = m.container.textContent ?? "";
    // The time can start with a weekday, so a label comes before it and not a preposition.
    assert.match(text, /: [^:]*\d{1,2}[:.]\d{2}/, `${locale}: ${text}`);
    await m.unmount();
  }
  messages.__APP_MESSAGES__ = buildActiveCatalog("en");
});

void test("an earlier account limit keeps its text and offers nothing", async () => {
  const m = await mount(<parts.CliTurnParts message={limited} />);
  try {
    assert.match(m.container.textContent ?? "", /usage limit/);
    assert.equal(m.container.querySelectorAll("button").length, 0);
  } finally {
    await m.unmount();
  }
});

void test("a proposed plan shows as a card titled by its heading, folded when long", async () => {
  const plan = [
    "# Fix the parser",
    "",
    "## Summary",
    "",
    ...Array.from({ length: 30 }, (_, i) => `- Step ${i + 1}`),
  ].join("\n");
  const view = await mount(
    <ProposedPlanCard planMarkdown={plan}>
      <parts.RunPlanButton onRun={() => undefined} />
    </ProposedPlanCard>,
  );
  const card = view.container.querySelector("[data-testid=proposed-plan]");
  assert.ok(card, view.container.innerHTML);
  assert.equal(card.querySelector("h3")?.textContent, "Fix the parser");
  assert.ok(card.querySelector("button[aria-label='Plan actions']"));
  const toggle = [...card.querySelectorAll("button")].find((b) => b.textContent === "Expand plan");
  assert.ok(toggle, card.innerHTML);
  await click(toggle);
  assert.ok([...card.querySelectorAll("button")].some((b) => b.textContent === "Collapse plan"));
  assert.ok([...card.querySelectorAll("button")].some((b) => b.textContent === "Run this plan"));
  await view.unmount();
});

void test("a plan's headings sit three levels under the card, as in T3", async () => {
  const view = await mount(
    <ProposedPlanCard planMarkdown={"# Title\n\nIntro\n\n## Step one\n\nBody"} />,
  );
  let heading: Element | null = null;
  for (let i = 0; i < 100 && !heading; i += 1) {
    await React.act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    heading = view.container.querySelector("[data-testid=proposed-plan] h2");
  }
  assert.ok(heading, view.container.innerHTML);
  assert.equal(heading.getAttribute("aria-level"), "5");
  await view.unmount();
});

void test("a tool row shows its diff stat, and a running subagent shows its elapsed time and stop action", async () => {
  const diff = "@@ -1 +1,2 @@\n-old\n+new\n+more\n";
  const edit = await mount(
    <ToolCallRow
      call={{
        id: "e1",
        tool: "fileChange",
        reason: "",
        status: "done",
        startedAt: 0,
        endedAt: 1,
        payload: { kind: "file_change", changes: [{ path: "a.py", change: "modify", diff }] },
      }}
    />,
  );
  const stat = edit.container.querySelector("[role=group]");
  assert.equal(stat?.getAttribute("aria-label"), "2 additions, 1 deletions");
  assert.match(stat?.textContent ?? "", /\+2.*-1/);
  await edit.unmount();

  let stopped = 0;
  const child = (id: string, status: "running" | "done") => ({
    id,
    tool: "Bash",
    reason: "",
    status,
    startedAt: Date.now(),
    endedAt: null,
  });
  const sub = await mount(
    <ToolCallRow
      call={{
        id: "s1",
        tool: "Task",
        reason: "",
        status: "running",
        startedAt: Date.now() - 65_000,
        endedAt: null,
        payload: { kind: "subagent" },
      }}
      subagentCalls={[child("c1", "done"), child("c2", "running")]}
      onStop={() => {
        stopped += 1;
      }}
    />,
  );
  const text = sub.container.textContent ?? "";
  // The row shows no settled/total step count, as in the Subagents tab.
  assert.doesNotMatch(text, /1\/2/);
  assert.match(text, /1m 0[5-9]s/);
  await click(sub.container.querySelector("button"));
  const stop = [...sub.container.querySelectorAll("button")].find(
    (b) => b.textContent === "Stop subagent",
  );
  assert.ok(stop, sub.container.innerHTML);
  await click(stop);
  assert.equal(stopped, 1);
  await sub.unmount();
});

void test("a subagent call that names no model keeps its turn's model after a later pick", () => {
  const call = (id: string) => ({ id, tool: "Task", reason: "", status: "done" as const, startedAt: 0, endedAt: 1 });
  const messages: AgentMessage[] = [
    { role: "user", content: "a" },
    { role: "assistant", content: "", model: "claude-code/sonnet", toolCalls: [call("old")] },
    { role: "user", content: "b" },
    { role: "assistant", content: "", model: "claude-code/opus", toolCalls: [call("new")] },
    { role: "assistant", content: "", toolCalls: [call("unknown")] },
  ];
  const turnModels = subagentTurnModels(messages);
  const fallback = subagentFallbacks(turnModels, (id) => `name:${id}`);
  assert.deepEqual(fallback("old"), { modelId: "claude-code/sonnet", effort: null, name: "name:claude-code/sonnet" });
  assert.equal(fallback("new")?.modelId, "claude-code/opus");
  // A turn that recorded no model shows no guess.
  assert.equal(fallback("unknown"), undefined);
  // A streamed token changes no call or model, so the memo key stays equal.
  const streamed = messages.map((m, i) => (i === 4 ? { ...m, content: "more text" } : m));
  assert.equal(subagentTurnModels(streamed), turnModels);
});

void test("a subagent row that names no model shows its turn's model only inside that chat", async () => {
  const subagent = (
    <ToolCallRow
      call={{
        id: "s2",
        tool: "Task",
        reason: "",
        status: "done",
        startedAt: 0,
        endedAt: 1,
        payload: { kind: "subagent", arguments: { prompt: "Read the tests" } },
      }}
    />
  );
  const defaults = (id: string) =>
    id === "s2" ? { modelId: "claude-code/sonnet", effort: "high", name: "Sonnet 4.5" } : undefined;
  // Another chat's published defaults (docs, harden) do not reach this row.
  publishSubagents({
    items: [],
    formatElapsed: String,
    canStop: () => false,
    stop: () => {},
    stopAll: () => {},
    defaults,
  });
  const outside = await mount(subagent);
  assert.equal(outside.container.querySelector("[data-model]"), null, outside.container.innerHTML);
  assert.equal(outside.container.querySelector(".text-\\[0\\.6875rem\\]"), null, "no empty chip wrapper");
  await outside.unmount();
  publishSubagents(null);

  const inside = await mount(
    <SubagentDefaultsContext.Provider value={defaults}>{subagent}</SubagentDefaultsContext.Provider>,
  );
  const chip = inside.container.querySelector("[data-model]");
  assert.ok(chip, inside.container.innerHTML);
  // The name reads as the composer's model chip shows it, not the id's tail.
  assert.match(chip.textContent ?? "", /Sonnet 4\.5/);
  assert.doesNotMatch(chip.textContent ?? "", /sonnet/);
  await inside.unmount();
});

void test("a file change shows its path, its kind and its diff lines in color", async () => {
  const changes = parts.fileChangesOf({
    changes: [
      { path: "src/app.py", change: "modify", diff: "@@ -1 +1 @@\n-old\n+new\n" },
      { path: 3 },
      { path: "notes.md", change: "add", diff: "" },
      { path: "b.md", change: "copy", diff: "", oldPath: "notes.md" },
      { path: "c.md", change: "move", diff: "", oldPath: "b.md" },
    ],
  });
  assert.deepEqual(
    changes.map((c) => c.path),
    ["src/app.py", "notes.md", "b.md", "c.md"],
  );
  assert.deepEqual(parts.fileChangesOf({ changes: "x" }), []);
  // A stored change with missing fields reads as a modified file with no diff, so the chat still renders.
  assert.deepEqual(parts.fileChangesOf({ changes: [{ path: "old.py" }] }), [
    { path: "old.py", change: "modify", diff: "" },
  ]);
  const view = await mount(<parts.FileChangesList changes={changes} />);
  const text = view.container.textContent ?? "";
  assert.match(text, /Changed/);
  assert.match(text, /Added/);
  assert.match(text, /Copiednotes\.md → b\.md/);
  assert.match(text, /Movedb\.md → c\.md/);
  const lines = [...view.container.querySelectorAll("pre div")];
  assert.deepEqual(
    lines.map((l) => l.textContent),
    ["@@ -1 +1 @@", "-old", "+new"],
  );
  assert.match(lines[1]?.className ?? "", /text-red/);
  assert.match(lines[2]?.className ?? "", /text-emerald/);
  assert.equal(view.container.querySelectorAll("pre").length, 1);
  assert.equal(view.container.querySelector("pre")?.getAttribute("dir"), "ltr");
  await view.unmount();
});

void test("the plan button and goal line call back", async () => {
  let ran = 0;
  const view = await mount(
    <>
      <parts.RunPlanButton onRun={() => ran++} />
      <parts.GoalLine goal={{ objective: "Ship the parser", status: "active" }} working />
    </>,
  );
  const buttons = [...view.container.querySelectorAll("button")];
  await click(buttons.find((b) => b.textContent === "Run this plan"));
  assert.equal(ran, 1);
  assert.match(view.container.textContent ?? "", /Pursuing goalShip the parser/);
  await view.unmount();
  // As T3 Code, a goal that is not active says its status.
  const paused = await mount(<parts.GoalLine goal={{ objective: "Ship the parser", status: "paused" }} working />);
  assert.match(paused.container.textContent ?? "", /^Goal pausedShip the parser$/);
  await paused.unmount();
  // With no turn running, an active goal is only set.
  const idle = await mount(<parts.GoalLine goal={{ objective: "Ship the parser", status: "active" }} working={false} />);
  assert.match(idle.container.textContent ?? "", /^Goal setShip the parser$/);
  await idle.unmount();
});

const request: UserInputRequestPayload = {
  requestId: "q1",
  questions: [
    {
      id: "lang",
      question: "Which language?",
      header: "Language",
      options: [
        { label: "Python", description: "Fast to write" },
        { label: "Go", description: "" },
      ],
      multiSelect: false,
    },
    {
      id: "checks",
      question: "Which checks?",
      header: "Checks",
      options: [
        { label: "Lint", description: "" },
        { label: "Tests", description: "" },
      ],
      multiSelect: true,
    },
  ],
};

function InputHarness({ sent }: { sent: AskAnswer[][] }) {
  const [state, setState] = React.useState({
    answers: [
      { picks: [], other: "" },
      { picks: [], other: "" },
    ] as AskAnswer[],
    step: 0,
  });
  return (
    <UserInputCard
      request={request}
      answers={state.answers}
      step={state.step}
      onChange={(answers, step) => setState({ answers, step })}
      onSubmit={(a) => sent.push(a)}
    />
  );
}

const button = (root: Element, name: string) =>
  [...root.querySelectorAll("button")].find((b) => b.textContent?.includes(name));
const pause = (ms: number) => React.act(() => new Promise<void>((r) => setTimeout(r, ms)));

void test("a CLI question card shows each question in turn and sends every answer at once", async () => {
  const sent: AskAnswer[][] = [];
  const view = await mount(<InputHarness sent={sent} />);
  const text = () => view.container.textContent ?? "";
  assert.match(text(), /Language/);
  assert.match(text(), /Which language\?/);
  assert.match(text(), /Fast to write/);
  assert.equal(view.container.querySelector("[data-testid=user-input-count]")?.textContent, "1/2");
  assert.equal(button(view.container, "Next question")?.disabled, true);

  // A single-select pick moves to the next question by itself.
  await click(button(view.container, "Go"));
  assert.equal(button(view.container, "Go")?.getAttribute("aria-pressed"), "true");
  await pause(250);
  assert.match(text(), /Which checks\?/);
  assert.equal(view.container.querySelector("[data-testid=user-input-count]")?.textContent, "2/2");
  assert.deepEqual(sent, []);

  // Multi-select toggles; the card has no submit button for a mouse, and Enter sends the answers of both questions.
  await click(button(view.container, "Lint"));
  await click(button(view.container, "Tests"));
  await click(button(view.container, "Lint"));
  await pause(250);
  assert.deepEqual(sent, []);
  assert.match(button(view.container, "Submit")!.className, /(^|\s)hidden(\s|$)/);
  assert.equal(button(view.container, "Next question"), undefined);
  assert.match(text(), /Select all that apply, then press Enter/);
  await React.act(async () => {
    button(view.container, "Tests")!.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
    );
  });
  assert.deepEqual(sent, [
    [
      { picks: ["Go"], other: "" },
      { picks: ["Tests"], other: "" },
    ],
  ]);

  // Previous goes back with the earlier pick kept.
  await click(button(view.container, "Previous"));
  assert.match(text(), /Which language\?/);
  assert.equal(button(view.container, "Go")?.getAttribute("aria-pressed"), "true");
  await view.unmount();
});

void test("keyboard focus stays on the card's options when it moves to another question", async () => {
  const view = await mount(<InputHarness sent={[]} />);
  const go = button(view.container, "Go")!;
  go.focus();
  await click(go);
  await pause(250);
  assert.match(view.container.textContent ?? "", /Which checks\?/);
  assert.ok(document.activeElement === button(view.container, "Lint"), "the auto-advance focuses the first option");
  button(view.container, "Previous")!.focus();
  await click(button(view.container, "Previous"));
  assert.ok(document.activeElement === button(view.container, "Go"), "Previous focuses the picked option");
  await click(button(view.container, "Next question"));
  assert.ok(document.activeElement === button(view.container, "Lint"), "Next focuses the first option");
  await view.unmount();
});

void test("a CLI question card picks with digit keys and has no dismiss", async () => {
  const sent: AskAnswer[][] = [];
  const view = await mount(<InputHarness sent={sent} />);
  // A digit typed in a dialog over the chat is the dialog's key.
  const dialog = document.createElement("div");
  dialog.setAttribute("role", "dialog");
  document.body.append(dialog);
  await React.act(async () => {
    dialog.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "1", bubbles: true }));
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "false");
  dialog.remove();
  // In the app, a digit typed on a page button outside the chat is that page's key.
  view.container.setAttribute("data-agent-chat", "");
  const pageButton = document.createElement("button");
  document.body.append(pageButton);
  await React.act(async () => {
    pageButton.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "1", bubbles: true }));
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "false");
  pageButton.remove();
  // A digit typed anywhere in an approval card, as on its command box, is that card's key.
  const approval = document.createElement("div");
  approval.setAttribute("data-approval-card", "");
  const detail = document.createElement("pre");
  approval.append(detail);
  view.container.append(approval);
  await React.act(async () => {
    detail.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "1", bubbles: true }));
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "false");
  approval.remove();
  // Another text field of the chat, as an approval's decline note, keeps its Option+digit.
  const note = document.createElement("textarea");
  view.container.append(note);
  await React.act(async () => {
    note.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "¡", code: "Digit1", altKey: true, bubbles: true }),
    );
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "false");
  note.remove();
  // In the composer, Option+digit picks, unless on a Mac it types a character ("#").
  const composer = document.createElement("div");
  composer.setAttribute("data-agent-composer", "");
  const field = document.createElement("textarea");
  composer.append(field);
  view.container.append(composer);
  Object.defineProperty(dom.window.navigator, "platform", { configurable: true, value: "MacIntel" });
  const optionKey = (key: string) =>
    new dom.window.KeyboardEvent("keydown", { key, code: "Digit1", altKey: true, bubbles: true });
  await React.act(async () => {
    field.dispatchEvent(optionKey("#"));
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "false");
  // As T3 Code, Control+digit picks too on a Mac.
  await React.act(async () => {
    field.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "2", code: "Digit2", ctrlKey: true, bubbles: true }),
    );
  });
  assert.equal(button(view.container, "Go")?.getAttribute("aria-pressed"), "true");
  await React.act(async () => {
    field.dispatchEvent(optionKey("¡"));
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "true");
  composer.remove();
  await pause(250);
  await click(button(view.container, "Previous"));
  await React.act(async () => {
    document.body.dispatchEvent(
      new dom.window.KeyboardEvent("keydown", { key: "1", bubbles: true }),
    );
  });
  assert.equal(button(view.container, "Python")?.getAttribute("aria-pressed"), "true");
  await pause(250);
  assert.match(view.container.textContent ?? "", /Which checks\?/);
  // As T3 Code, a CLI's question has no dismiss: the CLI would take a dismiss as an empty answer.
  assert.equal(view.container.querySelectorAll("header button, section > div:first-child > button").length, 1);
  assert.deepEqual(sent, []);
  await view.unmount();
});

void test("digit picks on a multi-select question send with Enter while focus is on the page", async () => {
  const sent: AskAnswer[][] = [];
  const view = await mount(<InputHarness sent={sent} />);
  const press = (key: string, target: Element = document.body, init: KeyboardEventInit = {}) =>
    React.act(async () => {
      target.dispatchEvent(
        new dom.window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...init }),
      );
    });
  await press("2");
  await pause(250);
  assert.match(view.container.textContent ?? "", /Which checks\?/);
  // With nothing checked, a stray Enter on the page does not answer "none of these".
  await press("Enter");
  assert.deepEqual(sent, []);
  // The same on an option: Enter neither sends nor checks it, also as a held key.
  const lint = button(view.container, "Lint")!;
  for (const repeat of [false, true]) {
    const enter = new dom.window.KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
      repeat,
    });
    await React.act(async () => lint.dispatchEvent(enter));
    assert.ok(enter.defaultPrevented);
    assert.deepEqual(sent, []);
  }
  await press("1");
  assert.ok(document.activeElement === document.body);
  // Enter in a text field, on another button and as a held key keeps its own meaning.
  const field = document.createElement("textarea");
  view.container.append(field);
  await press("Enter", field);
  field.remove();
  await press("Enter", button(view.container, "Previous")!);
  await press("Enter", document.body, { repeat: true });
  assert.deepEqual(sent, []);
  await press("Enter");
  const answer = [
    { picks: ["Go"], other: "" },
    { picks: ["Lint"], other: "" },
  ];
  assert.deepEqual(sent, [answer]);
  // Enter on an option goes through the group's own handler, once.
  await press("Enter", button(view.container, "Lint")!);
  assert.deepEqual(sent, [answer, answer]);
  await view.unmount();
});

void test("a multi-select question has a send control for touch devices only", async () => {
  const sent: AskAnswer[][] = [];
  const view = await mount(<InputHarness sent={sent} />);
  assert.equal(button(view.container, "Submit answers"), undefined);
  await click(button(view.container, "Go"));
  await pause(250);
  await click(button(view.container, "Tests"));
  const send = button(view.container, "Submit answers");
  assert.ok(send);
  assert.match(send.className, /(^|\s)hidden(\s|$)/);
  assert.match(send.className, /\[@media\(hover:none\)_and_\(pointer:coarse\)\]:inline-flex/);
  // The hint names Enter only where there is a keyboard.
  const hint = (text: string) =>
    [...view.container.querySelectorAll("span")].find((span) => span.textContent === text);
  assert.match(hint("Select all that apply, then press Enter")!.className, /pointer:coarse\)\]:hidden/);
  assert.match(hint("Select all that apply")!.className, /^hidden .*pointer:coarse\)\]:inline$/);
  await click(send);
  assert.deepEqual(sent, [
    [
      { picks: ["Go"], other: "" },
      { picks: ["Tests"], other: "" },
    ],
  ]);
  await view.unmount();
});

const twoPicks: UserInputRequestPayload = {
  requestId: "q2",
  questions: [
    request.questions[0]!,
    { ...request.questions[0]!, id: "lang2", question: "Which second language?" },
  ],
};

void test("a pending auto-advance stops on Previous and on a composer answer", async () => {
  const sent: AskAnswer[][] = [];
  let answerFromComposer!: (other: string) => void;
  function Harness() {
    const blank = { picks: [], other: "" };
    const [state, setState] = React.useState({ answers: [blank, blank] as AskAnswer[], step: 0 });
    answerFromComposer = (other) =>
      setState((s) => ({
        ...s,
        answers: s.answers.map((a, i) => (i === s.step ? { picks: [], other } : a)),
      }));
    return (
      <UserInputCard
        request={twoPicks}
        answers={state.answers}
        step={state.step}
        onChange={(answers, step) => setState({ answers, step })}
        onSubmit={(a) => sent.push(a)}
        />
    );
  }
  const view = await mount(<Harness />);
  const text = () => view.container.textContent ?? "";

  // A composer answer during the wait keeps the card on its question.
  await click(button(view.container, "Python"));
  await React.act(async () => answerFromComposer("Rust"));
  await pause(250);
  assert.match(text(), /Which language\?/);
  assert.match(text(), /Rust/);

  // Previous during the wait does not submit the old answers.
  await click(button(view.container, "Next question"));
  assert.match(text(), /Which second language\?/);
  await click(button(view.container, "Go"));
  await click(button(view.container, "Previous"));
  await pause(250);
  assert.deepEqual(sent, []);
  assert.match(text(), /Which language\?/);
  await view.unmount();
});

void test("a CLI question card takes the page's direction, so a collapsed card keeps its RTL layout", async () => {
  const view = await mount(<InputHarness sent={[]} />);
  const card = view.container.querySelector("[data-testid=user-input-card]");
  assert.ok(card);
  // `dir="auto"` on the card would resolve to LTR when only "·" and "1/2" are left to read.
  assert.equal(card.hasAttribute("dir"), false);
  await view.unmount();
});

void test("a CLI question with no header or text is worded in the viewer's language", async () => {
  const view = await mount(
    <UserInputCard
      request={{ requestId: "r", questions: [{ id: "q", question: "", header: "", options: [], multiSelect: false }] }}
      answers={[{ picks: [], other: "" }]}
      step={0}
      onChange={() => {}}
      onSubmit={() => {}}
    />,
  );
  const text = view.container.textContent ?? "";
  assert.match(text, /The CLI asks/);
  assert.match(text, /Choose an answer/);
  await view.unmount();
});

void test("the limit card asks again after a change to the accounts", async () => {
  signedIn.a1 = false;
  const view = await mount(
    <parts.CliTurnParts message={limited} accounts={rows.slice(0, 2)} onContinueWith={() => {}} />,
  );
  await flush();
  assert.equal(view.container.querySelectorAll("button").length, 1);
  signedIn.a1 = true;
  await React.act(async () => window.dispatchEvent(new Event("skynet:cli-accounts-changed")));
  await flush();
  assert.equal(view.container.querySelectorAll("button").length, 2);
  await view.unmount();
});

void test("the limit card offers an account when another screen reads that it is signed in now", async () => {
  signedIn.a1 = false;
  const view = await mount(
    <parts.CliTurnParts message={limited} accounts={rows.slice(0, 2)} onContinueWith={() => {}} />,
  );
  await flush();
  assert.equal(view.container.querySelectorAll("button").length, 1);
  signedIn.a1 = true;
  // The account row in Settings reads the state with the same call.
  await React.act(async () => void (await cliAccountSignedIn("claude-code", "a1")));
  await flush();
  assert.equal(view.container.querySelectorAll("button").length, 2);
  await view.unmount();
});

void test("the limit card offers an account when another screen reads it after the card's own read failed", async () => {
  window.sessionStorage.clear();
  delete signedIn.a1;
  const view = await mount(
    <parts.CliTurnParts message={limited} accounts={rows.slice(0, 2)} onContinueWith={() => {}} />,
  );
  await flush();
  assert.equal(view.container.querySelectorAll("button").length, 1);
  signedIn.a1 = true;
  await React.act(async () => void (await cliAccountSignedIn("claude-code", "a1")));
  await flush();
  assert.equal(view.container.querySelectorAll("button").length, 2);
  await view.unmount();
});

/** The limited turn with an id on its limit. */
const limitedAs = (id: string): AgentMessage => {
  const [notice] = limited.notices!;
  return { ...limited, notices: [{ ...notice!, limit: { ...notice!.limit!, id } }] };
};

/** Mount the limit card of a chat at work, and record each account it continues with. */
const mountAtWork = async (message = limited) => {
  const picks: string[] = [];
  const m = await mount(
    <parts.CliTurnParts
      message={message}
      accounts={rows}
      live
      onContinueWith={(_, id) => picks.push(id)}
    />,
  );
  return { ...m, picks, buttons: () => [...m.container.querySelectorAll("button")].map((b) => b.textContent) };
};
const accountsChanged = async () => {
  await React.act(async () => window.dispatchEvent(new Event("skynet:cli-accounts-changed")));
  await flush();
};

void test("a chat at work moves one time to the first account in the order that can take it", async () => {
  Object.assign(signedIn, { a1: true, a2: true });
  const both = await mountAtWork();
  await flush();
  await accountsChanged();
  assert.deepEqual(both.picks, ["a1"]);
  assert.match(both.container.textContent ?? "", /Account 2 \(work@example\.com\)/);
  assert.deepEqual(both.buttons(), []);
  await both.unmount();

  signedIn.a1 = false;
  const second = await mountAtWork();
  await flush();
  assert.deepEqual(second.picks, ["a2"]);
  await second.unmount();
});

void test("a chat at work that no account can take keeps its choice, and does not try again", async () => {
  Object.assign(signedIn, { a1: false, a2: false });
  const m = await mountAtWork();
  await flush();
  assert.deepEqual(m.buttons(), ["Wait"]);
  signedIn.a1 = true;
  await accountsChanged();
  assert.deepEqual(m.picks, []);
  assert.deepEqual(m.buttons(), ["Wait", "Continue with Account 2 (work@example.com)"]);
  await m.unmount();
});

void test("a reply with two limit notices moves the chat one time", async () => {
  Object.assign(signedIn, { a1: true, a2: true });
  const [notice] = limited.notices!;
  const m = await mountAtWork({ ...limited, notices: [notice!, notice!] });
  await flush();
  assert.deepEqual(m.picks, ["a1"]);
  await m.unmount();
});

void test("two windows on one chat move it one time, and a later limit moves it again", async () => {
  Object.assign(signedIn, { a1: true, a2: true });
  const first = await mountAtWork(limitedAs("moved-1"));
  const second = await mountAtWork(limitedAs("moved-1"));
  await flush();
  assert.deepEqual([...first.picks, ...second.picks], ["a1"]);
  // The window that did not move the chat still lets the user choose.
  assert.equal(second.buttons().length, 3);
  const later = await mountAtWork(limitedAs("moved-2"));
  await flush();
  assert.deepEqual(later.picks, ["a1"]);
  for (const m of [first, second, later]) await m.unmount();
});

void test("Wait in one window holds the chat in the other windows", async () => {
  Object.assign(signedIn, { a1: false, a2: false });
  const first = await mountAtWork(limitedAs("waits-1"));
  await flush();
  await click(first.container.querySelector("button"));
  Object.assign(signedIn, { a1: true, a2: true });
  const second = await mountAtWork(limitedAs("waits-1"));
  await flush();
  assert.deepEqual([...first.picks, ...second.picks], []);
  for (const m of [first, second]) await m.unmount();
});

void test("Wait stops the move while the accounts are still being asked", async () => {
  Object.assign(signedIn, { a1: true, a2: true });
  const answer = globalThis.fetch;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  globalThis.fetch = async (...call) => {
    await held;
    return answer(...call);
  };
  try {
    const m = await mountAtWork();
    const wait = [...m.container.querySelectorAll("button")].find((b) => b.textContent === "Wait");
    assert.ok(wait, m.container.innerHTML);
    await click(wait);
    release();
    await flush();
    assert.deepEqual(m.picks, []);
    await m.unmount();
  } finally {
    globalThis.fetch = answer;
  }
});

void test("a click on an account wins over the move that is still asking another one", async () => {
  Object.assign(signedIn, { a1: true, a2: true });
  const answer = globalThis.fetch;
  let release = () => {};
  const held = new Promise<void>((resolve) => (release = resolve));
  globalThis.fetch = async (...call) => {
    if (String(call[0]).includes("/a1/")) await held;
    return answer(...call);
  };
  try {
    const m = await mountAtWork();
    const second = [...m.container.querySelectorAll("button")].at(-1);
    assert.match(second?.textContent ?? "", /^Continue with Account 3/);
    await click(second);
    await flush();
    release();
    await flush();
    assert.deepEqual(m.picks, ["a2"]);
    await m.unmount();
  } finally {
    globalThis.fetch = answer;
  }
});

void test("a late CLI question says that its answer goes as the next message", async () => {
  const view = await mount(
    <UserInputCard
      request={request}
      late
      answers={[{ picks: [], other: "" }]}
      step={0}
      onChange={() => {}}
      onSubmit={() => {}}
    />,
  );
  assert.match(view.container.textContent ?? "", /The agent no longer waits for your answer/);
  await view.unmount();
});

void test("a late multi-select question still says to press Enter", async () => {
  const view = await mount(
    <UserInputCard request={request} late answers={[]} step={1} onChange={() => {}} onSubmit={() => {}} />,
  );
  const text = view.container.textContent ?? "";
  assert.match(text, /The agent no longer waits for your answer/);
  assert.match(text, /Select all that apply, then press Enter/);
  await view.unmount();
});

void test("a pick that shows as chosen is sent once, also when the card goes or the tab closes within its wait", async () => {
  const one: UserInputRequestPayload = { requestId: "q3", questions: [request.questions[0]!] };
  for (const way of ["leaves the chat", "closes the tab", "waits"]) {
    const sent: AskAnswer[][] = [];
    function Harness() {
      const [answers, setAnswers] = React.useState<AskAnswer[]>([]);
      return (
        <UserInputCard
          request={one}
          answers={answers}
          step={0}
          onChange={(all) => setAnswers(all)}
          onSubmit={(all) => sent.push(all)}
        />
      );
    }
    const view = await mount(<Harness />);
    await click(button(view.container, "Go"));
    assert.equal(button(view.container, "Go")?.getAttribute("aria-pressed"), "true");
    assert.deepEqual(sent, []);
    if (way === "closes the tab") {
      await React.act(async () => void dom.window.dispatchEvent(new dom.window.Event("pagehide")));
      assert.equal(sent.length, 1, way);
    }
    if (way !== "leaves the chat") await pause(250);
    await view.unmount();
    await pause(250);
    assert.deepEqual(sent, [[{ picks: ["Go"], other: "" }]], way);
  }
});

void test("the panel finds the account of a stored turn in the list that it loaded", () => {
  const panel = readFileSync("src/features/agent-panel/components/GeneralistPanel.tsx", "utf8");
  assert.match(panel, /\(used: TurnAccount\) => turnAccountName\(chatAccounts\.data, used\)/);
  assert.match(panel, /<ChatTranscript[^>]*\scliAccountText=\{cliAccountText\}/);
});
