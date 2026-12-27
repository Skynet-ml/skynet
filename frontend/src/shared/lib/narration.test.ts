import assert from "node:assert/strict";
import { test } from "node:test";

import { appendNarration, groupByNarration } from "./narration.ts";
import { interleaveThinking, joinExploration } from "./thinking-segments.ts";

type Step = { index: number; card?: boolean; status?: string };
type Seg = { toolsBefore: number; reasoning: string };

const step = (index: number, extra: Partial<Step> = {}): Step => ({ index, ...extra });
const seg = (toolsBefore: number): Seg => ({ toolsBefore, reasoning: `t${toolsBefore}` });
// The pieces TurnActivity lays out before it groups them.
const lay = (segments: Seg[], steps: Step[]) =>
  joinExploration(interleaveThinking(segments, steps), () => false);

test("commentary continues its part until a tool call starts a new one", () => {
  let parts = appendNarration([], "Let me ", 0);
  parts = appendNarration(parts, "look.", 0);
  parts = appendNarration(parts, "Now the tests.", 2);
  assert.deepEqual(parts, [
    { text: "Let me look.", toolsBefore: 0 },
    { text: "Now the tests.", toolsBefore: 2 },
  ]);
});

test("a replacing chunk rewrites the tail of the last part, also after a call", () => {
  const parts = appendNarration([{ text: "Reading fi", toolsBefore: 0 }], "files", 1, 2);
  assert.deepEqual(parts, [{ text: "Reading files", toolsBefore: 0 }]);
});

test("each part heads the steps after it, up to the next part", () => {
  const steps = [step(0), step(1), step(2), step(3), step(4)];
  const out = groupByNarration(lay([], steps), [
    { text: "Let me look around.", toolsBefore: 0 },
    { text: "Now I run the tests.", toolsBefore: 3 },
  ]);
  assert.deepEqual(out, [
    {
      kind: "narrated",
      text: "Let me look around.",
      toolsBefore: 0,
      steps: steps.slice(0, 3),
      thinking: [],
    },
    {
      kind: "narrated",
      text: "Now I run the tests.",
      toolsBefore: 3,
      steps: steps.slice(3),
      thinking: [],
    },
  ]);
});

test("the last group holds the running step, and a part with no step yet is a header alone", () => {
  const running = step(1, { status: "running" });
  const out = groupByNarration(lay([], [step(0), running]), [
    { text: "Checking.", toolsBefore: 0 },
  ]);
  assert.equal(out.length, 1);
  assert.deepEqual(out[0], {
    kind: "narrated",
    text: "Checking.",
    toolsBefore: 0,
    steps: [step(0), running],
    thinking: [],
  });

  // Codex streams its commentary before the call it leads to.
  const live = groupByNarration(lay([], [step(0)]), [
    { text: "Checking.", toolsBefore: 0 },
    { text: "Next, the build.", toolsBefore: 1 },
  ]);
  assert.deepEqual(live.at(-1), {
    kind: "narrated",
    text: "Next, the build.",
    toolsBefore: 1,
    steps: [],
    thinking: [],
  });
});

test("the answer is no piece, so only narration and steps form the groups", () => {
  // The reply streams into the message's content; only commentary becomes narration.
  const out = groupByNarration(lay([], [step(0)]), [{ text: "Looking.", toolsBefore: 0 }]);
  assert.deepEqual(
    out.map((p) => p.kind),
    ["narrated"],
  );
});

test("a card stays on its own and ends the group; the steps after it are headerless", () => {
  const card = step(1, { card: true });
  const out = groupByNarration(lay([], [step(0), card, step(2)]), [
    { text: "Planning.", toolsBefore: 0 },
  ]);
  assert.deepEqual(out, [
    { kind: "narrated", text: "Planning.", toolsBefore: 0, steps: [step(0)], thinking: [] },
    { kind: "card", step: card },
    { kind: "steps", steps: [step(2)] },
  ]);
});

test("thinking inside a group stays at its place, and thinking before a part joins that part", () => {
  const out = groupByNarration(lay([seg(1), seg(2)], [step(0), step(1), step(2)]), [
    { text: "First.", toolsBefore: 0 },
    { text: "Second.", toolsBefore: 2 },
  ]);
  assert.deepEqual(out, [
    {
      kind: "narrated",
      text: "First.",
      toolsBefore: 0,
      steps: [step(0), step(1)],
      thinking: [{ before: 1, segment: seg(1) }],
    },
    {
      kind: "narrated",
      text: "Second.",
      toolsBefore: 2,
      steps: [step(2)],
      thinking: [{ before: 0, segment: seg(2) }],
    },
  ]);
});

test("steps before the first part keep their headerless burst", () => {
  const out = groupByNarration(lay([seg(0)], [step(0), step(1), step(2)]), [
    { text: "Now edit.", toolsBefore: 2 },
  ]);
  assert.deepEqual(out, [
    { kind: "thinking", segment: seg(0) },
    { kind: "steps", steps: [step(0), step(1)] },
    { kind: "narrated", text: "Now edit.", toolsBefore: 2, steps: [step(2)], thinking: [] },
  ]);
});

test("a turn with tools and no narration keeps its pieces as they were", () => {
  const pieces = lay([seg(0), seg(2)], [step(0), step(1), step(2)]);
  assert.deepEqual(groupByNarration(pieces, []), pieces);
  assert.deepEqual(groupByNarration(pieces, [{ text: "  ", toolsBefore: 0 }]), pieces);
});
