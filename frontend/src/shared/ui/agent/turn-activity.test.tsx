/*
 * Mounts TurnActivity in jsdom. node --test cannot load .tsx, so
 * turn-activity.render.test.ts spawns this through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

import type { AgentToolCall as Call } from "./types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  // The row's "Thinking" label pops out for "Thought for" and measures itself.
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  // Motion picks its frame clock when it loads; without this, an animation
  // that skipAnimations does not end would never end.
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
after(() => dom.window.close());
// jsdom has no matchMedia. A live thinking row's dots read it on mount; a
// reduced-motion answer keeps their timer off.
Object.assign(dom.window, {
  matchMedia: (query: string) => ({ matches: query.includes("prefers-reduced-motion"), media: query, addEventListener() {}, removeEventListener() {} }),
});

const { act } = await import("react");
const { createRoot } = await import("react-dom/client");
// Animations finish at once, so a panel that would collapse reads as height 0 at once.
const { MotionGlobalConfig, initPrefersReducedMotion, prefersReducedMotion } = await import("motion/react");
MotionGlobalConfig.skipAnimations = true;
const { TurnActivity, withoutRepeatedReply } = await import("./turn-activity");
const { ThinkingSection, lastLine, liveLine, liveTail, rtlText } = await import(
  "./thinking-section"
);

function call(id: string, status: Call["status"] = "done"): Call {
  return { id, tool: id, reason: "", status, startedAt: 1_000, endedAt: 2_000 };
}

type Props = Parameters<typeof TurnActivity>[0];

async function mount(
  steps: Props["steps"],
  {
    streaming = false,
    earlier,
    plan,
    narration,
    renderNarration,
    stepKind,
    stepLabel,
    thinking = [],
  }: {
    streaming?: boolean;
    earlier?: Props["earlier"];
    plan?: string;
    narration?: Props["narration"];
    renderNarration?: Props["renderNarration"];
    stepKind?: Props["stepKind"];
    stepLabel?: Props["stepLabel"];
    thinking?: Props["thinking"];
  } = {},
) {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (live: boolean) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={thinking}
          streaming={live}
          durationMs={5_000}
          steps={steps}
          earlier={earlier}
          plan={plan}
          narration={narration}
          renderNarration={renderNarration}
          stepKind={stepKind}
          stepLabel={stepLabel}
          renderStep={(c) => <span data-step={c.id}>{c.id}</span>}
        />,
      );
    });
  await render(streaming);
  return { host, rerender: render, unmount: () => act(async () => root.unmount()) };
}

// An element under any of these is out of sight or out of reach.
const HIDDEN = "[inert],[hidden],[aria-hidden='true']";

/** True when no ancestor hides `el`, by attribute or by a class or style that takes its space away. */
function shown(el: Element): boolean {
  if (el.closest(HIDDEN)) return false;
  for (let node: Element | null = el; node; node = node.parentElement) {
    const style = (node as HTMLElement).style;
    const classes = node.classList;
    if (
      ["hidden", "invisible", "sr-only", "h-0", "max-h-0", "opacity-0", "grid-rows-[0fr]"].some(
        (c) => classes.contains(c),
      ) ||
      style?.display === "none" ||
      style?.height === "0px" ||
      style?.maxHeight === "0px" ||
      style?.opacity === "0"
    )
      return false;
  }
  return true;
}

/** The "Worked for 5s" row (or "Working for" while live); the test loads no catalog, so it shows its key. */
function turnRow(host: HTMLElement, key = "worked_for"): Element {
  const label = [...host.querySelectorAll("span")].find((s) => (s.textContent ?? "").includes(key));
  assert.ok(label, host.innerHTML);
  return label.parentElement!;
}

/** Clicks the turn's "Worked for" row and returns it. */
async function openTurn(host: HTMLElement): Promise<Element> {
  const row = turnRow(host);
  assert.equal(row.tagName, "BUTTON", "the finished turn row is a toggle");
  await act(async () => (row as HTMLButtonElement).click());
  return row;
}

void it("folds a finished turn behind its Worked for row, as Codex does", async () => {
  const { host, unmount } = await mount([
    { call: call("ask"), isRetry: false, index: 0, card: true },
    { call: call("read-a"), isRetry: false, index: 1 },
    { call: call("read-b"), isRetry: false, index: 2 },
  ]);

  const row = turnRow(host);
  assert.equal(row.tagName, "BUTTON", "the turn row is a toggle");
  assert.equal(row.getAttribute("aria-expanded"), "false", "the history starts folded");
  assert.ok(row.querySelector("svg"), "the turn row has a chevron");

  // A card waits on the user, so the fold never hides it.
  const card = host.querySelector('[data-step="ask"]');
  assert.ok(card, "the card renders without a click");
  assert.ok(shown(card), "the card is not hidden");
  assert.equal(host.querySelectorAll("button[aria-expanded]").length, 1, "only the turn row shows");

  await openTurn(host);
  assert.equal(row.getAttribute("aria-expanded"), "true");
  assert.equal(host.querySelectorAll('[data-step="ask"]').length, 1, "the card shows once");
  // The step group's summary line shows inside, and it still folds.
  const summary = [...host.querySelectorAll("button[aria-expanded]")].find((b) => b !== row);
  assert.ok(summary, "the step group's summary line shows");
  assert.equal(summary.getAttribute("aria-expanded"), "false");
  assert.ok(host.querySelector('[data-step="read-a"]') === null, "the reads start folded");
  await act(async () => (summary as HTMLButtonElement).click());
  assert.ok(host.querySelector('[data-step="read-a"]'));

  await unmount();
});

void it("keeps a failed step outside the fold", async () => {
  const { host, unmount } = await mount([
    { call: call("read-a"), isRetry: false, index: 0 },
    { call: call("run-b", "error"), isRetry: false, index: 1 },
  ]);
  assert.equal(turnRow(host).getAttribute("aria-expanded"), "false");
  assert.ok(host.querySelector('[data-step="run-b"]'), "the failed step shows while folded");
  assert.ok(host.querySelector('[data-step="read-a"]') === null, "the read stays folded");
  await unmount();
});

void it("folds an earlier turn's answer but keeps its card", async () => {
  const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 1 }], {
    plan: "Now read the config.",
    earlier: [
      {
        plan: "First ask the user.",
        thinking: [],
        steps: [{ call: call("ask"), isRetry: false, index: 0, card: true }],
        answer: <span data-answer="" />,
      },
    ],
  });
  const card = host.querySelector('[data-step="ask"]');
  assert.ok(card && shown(card), "the earlier card shows while folded");
  assert.ok(host.querySelector("[data-answer]") === null, "the earlier answer folds");

  await openTurn(host);
  const answer = host.querySelector("[data-answer]");
  // jsdom never finishes the open motion, so an opened fold is checked by presence.
  assert.ok(answer, "the earlier answer renders once opened");
  for (const text of ["First ask the user.", "Now read the config."]) {
    const line = [...host.querySelectorAll("*")].find((el) => el.textContent === text);
    assert.ok(line, `the plan line "${text}" renders`);
  }
  await unmount();
});

void it("shows the history while the turn runs, and folds it when the turn ends", async () => {
  const { host, rerender, unmount } = await mount(
    [
      { call: call("ask"), isRetry: false, index: 0, card: true },
      { call: call("read-a"), isRetry: false, index: 1 },
      { call: call("read-b"), isRetry: false, index: 2 },
    ],
    { streaming: true },
  );
  const liveCard = host.querySelector('[data-step="ask"]');
  assert.ok(liveCard, "the card shows while the turn runs");
  assert.ok(liveCard.closest("button") === null, "the live card is not inside a toggle");
  assert.ok(host.querySelector("button[aria-expanded]"), "the summary line shows while live");
  assert.ok(
    turnRow(host, "working_for").closest("button,[aria-expanded]") === null,
    "the live turn row is not a toggle",
  );
  await rerender(false);
  const card = host.querySelector('[data-step="ask"]');
  assert.ok(card && shown(card), "the card still shows");
  // A card holds the user's input, so folding the turn must not remount it.
  assert.equal(card, liveCard, "the card keeps its node when the turn folds");
  assert.equal(turnRow(host).getAttribute("aria-expanded"), "false", "the finished turn folds");
  await openTurn(host);
  assert.equal(host.querySelector('[data-step="ask"]'), liveCard, "opening the history keeps the card's node");
  await unmount();
});

void it("shows the thinking line after the history while the turn runs", async () => {
  const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 0 }], {
    streaming: true,
  });
  const status = host.querySelector('[role="status"]');
  const step = host.querySelector('[data-step="read-a"]');
  assert.ok(status, "the thinking line shows");
  assert.ok(shown(status), "the thinking line is not hidden");
  assert.ok(step, "the history shows");
  assert.ok(
    step.compareDocumentPosition(status) & Node.DOCUMENT_POSITION_FOLLOWING,
    "the thinking line comes after the history",
  );
  await unmount();
});

void it("folds a run of reads and searches apart from the edits after it", async () => {
  const ids = ["read-a", "search-b", "edit-c", "edit-d"];
  const { host, unmount } = await mount(
    ids.map((id, index) => ({ call: call(id), isRetry: false, index })),
    { stepKind: (c) => c.id.split("-")[0] as "read" | "search" | "edit" },
  );
  const row = await openTurn(host);
  const groups = [...host.querySelectorAll("button[aria-expanded]")].filter((b) => b !== row);
  assert.equal(groups.length, 2, "one group for the exploration, one for the edits");
  assert.match(groups[0]?.textContent ?? "", /xplored/, "the first group names what it explored");
  await unmount();
});

// A long turn reads as a few steps: what the agent said, then one group for the calls it led to.
void it("heads each group with the narration before its calls", async () => {
  const ids = ["read-a", "edit-b", "edit-c", "read-d"];
  const { host, unmount } = await mount(
    ids.map((id, index) => ({ call: call(id), isRetry: false, index })),
    {
      narration: [
        { text: "Let me look first.", toolsBefore: 0 },
        { text: "Now the fix.", toolsBefore: 1 },
      ],
      stepKind: (c) => c.id.split("-")[0] as "read" | "edit",
    },
  );
  const row = await openTurn(host);
  const text = host.textContent ?? "";
  assert.ok(text.indexOf("Let me look first.") < text.indexOf("read-a"), host.innerHTML);
  assert.ok(text.indexOf("read-a") < text.indexOf("Now the fix."), host.innerHTML);
  const groups = [...host.querySelectorAll("button[aria-expanded]")].filter((b) => b !== row);
  assert.equal(groups.length, 1, "the three calls after the second part fold into one group, reads too");
  assert.equal(groups[0]?.getAttribute("aria-expanded"), "false", "a finished group starts folded");
  await unmount();
});

void it("draws narration with the chat's own text renderer", async () => {
  const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 0 }], {
    narration: [{ text: "Look at `app.ts`.", toolsBefore: 0 }],
    renderNarration: (text) => <code data-testid="narration">{text.replaceAll("`", "")}</code>,
    stepKind: () => "read",
  });
  await openTurn(host);
  assert.equal(host.querySelector("[data-testid=narration]")?.textContent, "Look at app.ts.");
  assert.ok(!host.textContent?.includes("`"), host.innerHTML);
  await unmount();
});

// Codex names a live group by its running step ("Running npm test"), not by the count so far.
void it("heads a live group with its running step's label", async () => {
  const steps = [call("edit-a"), call("edit-b", "running")].map((c, index) => ({
    call: c,
    isRetry: false,
    index,
  }));
  const { host, unmount } = await mount(steps, {
    streaming: true,
    stepKind: () => "edit",
    stepLabel: (c) => `Running ${c.id}`,
  });
  assert.match(host.textContent ?? "", /Running edit-b/, host.innerHTML);
  assert.doesNotMatch(host.textContent ?? "", /Running edit-a/, "only the running step names the group");
  await unmount();
});

// Codex keeps the reasoning between two reads inside the one exploration run.
void it("keeps a thinking row between two reads inside one Explored group", async () => {
  const ids = ["read-a", "read-b", "edit-c"];
  const { host, unmount } = await mount(
    ids.map((id, index) => ({ call: call(id), isRetry: false, index })),
    {
      thinking: [segment("Look at the second file.", 1)],
      stepKind: (c) => c.id.split("-")[0] as "read" | "edit",
    },
  );
  const row = await openTurn(host);
  const groups = [...host.querySelectorAll("button[aria-expanded]")].filter(
    (b) => b !== row && !/thought(_for)?$/.test(b.textContent ?? ""),
  );
  assert.equal(groups.length, 1, `one Explored group, the edit is its own row: ${host.innerHTML}`);
  assert.match(groups[0]?.textContent ?? "", /xplored/);
  await act(async () => (groups[0] as HTMLButtonElement).click());
  const thought = thoughtRows(host);
  assert.equal(thought.length, 1, "the thinking row shows inside the open group");
  const readA = host.querySelector('[data-step="read-a"]')!;
  const readB = host.querySelector('[data-step="read-b"]')!;
  assert.ok(before(readA, thought[0]!) && before(thought[0]!, readB), "the row sits between the reads");
  assert.ok(groups[0]!.parentElement!.contains(thought[0]!), "the row is inside the group");
  await unmount();
});

void it("lets a thinking row before an edit end the exploration run", async () => {
  const ids = ["read-a", "edit-b"];
  const { host, unmount } = await mount(
    ids.map((id, index) => ({ call: call(id), isRetry: false, index })),
    {
      thinking: [segment("Now change it.", 1)],
      stepKind: (c) => c.id.split("-")[0] as "read" | "edit",
    },
  );
  await openTurn(host);
  const thought = thoughtRows(host);
  assert.equal(thought.length, 1);
  assert.ok(before(host.querySelector('[data-step="read-a"]')!, thought[0]!));
  assert.ok(before(thought[0]!, host.querySelector('[data-step="edit-b"]')!));
  await unmount();
});

// Codex's spacing: every step-like row has the same 4px of padding (py-0.5)
// and a fixed line height; an open group indents its rows and sets them 12px
// apart, and nothing else between the rows adds a gap, padding or margin.
void it("spaces step-like rows as Codex does, in a group or out of it", async () => {
  const { StepRow } = await import("./activity-steps");
  const { Wrench } = await import("@/shared/ui/icons");
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const Nothing = () => null;
  const steps: Props["steps"] = [
    { call: call("edit-a"), isRetry: false, index: 0 },
    { call: call("write-b"), isRetry: false, index: 1 },
    { call: call("ask"), isRetry: false, index: 2, card: true },
    { call: call("read-c"), isRetry: false, index: 3 },
  ];
  await act(async () => {
    root.render(
      <TurnActivity
        thinking={[]}
        streaming={false}
        durationMs={5_000}
        steps={steps}
        stepKind={(c) => (c.id.startsWith("read") ? "read" : "edit")}
        renderStep={(c) =>
          // A card whose component renders nothing once it mounts.
          c.id === "ask" ? <Nothing /> : (
            <StepRow icon={Wrench} label={c.id} status="done">
              {c.id === "write-b" ? <span data-details="" /> : undefined}
            </StepRow>
          )
        }
      />,
    );
  });
  const turn = await openTurn(host);
  const summary = [...host.querySelectorAll("button[aria-expanded]")].find((b) => b !== turn);
  assert.ok(summary, "the edits fold under one summary line");
  await act(async () => (summary as HTMLButtonElement).click());

  const label = (id: string) =>
    [...host.querySelectorAll("span")].find((s) => s.textContent === id)!.parentElement!;
  const rows = [summary, label("edit-a"), label("write-b"), label("read-c")];
  for (const row of rows) {
    assert.ok(row.classList.contains("py-0.5"), `${row.textContent} has py-0.5`);
    assert.ok(row.classList.contains("leading-5"), `${row.textContent} has a fixed line height`);
  }

  const SPACING = /^(gap|gap-y|space-y|p|py|pt|pb|m|my|mt|mb)-/;
  // The history is the block right after the turn row.
  const history = turn.parentElement!.nextElementSibling!;
  for (const row of rows) {
    for (let node = row.parentElement; node && node !== history; node = node.parentElement) {
      const extra = [...node.classList].filter((c) => SPACING.test(c));
      // The open group's rows: Codex's 24px indent and 12px apart, with the row's own 4px.
      const expected = node.classList.contains("max-h-56") ? ["gap-2", "pt-2.5"] : [];
      assert.deepEqual(extra, expected, `nothing else between rows adds spacing: ${node.className}`);
    }
  }
  // jsdom applies no CSS, so this checks that an empty padded box carries the class that hides it.
  const empty = [...history.querySelectorAll("div")].filter(
    (d) => d.childNodes.length === 0 && d.className.includes("py-"),
  );
  assert.equal(empty.length, 1, "the empty card keeps its padded box");
  assert.ok(empty[0]!.classList.contains("empty:hidden"), "an empty card's padded box hides itself");

  // A row with details is a toggle with a chevron; a row without them is neither.
  assert.equal(label("write-b").tagName, "BUTTON");
  assert.ok(label("write-b").querySelector("svg:last-child"), "the row with details has a chevron");
  assert.equal(label("edit-a").tagName, "DIV");
  assert.equal(label("edit-a").querySelectorAll("svg").length, 1, "the row without details shows only its icon");
  await act(async () => root.unmount());
});

void it("drops a card that renders nothing, so it does not cut a group in two", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(
      <TurnActivity
        thinking={[]}
        streaming={false}
        durationMs={5_000}
        steps={[
          { call: call("edit-a"), isRetry: false, index: 0 },
          { call: call("quiet"), isRetry: false, index: 1, card: true },
          { call: call("edit-b"), isRetry: false, index: 2 },
        ]}
        stepKind={() => "edit"}
        // A setup write that changed nothing renders nothing, as in the setup chat.
        renderStep={(c) => (c.id === "quiet" ? null : <span data-step={c.id}>{c.id}</span>)}
      />,
    );
  });
  const row = await openTurn(host);
  const groups = [...host.querySelectorAll("button[aria-expanded]")].filter((b) => b !== row);
  assert.equal(groups.length, 1, "both edits fold under one summary line");
  await act(async () => (groups[0] as HTMLButtonElement).click());
  assert.ok(host.querySelector('[data-step="edit-a"]') && host.querySelector('[data-step="edit-b"]'));
  await act(async () => root.unmount());
});

void it("keeps the live header when the only call is a card that renders nothing", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (status: Call["status"]) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={[]}
          streaming
          durationMs={5_000}
          steps={[{ call: call("write", status), isRetry: false, index: 0, card: status !== "running" }]}
          // A running setup write is a step row; one that ends with no change renders nothing.
          renderStep={(c) => (c.status === "running" ? <span data-step={c.id}>{c.id}</span> : null)}
        />,
      );
    });
  await render("running");
  assert.ok(turnRow(host, "working"), "the live header shows while the write runs");
  await render("done");
  assert.ok(turnRow(host, "working"), "the live header stays when the write ends with no change");
  await act(async () => root.unmount());
});

/** One thinking segment; finished and saved unless told otherwise. */
function segment(
  reasoning: string,
  toolsBefore: number,
  { endedAt = 1_800, streaming = false }: { endedAt?: number | null; streaming?: boolean } = {},
): Props["thinking"][number] {
  return { reasoning, startedAt: 1_500, endedAt, streaming, toolsBefore };
}

/** The "Thought for" rows; the test loads no catalog, so each shows its key. */
function thoughtRows(host: HTMLElement): Element[] {
  return [...host.querySelectorAll("button")].filter((b) => /thought(_for)?$/.test(b.textContent ?? ""));
}

/** True when `a` comes before `b` in the document. */
function before(a: Node, b: Node): boolean {
  return Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
}

// A full-width rule under "Worked for" (Gilad keeps it), tabular figures so the
// live clock does not shift, and a gap above the history that folds away with it.
void it("puts the history under a ruled Worked for row, inside the fold", async () => {
  const { host, unmount } = await mount([
    { call: call("read-a"), isRetry: false, index: 0 },
    { call: call("read-b"), isRetry: false, index: 1 },
  ]);
  const row = turnRow(host);
  assert.ok(row.classList.contains("tabular-nums"), "the label uses tabular figures");
  assert.ok(row.parentElement!.className.includes("border-b"), "the row draws a full-width rule");
  const gap = () => host.querySelector("div[aria-hidden='true'].h-3\\.5");
  assert.equal(gap(), null, "the folded history takes no space");
  await openTurn(host);
  assert.ok(gap(), "the open history starts 16px under the row");
  await unmount();
});

void it("names a thought with no span to measure plainly, as Codex does", async () => {
  const { host, unmount } = await mount([{ call: call("edit-a"), isRetry: false, index: 0 }], {
    thinking: [segment("Check the config first.", 1, { endedAt: null })],
    stepKind: () => "edit",
  });
  await openTurn(host);
  const rows = thoughtRows(host);
  assert.equal(rows.length, 1, host.innerHTML);
  assert.match(rows[0]!.textContent ?? "", /shared\.agent\.thought$/);
  await unmount();
});

// SKY-773: a finished stretch of reasoning is one folded row in time order.
void it("shows a finished thinking segment as a folded row between the tools it ran between", async () => {
  const { host, unmount } = await mount(
    [
      { call: call("edit-a"), isRetry: false, index: 0 },
      { call: call("edit-b"), isRetry: false, index: 1 },
    ],
    { thinking: [segment("Check the config first.", 1)], stepKind: () => "edit" },
  );
  const turn = await openTurn(host);
  const rows = thoughtRows(host);
  assert.equal(rows.length, 1, host.innerHTML);
  const row = rows[0]!;
  assert.equal(row.getAttribute("aria-expanded"), "false", "the row starts folded");
  assert.ok(!host.textContent?.includes("Check the config first."), "the reasoning stays hidden");
  const editA = host.querySelector('[data-step="edit-a"]');
  const editB = host.querySelector('[data-step="edit-b"]');
  assert.ok(editA && editB && turn, "both edits show once the turn opens");
  assert.ok(before(editA, row), "the row comes after edit-a");
  assert.ok(before(row, editB), "the row comes before edit-b");
  await act(async () => (row as HTMLButtonElement).click());
  assert.ok(host.textContent?.includes("Check the config first."), "the row opens to the reasoning");
  await unmount();
});

// SKY-1313: a text-protocol thought streams live, and with no call it is also the reply.
for (const reply of ["The answer is 42.", "The answer is 42.\n\nSix times seven."]) {
  void it(`shows no thinking row that repeats the reply: ${JSON.stringify(reply)}`, async () => {
    const thinking = [segment("Check the config first.", 0), segment("  The answer is 42.\n", 1)];
    const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 0 }], {
      thinking: withoutRepeatedReply(thinking, reply),
    });
    await openTurn(host);
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, host.innerHTML);
    await act(async () => (rows[0] as HTMLButtonElement).click());
    assert.ok(host.textContent?.includes("Check the config first."), "the earlier reasoning stays");
    assert.ok(!host.textContent?.includes("The answer is 42."), "the repeated thought shows no row");
    await unmount();
  });
}

void it("keeps a last thinking row that differs from the reply", async () => {
  for (const thought of ["Six times seven is 42.", "The answer is 42, since six times seven is 42."]) {
    const thinking = [segment(thought, 1)];
    assert.equal(withoutRepeatedReply(thinking, "The answer is 42."), thinking, thought);
    const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 0 }], {
      thinking: withoutRepeatedReply(thinking, "The answer is 42."),
    });
    await openTurn(host);
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, host.innerHTML);
    await act(async () => (rows[0] as HTMLButtonElement).click());
    assert.ok(host.textContent?.includes(thought), "the real reasoning shows");
    await unmount();
  }
  const thinking = [segment("The answer is 42.", 0)];
  assert.equal(withoutRepeatedReply(thinking, "  "), thinking, "a turn with no reply hides nothing");
});

void it("hides a repeated thought only when the reply repeats it as whole words", () => {
  const thinking = [segment("Ok", 0)];
  assert.equal(withoutRepeatedReply(thinking, "Okay, here is the plan."), thinking, "Ok is not Okay");
  assert.equal(withoutRepeatedReply(thinking, "Ok\n\nHere is the plan.")[0]!.reasoning, "", "a joined reply hides it");
});

/** Mounts a TurnActivity whose props each render can change. */
function liveTurn() {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (props: Partial<Props> & Pick<Props, "thinking">) =>
    act(async () => {
      root.render(
        <TurnActivity
          streaming
          steps={[]}
          renderStep={(c) => <span data-step={c.id}>{c.id}</span>}
          stepKind={() => "edit"}
          {...props}
        />,
      );
    });
  const unmount = async () => {
    await act(async () => root.unmount());
    host.remove();
  };
  return { host, render, unmount };
}

/** The live "Thinking" rows; the test loads no catalog, so each shows its key. */
function liveRows(host: HTMLElement): Element[] {
  return [...host.querySelectorAll("button")].filter((b) =>
    /shared\.agent\.thinking\b/.test(b.textContent ?? ""),
  );
}

const live = (reasoning: string, toolsBefore = 0) =>
  segment(reasoning, toolsBefore, { endedAt: null, streaming: true });

// SKY-1338: the stretch still being thought is its row, open on its newest line.
void it("shows the segment still being thought as an open row, with no thinking line", async () => {
  const { host, render, unmount } = liveTurn();
  // A live turn keeps a timer; unmount even when an assertion fails, or the run hangs.
  try {
    await render({ thinking: [live("Still working it out.", 1)], steps: [{ call: call("edit-a"), isRetry: false, index: 0 }] });
    const rows = liveRows(host);
    assert.equal(rows.length, 1, host.innerHTML);
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "true", "the live row stands open");
    assert.equal(host.querySelector("[data-live-reasoning]")?.textContent, "Still working it out.");
    const status = host.querySelectorAll('[role="status"]');
    assert.equal(status.length, 1, host.innerHTML);
    assert.ok(!shown(status[0]!), "no second live line, only a screen reader's status");
    assert.equal(thoughtRows(host).length, 0, host.innerHTML);
  } finally {
    await unmount();
  }
});

void it("streams only the newest line of the live reasoning", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const line = () => host.querySelector("[data-live-reasoning]");
    await render({ thinking: [live("I need")] });
    assert.equal(line()?.textContent, "I need", host.innerHTML);
    assert.equal(line()?.querySelector("bdi")?.getAttribute("dir"), "ltr", "the line takes its own direction");
    assert.equal(liveRows(host).length, 1, host.innerHTML);
    assert.ok(!host.textContent?.includes("shared.agent.work"), "the row shows with no header");
    await render({ thinking: [live("I need the config first.\n**Reading it**\nThen the tests.\n\n")] });
    assert.equal(line()?.textContent, "Then the tests.", "the newest line with text, and only it");
    assert.ok(!host.textContent?.includes("I need the config first."), "the older lines stay hidden");
    await render({ thinking: [live("First.\n**Reading it**")] });
    assert.equal(line()?.textContent, "Reading it", "no bold markers");
    await render({ thinking: [live("Intro.\n\n**Reading files**\nI open a.ts")] });
    assert.equal(line()?.textContent, "Reading files", "the newest heading wins, as in Codex");
  } finally {
    await unmount();
  }
});

void it("closes the live row by itself when the next tool starts", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const edit = { call: call("edit-a", "running"), isRetry: false, index: 0 };
    await render({ thinking: [live("Check the config.\nThen edit it.")] });
    const row = liveRows(host)[0];
    assert.equal(row?.getAttribute("aria-expanded"), "true", host.innerHTML);
    await render({ thinking: [segment("Check the config.\nThen edit it.", 0, { streaming: true })], steps: [edit] });
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, host.innerHTML);
    assert.ok(rows[0] === row, "the same row closes, it is not swapped for a new one");
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "false", "the row closed by itself");
    assert.equal(host.querySelector("[data-live-reasoning]"), null, "the live line is gone");
    assert.ok(before(rows[0]!, host.querySelector('[data-step="edit-a"]')!), "the tool comes after the row");
    await act(async () => (rows[0] as HTMLButtonElement).click());
    assert.ok(host.textContent?.includes("Check the config."), "a click opens the full reasoning");
  } finally {
    await unmount();
  }
});

void it("closes the live row by itself when the answer starts", async () => {
  for (const steps of [[], [{ call: call("edit-a"), isRetry: false, index: 0 }]] as Array<Props["steps"]>) {
    const { host, render, unmount } = liveTurn();
    try {
      const toolsBefore = steps.length;
      await render({ thinking: [live("Work it out.", toolsBefore)], steps });
      assert.equal(liveRows(host).length, 1, host.innerHTML);
      await render({ thinking: [segment("Work it out.", toolsBefore, { streaming: true })], steps, answering: true });
      assert.equal(liveRows(host).length, 0, host.innerHTML);
      assert.ok(
        [...host.querySelectorAll("button")].every((b) => !shown(b) || b.textContent?.includes("working")),
        `the row folds away (${steps.length} steps)`,
      );
      assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
      if (steps.length) {
        // The row is still there, folded with the history, not dropped.
        await act(async () => (turnRow(host, "working") as HTMLButtonElement).click());
        assert.equal(thoughtRows(host).length, 1, host.innerHTML);
        assert.equal(thoughtRows(host)[0]!.getAttribute("aria-expanded"), "false", host.innerHTML);
      }
    } finally {
      await unmount();
    }
  }
});

void it("lets the reader's own toggle win over the auto open and close", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const thinking = (text: string) => [live(text)];
    await render({ thinking: thinking("One.") });
    await act(async () => (liveRows(host)[0] as HTMLButtonElement).click());
    assert.equal(liveRows(host)[0]!.getAttribute("aria-expanded"), "false", "a click closes the live row");
    await render({ thinking: thinking("One.\nTwo.") });
    assert.equal(liveRows(host)[0]!.getAttribute("aria-expanded"), "false", "new tokens do not reopen it");
    assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
    await act(async () => (liveRows(host)[0] as HTMLButtonElement).click());
    const liveLine = host.querySelector("[data-live-reasoning]");
    assert.equal(liveLine?.textContent, "Two.", "reopened, it still shows one line");
    const box = liveLine?.parentElement?.parentElement;
    const edit = { call: call("edit-a", "running"), isRetry: false, index: 0 };
    await render({ thinking: [segment("One.\nTwo.", 0, { streaming: true })], steps: [edit] });
    const row = thoughtRows(host)[0];
    assert.equal(row?.getAttribute("aria-expanded"), "true", "the row the reader opened stays open");
    assert.ok(host.textContent?.includes("One."), "once done, the open row shows the full reasoning");
    const full = [...host.querySelectorAll('[dir="auto"]')].find((el) => el.textContent?.includes("One."));
    // assert.ok, not assert.equal: a failed equal on DOM nodes builds a diff that never ends.
    assert.ok(box && full?.parentElement?.parentElement === box, "the full text grows in the box the line was in");
  } finally {
    await unmount();
  }
});

void it("shows no live reasoning for a finished segment", async () => {
  const { host, unmount } = await mount([], {
    streaming: true,
    thinking: [segment("Done.", 0, { streaming: true })],
  });
  try {
    assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
  } finally {
    await unmount();
  }
});

// In a live turn every segment has streaming set; one with an end time is finished.
void it("shows a finished segment of a live turn as a row between its tools", async () => {
  const { host, unmount } = await mount(
    [
      { call: call("edit-a"), isRetry: false, index: 0 },
      { call: call("edit-b"), isRetry: false, index: 1 },
    ],
    { streaming: true, thinking: [segment("Done.", 1, { streaming: true })], stepKind: () => "edit" },
  );
  try {
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, host.innerHTML);
    const editA = host.querySelector('[data-step="edit-a"]');
    const editB = host.querySelector('[data-step="edit-b"]');
    assert.ok(editA && editB, host.innerHTML);
    assert.ok(before(editA, rows[0]!), "the row comes after edit-a");
    assert.ok(before(rows[0]!, editB), "the row comes before edit-b");
  } finally {
    await unmount();
  }
});

void it("shows no row for a segment without reasoning, so it does not cut a group in two", async () => {
  const { host, unmount } = await mount(
    [
      { call: call("edit-a"), isRetry: false, index: 0 },
      { call: call("edit-b"), isRetry: false, index: 1 },
    ],
    { thinking: [segment("", 1)], stepKind: () => "edit" },
  );
  const row = await openTurn(host);
  assert.equal(thoughtRows(host).length, 0, host.innerHTML);
  const groups = [...host.querySelectorAll("button[aria-expanded]")].filter((b) => b !== row);
  assert.equal(groups.length, 1, "both edits fold under one summary line");
  await unmount();
});

void it("gives a finished turn with only thinking its Worked for row", async () => {
  const { host, unmount } = await mount([], { thinking: [segment("Nothing to run.", 0)] });
  await openTurn(host);
  assert.equal(thoughtRows(host).length, 1, host.innerHTML);
  await unmount();
});

void it("hides the thinking rows while the finished turn is folded", async () => {
  const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 0 }], {
    thinking: [segment("Look first.", 0)],
  });
  assert.equal(turnRow(host).getAttribute("aria-expanded"), "false");
  assert.ok(thoughtRows(host).every((b) => !shown(b)), host.innerHTML);
  await openTurn(host);
  assert.equal(thoughtRows(host).length, 1, host.innerHTML);
  await unmount();
});

// A live segment can reopen (ReActV2's message_reset) and lose its row; the
// header must not leave and come back with it.
void it("keeps the live header away while the only history is a thinking row", async () => {
  const { host, unmount } = await mount([], { streaming: true, thinking: [segment("Plan it.", 0)] });
  try {
    assert.ok(
      ![...host.querySelectorAll("span")].some((s) => /shared\.agent\.working/.test(s.textContent ?? "")),
      host.innerHTML,
    );
    assert.equal(thoughtRows(host).length, 0, host.innerHTML);
    assert.ok(host.querySelector('[role="status"]'), "the thinking line shows");
  } finally {
    await unmount();
  }
});

void it("keeps an opened thinking row open when a dropped card merges the bursts before it", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const steps: Props["steps"] = [
    { call: call("edit-a"), isRetry: false, index: 0 },
    { call: call("ask"), isRetry: false, index: 1, card: true },
    { call: call("edit-b"), isRetry: false, index: 2 },
  ];
  const render = (cardShows: boolean) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={[segment("Wrap up.", 3)]}
          streaming={false}
          durationMs={5_000}
          steps={steps}
          stepKind={() => "edit"}
          renderStep={(c) => (c.id === "ask" && !cardShows ? null : <span data-step={c.id}>{c.id}</span>)}
        />,
      );
    });
  // Unmount also on a failure, so the next test starts clean. Compare nodes
  // with ===: assert.equal on a failure prints a jsdom node, which hangs.
  try {
    await render(true);
    await openTurn(host);
    const row = thoughtRows(host)[0];
    assert.ok(row, host.innerHTML);
    await act(async () => (row as HTMLButtonElement).click());
    assert.equal(row.getAttribute("aria-expanded"), "true");
    await render(false);
    assert.ok(thoughtRows(host)[0] === row, "the row keeps its node");
    assert.equal(row.getAttribute("aria-expanded"), "true", "the row stays open");
  } finally {
    await act(async () => root.unmount());
  }
});

void it("keeps an opened later row open when a dropped card joins it to the row before", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const steps: Props["steps"] = [{ call: call("write"), isRetry: false, index: 0, card: true }];
  const render = (cardShows: boolean) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={[segment("First.", 0), segment("Second.", 1)]}
          streaming={false}
          durationMs={5_000}
          steps={steps}
          renderStep={(c) => (cardShows ? <span data-step={c.id}>{c.id}</span> : null)}
        />,
      );
    });
  try {
    await render(true);
    await openTurn(host);
    const second = thoughtRows(host)[1];
    assert.ok(second, host.innerHTML);
    await act(async () => (second as HTMLButtonElement).click());
    await render(false);
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, "the two rows join");
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "true", "the joined row stays open");
  } finally {
    await act(async () => root.unmount());
  }
});

void it("does not open the new turn's row after a steer moves the opened row into an earlier turn", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const first = { thinking: [segment("First.", 0)], steps: [{ call: call("read-a"), isRetry: false, index: 0 }] };
  const render = (steered: boolean) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={steered ? [segment("Second.", 0)] : first.thinking}
          streaming={false}
          durationMs={5_000}
          steps={steered ? [{ call: call("read-b"), isRetry: false, index: 0 }] : first.steps}
          earlier={steered ? [{ ...first, answer: null }] : []}
          renderStep={(c) => <span data-step={c.id}>{c.id}</span>}
        />,
      );
    });
  try {
    await render(false);
    await openTurn(host);
    const row = thoughtRows(host)[0];
    assert.ok(row, host.innerHTML);
    await act(async () => (row as HTMLButtonElement).click());
    assert.equal(row.getAttribute("aria-expanded"), "true");
    await render(true);
    const rows = thoughtRows(host);
    assert.equal(rows.length, 2, host.innerHTML);
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "true", "the opened row stays open in the earlier turn");
    assert.equal(rows[1]!.getAttribute("aria-expanded"), "false", "the new turn's row starts folded");
  } finally {
    await act(async () => root.unmount());
  }
});

void it("keeps an earlier turn's opened row open when a dropped card joins it to the row before", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (cardShows: boolean) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={[]}
          streaming={false}
          durationMs={5_000}
          steps={[{ call: call("read-b"), isRetry: false, index: 0 }]}
          earlier={[
            {
              thinking: [segment("First.", 0), segment("Second.", 1)],
              steps: [{ call: call("write"), isRetry: false, index: 0, card: true }],
              answer: null,
            },
          ]}
          renderStep={(c) => (c.id !== "write" || cardShows ? <span data-step={c.id}>{c.id}</span> : null)}
        />,
      );
    });
  try {
    await render(true);
    await openTurn(host);
    const second = thoughtRows(host)[1];
    assert.ok(second, host.innerHTML);
    await act(async () => (second as HTMLButtonElement).click());
    await render(false);
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, "the two rows join");
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "true", "the joined row stays open");
  } finally {
    await act(async () => root.unmount());
  }
});

void it("shows an earlier turn's finished segment as a row", async () => {
  const { host, unmount } = await mount([{ call: call("read-b"), isRetry: false, index: 0 }], {
    earlier: [
      {
        thinking: [segment("Read the first file.", 0)],
        steps: [{ call: call("read-a"), isRetry: false, index: 0 }],
        answer: null,
      },
    ],
  });
  const turn = await openTurn(host);
  const rows = thoughtRows(host);
  assert.equal(rows.length, 1, host.innerHTML);
  const groups = [...host.querySelectorAll("button[aria-expanded]")].filter((b) => b !== turn && b !== rows[0]);
  for (const group of groups) await act(async () => (group as HTMLButtonElement).click());
  const readA = host.querySelector('[data-step="read-a"]');
  const readB = host.querySelector('[data-step="read-b"]');
  assert.ok(readA && readB, host.innerHTML);
  assert.ok(before(rows[0]!, readA), "the row comes before the earlier read");
  assert.ok(before(readA, readB), "the earlier turn comes first");
  await unmount();
});

// SKY-1206: a wizard screen's turn joins the live block of the screen before
// it, and ``streaming`` stays true across the join. The earlier turn's start
// must not stay on the clock, or the live time counts that turn twice. Between
// the turns the block stays live with no turn running: the header holds there,
// and it never drops back.
void it("counts an earlier turn once when the next turn joins the live block", async () => {
  const realNow = Date.now;
  let now = 40_000;
  Date.now = () => now;
  // The test loads no catalog; this one key shows the time.
  Object.assign(window, {
    __APP_MESSAGES__: { "shared.agent.working_for": "working_for {duration}" },
  });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const timed = (id: string, startedAt: number, endedAt: number): Props["steps"][number] => ({
    call: { ...call(id), startedAt, endedAt },
    isRetry: false,
    index: 0,
  });
  const first = { thinking: [], steps: [timed("read-a", 1_000, 11_000)], answer: null };
  const second = timed("read-b", 20_000, 30_000);
  const render = (earlier: Props["earlier"], steps: Props["steps"], durationMs?: number) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={[]}
          streaming
          steps={steps}
          earlier={earlier}
          durationMs={durationMs}
          renderStep={(c) => <span data-step={c.id}>{c.id}</span>}
        />,
      );
    });
  const tick = () => act(() => new Promise((done) => setTimeout(done, 1_100)));
  const shown: number[] = [];
  const read = () => {
    const text = turnRow(host, "working_for").textContent ?? "";
    shown.push(Number(/(\d+)s/.exec(text)?.[1]));
    return text;
  };
  try {
    // 10s for the first screen's turn, and 20s so far for the second.
    await render([first], [second]);
    assert.match(read(), /working_for 30s/, host.innerHTML);
    // The second turn ends after 20s, and the move to the next screen waits.
    await render([first], [second], 20_000);
    now = 44_000;
    await tick();
    assert.match(read(), /working_for 30s/, host.innerHTML);
    // The third screen's turn joins the block and counts from the join.
    await render([first, { thinking: [], steps: [second], answer: null, durationMs: 20_000 }], []);
    assert.match(read(), /working_for 30s/, host.innerHTML);
    now = 47_000;
    await tick();
    assert.match(read(), /working_for 33s/, host.innerHTML);
    assert.deepEqual(
      shown,
      [...shown].sort((a, b) => a - b),
      "the time never goes down",
    );
  } finally {
    await act(async () => root.unmount());
    Date.now = realNow;
    Object.assign(window, { __APP_MESSAGES__: {} });
  }
});

// SKY-1206: a turn can join a block that sat idle for an hour. A joined turn
// with no start yet counts from the join, not from the header's last tick.
void it("leaves the idle wait out when a turn joins a finished block", async () => {
  const realNow = Date.now;
  let now = 40_000;
  Date.now = () => now;
  Object.assign(window, {
    __APP_MESSAGES__: { "shared.agent.working_for": "working_for {duration}" },
  });
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const first = {
    call: { ...call("read-a"), startedAt: 1_000, endedAt: 11_000 },
    isRetry: false,
    index: 0,
  };
  const render = (streaming: boolean, earlier: Props["earlier"], steps: Props["steps"]) =>
    act(async () => {
      root.render(
        <TurnActivity
          thinking={[]}
          streaming={streaming}
          steps={steps}
          earlier={earlier}
          renderStep={(c) => <span data-step={c.id}>{c.id}</span>}
        />,
      );
    });
  try {
    await render(false, [], [first]);
    // The user works on the screen for an hour before the next turn joins.
    now = 40_000 + 3_600_000;
    await render(true, [{ thinking: [], steps: [first], answer: null }], []);
    now += 5_000;
    await act(() => new Promise((done) => setTimeout(done, 1_100)));
    assert.match(turnRow(host, "working_for").textContent ?? "", /working_for 15s/, host.innerHTML);
  } finally {
    await act(async () => root.unmount());
    Date.now = realNow;
    Object.assign(window, { __APP_MESSAGES__: {} });
  }
});

void it("keeps the end of a long live line in view as it grows", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const words = Array.from({ length: 200 }, (_, i) => `word${i}`).join(" ");
    const line = () => host.querySelector("[data-live-reasoning]")?.textContent ?? "";
    await render({ thinking: [live(words)] });
    assert.ok(line().startsWith("…"), line());
    assert.ok(line().endsWith("word199"), line());
    await render({ thinking: [live(`${words} fresh`)] });
    assert.ok(line().endsWith("word199 fresh"), "new tokens show at once");
  } finally {
    await unmount();
  }
});

void it("reads the newest line of the reasoning as plain text", () => {
  assert.equal(lastLine("Plan it.\n```ts\nconst a = 1;\n```\n"), "const a = 1;", "a fence line is skipped");
  assert.equal(lastLine("Plan it.\n**\n"), "Plan it.", "a line of bare markup is skipped");
  assert.equal(lastLine("## Reading the `config`"), "Reading the config");
  assert.equal(lastLine("- first\n2. second"), "second");
  assert.equal(lastLine("> quoted **bold**"), "quoted bold");
  assert.equal(lastLine("\n\n"), "");
  assert.equal(liveTail("short"), "short");
  assert.equal(liveTail("x".repeat(400)), "x".repeat(400), "a line that a wide row can hold is not cut");
  assert.equal(liveTail("x".repeat(3000)).length, 1001, "an ellipsis and the newest characters");
});

void it("never reads a line of bare markup as the live line", () => {
  assert.equal(lastLine("```ts"), "", "an open fence alone has no line");
  assert.equal(lastLine("**"), "");
  assert.equal(lastLine("Plan it.\n-\n---\n"), "Plan it.", "a lone dash and a rule are skipped");
  assert.equal(lastLine("Plan it.\n* * *\n__\n"), "Plan it.");
});

// A list item streams its marker before its text. As in Codex, which renders
// the line as markdown, an empty item is no line yet; a decimal is no marker.
void it("skips a list marker that streamed with no text after it", () => {
  assert.equal(lastLine("Plan it.\n2."), "Plan it.");
  assert.equal(lastLine("Plan it.\n2. "), "Plan it.");
  assert.equal(lastLine("Plan it.\n1)"), "Plan it.");
  assert.equal(lastLine("Plan it.\n- "), "Plan it.");
  assert.equal(lastLine("Plan it.\n2.5 litres"), "2.5 litres", "a decimal is text, not a marker");
  assert.equal(lastLine("Plan it.\n3) Run it"), "Run it");
});

// Codex's live label is the newest heading of the reasoning, an ATX heading or
// a bold line that starts a paragraph; with none, the newest line with text.
void it("shows the newest heading as the live line, as Codex does", () => {
  assert.equal(liveLine("Intro.\n\n**Reading files**\nI open a.ts"), "Reading files");
  assert.equal(liveLine("**Plan**\n\nStep one.\n\n## Check the `tests`\nRun them."), "Check the tests");
  assert.equal(liveLine("I need the config.\n**Reading it**\nThen the tests."), "Then the tests.", "a bold line inside a paragraph is no heading");
  assert.equal(liveLine("```md\n# not a heading\n```\nDone."), "Done.", "a fence hides its headings");
  assert.equal(liveLine("No heading here.\nStill none."), "Still none.");
  assert.equal(liveLine(""), "");
});

void it("keeps a line inside an open code fence as it is", () => {
  assert.equal(lastLine("```py\n- item = 1"), "- item = 1");
  assert.equal(lastLine("```py\ndef f(**kwargs):"), "def f(**kwargs):");
  assert.equal(lastLine("```\ncode\n```\n- done"), "done", "after the fence closes, markdown again");
});

void it("shows a numbered heading the same way, ATX or bold", () => {
  assert.equal(lastLine("## 1. Setup"), "1. Setup");
  assert.equal(lastLine("**1. Setup**"), "1. Setup");
  assert.equal(liveLine("Intro.\n\n**1. Setup**\nRun it."), liveLine("Intro.\n\n## 1. Setup\nRun it."));
  assert.equal(lastLine("1. Setup"), "Setup", "a list item still loses its marker");
});

void it("never starts a cut live line with a lone combining mark or ZWJ", () => {
  // A Hebrew letter with a point (qamats), from code points; the cut lands on a point.
  const pointed = `${String.fromCharCode(0x5e9, 0x5b8).repeat(600)}.`;
  const tail = liveTail(pointed);
  assert.equal(tail.charAt(1), String.fromCharCode(0x5e9), "the tail starts at a letter");
  const joined = liveTail(`${"a\u200D".repeat(600)}.`);
  assert.equal(joined.charAt(1), "a", "the tail does not start with a ZWJ");
});

void it("cuts a long live line between characters, never inside a surrogate pair", () => {
  const tail = liveTail(`${"😀".repeat(600)}a`);
  assert.ok(tail.startsWith("…"), tail);
  assert.ok(!/^[\uDC00-\uDFFF]/.test(tail.slice(1)), "no lone low surrogate after the ellipsis");
  assert.ok(tail.endsWith("😀a"), tail);
});

void it("shows the thinking line, not a blank open row, while the reasoning has no text line", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    await render({ thinking: [live("```ts")] });
    assert.equal(liveRows(host).length, 0, host.innerHTML);
    assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
    assert.match(host.querySelector('[role="status"]')?.textContent ?? "", /shared\.agent\.thinking/);
    await render({ thinking: [live("```ts\nconst a = 1;")] });
    assert.equal(host.querySelector("[data-live-reasoning]")?.textContent, "const a = 1;", host.innerHTML);
  } finally {
    await unmount();
  }
});

void it("keeps a standalone live row shut while its reasoning has no text line", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () => {
      root.render(<ThinkingSection compact thinking={{ reasoning: "**", startedAt: 1_500, endedAt: null, streaming: true }} />);
    });
    assert.equal(host.querySelector("button")?.getAttribute("aria-expanded"), "false", host.innerHTML);
    assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

// A Hebrew word, built from code points: Hebrew literals live in the catalogs.
const HEBREW = String.fromCharCode(0x5e7, 0x5d5, 0x5e8, 0x5d0);

// jsdom has no layout, so these check the structure that does the work: the
// line spans the full row with no indent of its own, the clip box runs against
// the text's direction with an ellipsis, and its alignment follows the row's direction.
void it("lays a short live line at the start and clips a long one at its start", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const parts = () => {
      const p = host.querySelector<HTMLElement>("[data-live-reasoning]")!;
      const clip = p.querySelector<HTMLElement>("[data-live-clip]")!;
      return { p, clip, text: clip.querySelector("bdi")! };
    };
    await render({ thinking: [live("Short.")] });
    const short = parts();
    // A physical side, not `start`: the clip box's own direction is reversed,
    // and Chromium has no `text-align: match-parent`.
    for (const c of ["ltr:text-left", "rtl:text-right", "ps-5.5"]) {
      assert.ok(short.p.classList.contains(c), `${c}: ${short.p.className}`);
    }
    assert.ok(!short.p.classList.contains("overflow-hidden"), "the clip box, not the line, clips");
    for (const c of ["overflow-hidden", "text-ellipsis", "whitespace-nowrap"]) {
      assert.ok(short.clip.classList.contains(c), `${c}: ${short.clip.className}`);
    }
    assert.equal(short.clip.getAttribute("dir"), "rtl", "an English line clips at its start, the left");
    assert.equal(short.text.getAttribute("dir"), "ltr");
    assert.equal(short.text.textContent, "Short.");

    await render({ thinking: [live(`${HEBREW}.`)] });
    const hebrew = parts();
    assert.equal(hebrew.clip.getAttribute("dir"), "ltr", "a Hebrew line clips at its start, the right");
    assert.equal(hebrew.text.getAttribute("dir"), "rtl");

    const words = Array.from({ length: 60 }, (_, i) => `word${i}`).join(" ");
    await render({ thinking: [live(words)] });
    assert.ok(parts().text.textContent?.endsWith("word59"), "a long line keeps its end");
  } finally {
    await unmount();
  }
});

void it("keeps a long Hebrew line right to left when its tail starts in an English word", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    // The 1000-character tail starts at "onfig", inside "config".
    const line = `${`${HEBREW} `.repeat(240)}config${` ${HEBREW}`.repeat(199)}`;
    await render({ thinking: [live(line)] });
    const p = host.querySelector<HTMLElement>("[data-live-reasoning]")!;
    const text = p.querySelector("bdi")!;
    assert.ok(text.textContent?.startsWith("…onfig"), text.textContent ?? "");
    assert.equal(text.getAttribute("dir"), "rtl", "the whole line decides the direction");
    assert.equal(p.querySelector("[data-live-clip]")?.getAttribute("dir"), "ltr");
  } finally {
    await unmount();
  }
});

void it("keeps dunder names in the live line", () => {
  assert.equal(lastLine("Open __init__.py"), "Open __init__.py");
  assert.equal(lastLine("Run __main__ now, **then** `test`"), "Run __main__ now, then test");
});

void it("keeps the live row and folds it shut when Pi restarts its thinking block and empties it", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    await render({ thinking: [live("Plan it.")] });
    const row = liveRows(host)[0];
    assert.equal(row?.getAttribute("aria-expanded"), "true", host.innerHTML);
    await render({ thinking: [live("")] });
    const rows = liveRows(host);
    assert.equal(rows.length, 1, host.innerHTML);
    assert.ok(rows[0] === row, "the same row stays, it does not unmount");
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "false", "its Reveal closes");
    assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
    await render({ thinking: [live("New plan.")] });
    assert.ok(liveRows(host)[0] === row, "new text opens the same row again");
    assert.equal(host.querySelector("[data-live-reasoning]")?.textContent, "New plan.");
  } finally {
    await unmount();
  }
});

void it("reads a line's direction from its first letter", () => {
  // Syriac, from code points.
  assert.equal(rtlText(String.fromCharCode(0x72b, 0x720, 0x721)), true);
  assert.equal(rtlText(String.fromCodePoint(0x10900)), true, "Phoenician, an RTL supplementary plane");
  assert.equal(rtlText(`${HEBREW} world`), true);
  assert.equal(rtlText(`… 42 hello ${HEBREW}`), false);
  assert.equal(rtlText("123"), false);
});

void it("announces Thinking once to a screen reader while the live row shows", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    await render({ thinking: [live("One.")] });
    const status = host.querySelector('[role="status"]');
    assert.equal(status?.textContent, "shared.agent.thinking", host.innerHTML);
    await render({ thinking: [live("One.\nTwo.")] });
    assert.ok(host.querySelector('[role="status"]') === status, "new tokens do not announce again");
    assert.equal(status?.textContent, "shared.agent.thinking");
  } finally {
    await unmount();
  }
});

/** Waits out a finished row's close motion, after which it joins its neighbors. */
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 350)));

/** The exploration groups ("Exploring" while live, "Explored" after). */
function exploreGroups(host: HTMLElement): Element[] {
  return [...host.querySelectorAll("button[aria-expanded]")].filter((b) => /xplor/.test(b.textContent ?? ""));
}

// Codex groups a turn the same way while it runs and after it ends: the
// reasoning between two reads stays inside the one run, so nothing moves when
// the turn ends.
void it("keeps a finished row between two reads inside one run while the turn runs, with no jump at the end", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const kind = (c: Call) => (c.id.startsWith("read") ? "read" : "edit");
    const readA = { call: call("read-a"), isRetry: false, index: 0 };
    await render({ thinking: [live("Now read B.", 1)], steps: [readA], stepKind: kind });
    assert.equal(liveRows(host).length, 1, host.innerHTML);
    const row = liveRows(host)[0];
    const readB = { call: call("read-b", "running"), isRetry: false, index: 1 };
    await render({
      thinking: [segment("Now read B.", 1, { streaming: true })],
      steps: [readA, readB],
      stepKind: kind,
    });
    assert.ok(thoughtRows(host)[0] === row, "the row keeps its node while it folds shut");
    assert.equal(row!.getAttribute("aria-expanded"), "false");
    await settle();
    assert.equal(exploreGroups(host).length, 1, `one run while the turn runs: ${host.innerHTML}`);
    assert.equal(exploreGroups(host)[0]!.getAttribute("aria-expanded"), "false", "a row nobody opened joins a closed group");
    await render({
      thinking: [segment("Now read B.", 1)],
      steps: [readA, { ...readB, call: call("read-b") }],
      stepKind: kind,
      streaming: false,
      durationMs: 5_000,
    });
    await openTurn(host);
    assert.equal(exploreGroups(host).length, 1, `the same one run after the end: ${host.innerHTML}`);
  } finally {
    await unmount();
  }
});

void it("joins a finished row to the row before it while the turn runs, as after the end", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const renderStep = (c: Call) => (c.id === "ask" ? null : <span data-step={c.id}>{c.id}</span>);
    const ask = { call: call("ask"), isRetry: false, index: 0, card: true };
    const first = segment("First.", 0, { streaming: true });
    await render({ thinking: [first, live("Second.", 1)], steps: [ask], renderStep });
    const row = liveRows(host)[0];
    assert.ok(row, host.innerHTML);
    // The reader closes and opens the live row: an explicit open choice.
    await act(async () => (row as HTMLButtonElement).click());
    await act(async () => (row as HTMLButtonElement).click());
    const edit = { call: call("edit-b", "running"), isRetry: false, index: 1 };
    await render({
      thinking: [first, segment("Second.", 1, { streaming: true })],
      steps: [ask, edit],
      renderStep,
    });
    assert.equal(thoughtRows(host).length, 2, "apart while it folds shut");
    assert.ok(thoughtRows(host)[1] === row, "the row keeps its node while it folds shut");
    await settle();
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, `the rows join while the turn runs: ${host.innerHTML}`);
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "true", "the reader's open choice holds");
    await render({
      thinking: [segment("First.", 0), segment("Second.", 1)],
      steps: [ask, { ...edit, call: call("edit-b") }],
      renderStep,
      streaming: false,
      durationMs: 5_000,
    });
    await openTurn(host);
    assert.equal(thoughtRows(host).length, 1, "the same one row after the end");
  } finally {
    await unmount();
  }
});

void it("streams the new turn's live row after a steer, with the old turn's row folded", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    await render({ thinking: [live("Old plan.")] });
    await render({
      earlier: [{ thinking: [segment("Old plan.", 0)], steps: [], answer: null }],
      thinking: [live("New plan.")],
    });
    assert.equal(liveRows(host).length, 1, host.innerHTML);
    assert.equal(liveRows(host)[0]!.getAttribute("aria-expanded"), "true", "the new live row stands open");
    assert.equal(host.querySelector("[data-live-reasoning]")?.textContent, "New plan.");
    const old = thoughtRows(host);
    assert.equal(old.length, 1, host.innerHTML);
    assert.equal(old[0]!.getAttribute("aria-expanded"), "false", "the old turn's row is folded");
  } finally {
    await unmount();
  }
});

void it("keeps a row the reader opened in a turn with no tools when the answer starts", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    await render({ thinking: [live("Weigh it.")] });
    const row = liveRows(host)[0] as HTMLButtonElement;
    await act(async () => row.click());
    await act(async () => row.click());
    await render({ thinking: [segment("Weigh it.", 0, { streaming: true })], answering: true });
    // A folded row leaves the DOM, so a row here is one whose fold stays open.
    const rows = thoughtRows(host);
    assert.equal(rows.length, 1, "the row stays, not folded away");
    assert.equal(rows[0]!.getAttribute("aria-expanded"), "true", "the reader's open choice wins");
  } finally {
    await unmount();
  }
});

void it("opens a standalone row while it streams and closes it when it ends", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const show = (endedAt: number | null) =>
    act(async () => {
      root.render(
        <ThinkingSection compact thinking={{ reasoning: "One.\nTwo.", startedAt: 1_500, endedAt, streaming: true }} />,
      );
    });
  try {
    await show(null);
    const button = host.querySelector("button")!;
    assert.equal(button.getAttribute("aria-expanded"), "true", "with no parent, the row still opens while live");
    assert.equal(host.querySelector("[data-live-reasoning]")?.textContent, "Two.");
    await show(1_800);
    assert.equal(button.getAttribute("aria-expanded"), "false", "it closes when the stretch ends");
    await act(async () => button.click());
    assert.ok(host.textContent?.includes("One."), "a click opens the full reasoning");
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

void it("opens the exploration group that takes in a row the reader opened", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const kind = (c: Call) => (c.id.startsWith("read") ? "read" : "edit");
    const readA = { call: call("read-a"), isRetry: false, index: 0 };
    await render({ thinking: [live("Now read B.", 1)], steps: [readA], stepKind: kind });
    const row = liveRows(host)[0] as HTMLButtonElement;
    await act(async () => row.click());
    await act(async () => row.click());
    const readB = { call: call("read-b", "running"), isRetry: false, index: 1 };
    await render({
      thinking: [segment("Now read B.", 1, { streaming: true })],
      steps: [readA, readB],
      stepKind: kind,
    });
    await settle();
    const groups = exploreGroups(host);
    assert.equal(groups.length, 1, host.innerHTML);
    assert.equal(groups[0]!.getAttribute("aria-expanded"), "true", "the group opens for the open row");
    assert.equal(thoughtRows(host)[0]?.getAttribute("aria-expanded"), "true", "the row stays open inside it");
    await act(async () => (thoughtRows(host)[0] as HTMLButtonElement).click());
    assert.equal(exploreGroups(host)[0]!.getAttribute("aria-expanded"), "true", "closing the row leaves the group open");
  } finally {
    await unmount();
  }
});

// A reply taken back reopens the segment (reopenThinking): the same row goes
// live again and stands open.
void it("reopens a finished row as the same live, open row when its reply is taken back", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    // A step before it gives the turn its header, so the closed row stays in view.
    const steps = [{ call: call("edit-a"), isRetry: false, index: 0 }];
    await render({ thinking: [live("Plan it.", 1)], steps });
    const row = liveRows(host)[0];
    assert.ok(row, host.innerHTML);
    await render({ thinking: [segment("Plan it.", 1, { streaming: true })], steps });
    assert.ok(thoughtRows(host)[0] === row, "it closes as a Thought row");
    assert.equal(row!.getAttribute("aria-expanded"), "false");
    await render({ thinking: [live("Plan it.\nMore.", 1)], steps });
    assert.ok(liveRows(host)[0] === row, "the same row, by the same key");
    assert.equal(row!.getAttribute("aria-expanded"), "true", "it stands open again");
    assert.equal(host.querySelector("[data-live-reasoning]")?.textContent, "More.");
  } finally {
    await unmount();
  }
});

// Headerless, the root hides itself once no row button is left, so the
// answer's gap does not double; with the thinking line, it shows.
void it("hides a headerless turn's root unless a row button is in it", async () => {
  const { host, render, unmount } = liveTurn();
  try {
    const root = () => host.firstElementChild!;
    const hiding = ["hidden", "flex-col", "has-[button]:flex"];
    await render({ thinking: [live("One.")] });
    for (const c of hiding) assert.ok(root().classList.contains(c), `with a live row, ${c}: ${root().className}`);
    await render({ thinking: [segment("One.", 0, { streaming: true }), live("", 0)] });
    assert.ok(!root().classList.contains("hidden"), `the thinking line shows: ${root().className}`);
    assert.ok(root().classList.contains("flex"), root().className);
    await render({ thinking: [segment("One.", 0, { streaming: true })], answering: true });
    for (const c of hiding) assert.ok(root().classList.contains(c), `with no live row, ${c}: ${root().className}`);
  } finally {
    await unmount();
  }
});

/**
 * Polls `done` until it is true or `ms` ends.
 *
 * Returns:
 *   Whether `done` came true in time.
 */
async function waitFor(done: () => boolean, ms: number): Promise<boolean> {
  const end = Date.now() + ms;
  while (!done()) {
    if (Date.now() > end) return false;
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 25)));
  }
  return true;
}

// The live row hands over to the tool it ends into. The thinking line waits
// out a fast tool before it steps aside, so it must not come back for that wait.
void it("shows no thinking line when the live row ends into a running tool", async () => {
  const { host, render, unmount } = liveTurn();
  const lines = () => host.querySelectorAll('[aria-live="polite"]');
  try {
    await render({ thinking: [live("Check it.")] });
    assert.equal(lines().length, 0, host.innerHTML);
    const edit = { call: call("edit-a", "running"), isRetry: false, index: 0 };
    await render({ thinking: [segment("Check it.", 0, { streaming: true })], steps: [edit] });
    assert.equal(lines().length, 0, `no line right after the row ends: ${host.innerHTML}`);
    await settle();
    await settle();
    assert.equal(lines().length, 0, `no line after the settle: ${host.innerHTML}`);
  } finally {
    await unmount();
  }
});

void it("keeps a showing thinking line through a fast tool, and gives way to a slow one", async () => {
  const { host, render, unmount } = liveTurn();
  const lines = () => host.querySelectorAll('[aria-live="polite"]');
  try {
    await render({ thinking: [] });
    assert.equal(lines().length, 1, host.innerHTML);
    await render({
      thinking: [],
      steps: [{ call: call("edit-a", "running"), isRetry: false, index: 0 }],
    });
    assert.equal(lines().length, 1, `the line waits out a fast tool: ${host.innerHTML}`);
    await settle();
    assert.equal(lines().length, 0, `a slow tool takes the line's place: ${host.innerHTML}`);
  } finally {
    await unmount();
  }
});

void it("reads a live row as closed when its text empties under the reader's open choice", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const show = (reasoning: string) =>
    act(async () => {
      root.render(
        <ThinkingSection
          compact
          open
          onOpenChange={() => {}}
          thinking={{ reasoning, startedAt: 1_500, endedAt: null, streaming: true }}
        />,
      );
    });
  try {
    await show("One.");
    assert.equal(
      host.querySelector("button")?.getAttribute("aria-expanded"),
      "true",
      host.innerHTML,
    );
    await show("");
    assert.equal(host.querySelector("[data-live-reasoning]"), null, host.innerHTML);
    assert.equal(
      host.querySelector("button")?.getAttribute("aria-expanded"),
      "false",
      "the closed panel reads as closed",
    );
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

// The other tests skip motion, so a panel shuts at once. Here the motion runs,
// so the closed panel must stay in the DOM for its exit before it unmounts.
void it("runs the Reveal exit when the live row closes by itself", async () => {
  const { host, render, unmount } = liveTurn();
  // The jsdom stub asks for reduced motion, which makes the exit instant.
  initPrefersReducedMotion();
  const reduced = prefersReducedMotion.current;
  prefersReducedMotion.current = false;
  MotionGlobalConfig.skipAnimations = false;
  try {
    await render({ thinking: [live("Check it.")] });
    const edit = { call: call("edit-a", "running"), isRetry: false, index: 0 };
    await render({ thinking: [segment("Check it.", 0, { streaming: true })], steps: [edit] });
    assert.equal(thoughtRows(host)[0]?.getAttribute("aria-expanded"), "false", host.innerHTML);
    assert.ok(host.querySelector("[data-live-reasoning]"), "the line stays while the exit runs");
    // Motion runs on real frames, which a loaded machine can slow down.
    const gone = await waitFor(() => host.querySelector("[data-live-reasoning]") === null, 5_000);
    assert.ok(gone, "the exit ends and the panel unmounts");
  } finally {
    MotionGlobalConfig.skipAnimations = true;
    prefersReducedMotion.current = reduced;
    await unmount();
  }
});

void it("keeps a finished turn's steps open when Settings says so, and a click still folds them", async () => {
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const { host, unmount } = await mount([{ call: call("read-a"), isRetry: false, index: 0 }], {
    plan: "Read the file.",
  });
  const turn = host.querySelector("button[aria-expanded]") as HTMLButtonElement;
  try {
    assert.equal(turn.getAttribute("aria-expanded"), "false", "default: folded");
    await act(async () => setDevicePrefs({ keepStepsOpen: true }));
    assert.equal(turn.getAttribute("aria-expanded"), "true");
    await act(async () => turn.click());
    assert.equal(turn.getAttribute("aria-expanded"), "false");
  } finally {
    await act(async () => setDevicePrefs(DEFAULT_DEVICE_PREFS));
    await unmount();
  }
});

void it("opens finished reasoning when Settings says so, and a click still closes it", async () => {
  const { DEFAULT_DEVICE_PREFS, setDevicePrefs } = await import("@/shared/lib/device-prefs");
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  try {
    await act(async () =>
      root.render(
        <ThinkingSection
          compact
          thinking={{ reasoning: "One.\nTwo.", startedAt: 1_500, endedAt: 1_800, streaming: false }}
        />,
      ),
    );
    const button = host.querySelector("button")!;
    assert.equal(button.getAttribute("aria-expanded"), "false", "default: closed");
    await act(async () => setDevicePrefs({ showThinking: true }));
    assert.equal(button.getAttribute("aria-expanded"), "true");
    assert.ok(host.textContent?.includes("One."));
    await act(async () => button.click());
    assert.equal(button.getAttribute("aria-expanded"), "false");
  } finally {
    await act(async () => setDevicePrefs(DEFAULT_DEVICE_PREFS));
    await act(async () => root.unmount());
    host.remove();
  }
});

// A finished turn does not draw again, so the box must see a row that opens by itself.
void it("fades the end of an open group when a row in it grows past the box", async () => {
  let grow = () => {};
  const observed: Element[] = [];
  const real = globalThis.ResizeObserver;
  globalThis.ResizeObserver = class {
    constructor(callback: () => void) {
      grow = callback;
    }
    observe(element: Element) {
      observed.push(element);
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  const { host, unmount } = await mount([
    { call: call("read-a"), isRetry: false, index: 0 },
    { call: call("read-b"), isRetry: false, index: 1 },
  ]);
  try {
    const row = await openTurn(host);
    const group = [...host.querySelectorAll<HTMLButtonElement>('button[aria-expanded="false"]')];
    assert.ok(group[0] && group[0] !== row);
    await act(async () => group[0]!.click());
    const box = host.querySelector<HTMLElement>(".max-h-56")!;
    assert.equal(box.style.maskImage, "");
    assert.ok(observed.some((element) => element.parentElement === box), "the rows are watched");
    Object.defineProperty(box, "scrollHeight", { configurable: true, value: 400 });
    await act(async () => grow());
    assert.match(box.style.maskImage, /linear-gradient/);
  } finally {
    globalThis.ResizeObserver = real;
    await unmount();
  }
});
