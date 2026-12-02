import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  canReplay,
  candidateAgent,
  candidateWindow,
  diffBase,
  drawerWidthDefault,
  elapsedSince,
  firstLine,
  inWindow,
  isStaleRequest,
  passedWindow,
  opensFileBrowser,
  replayHidesFiles,
  stepSpans,
  thinkingMs,
  windowSteps,
  shortTreeId,
  stepCategory,
  replayCandidates,
} from "./replay.ts";

describe("replay position", () => {
  it("drops a response once a later load started", () => {
    assert.equal(isStaleRequest(3, 3), false);
    assert.equal(isStaleRequest(2, 3), true);
  });

  it("shortens a tree id to 12 characters", () => {
    assert.equal(shortTreeId("a".repeat(64)), "a".repeat(12));
  });
});

describe("replay steps", () => {
  it("sorts steps by what they did", () => {
    assert.equal(stepCategory({ kind: "model", call: null }), "model");
    assert.equal(stepCategory({ kind: "command", call: "evaluate" }), "call");
    assert.equal(stepCategory({ kind: "command", call: "room" }), "call");
    assert.equal(stepCategory({ kind: "command", call: null }), "command");
  });

  it("titles a step by its first line with content", () => {
    assert.equal(firstLine("\n  ls -la \nmore"), "ls -la");
    assert.equal(firstLine(null), "");
    assert.equal(firstLine("abcdef", 4), "abc…");
  });

  it("compares a tree with the last earlier tree only when it changed", () => {
    const steps = [
      { tree_id: "a", call: null },
      { tree_id: null, call: null },
      { tree_id: "b", call: null },
      { tree_id: "b", call: null },
    ];
    assert.equal(diffBase(steps, 0), null);
    assert.equal(diffBase(steps, 1), null);
    assert.equal(diffBase(steps, 2), "a");
    assert.equal(diffBase(steps, 3), null);
  });

  it("skips the empty tree of a tool call", () => {
    const steps = [
      { tree_id: "T1", call: null },
      { tree_id: "EMPTY", call: "evaluate" },
      { tree_id: "T2", call: null },
      { tree_id: "EMPTY", call: "room" },
      { tree_id: "T2", call: null },
    ];
    assert.equal(diffBase(steps, 1), null);
    assert.equal(diffBase(steps, 2), "T1");
    assert.equal(diffBase(steps, 3), null);
    assert.equal(diffBase(steps, 4), null);
  });

  it("spans each step from the end of the step before it", () => {
    const ends = ["2026-01-01T00:00:05Z", "2026-01-01T00:00:35Z", "2026-01-01T00:00:30Z", "bad"];
    assert.deepEqual(stepSpans(ends, "2026-01-01T00:00:00Z"), [
      { start: "2026-01-01T00:00:00Z", ms: 5000 },
      { start: "2026-01-01T00:00:05Z", ms: 30000 },
      { start: "2026-01-01T00:00:35Z", ms: 0 },
      { start: "2026-01-01T00:00:30Z", ms: 0 },
    ]);
  });

  it("thinks before a message streams, and ends the stream with the step", () => {
    assert.equal(thinkingMs(10_000, 500), 8000);
    assert.equal(thinkingMs(1000, 500), 0);
    assert.equal(thinkingMs(1000, 0), 1000);
  });

  it("shows the time since the first step", () => {
    assert.equal(elapsedSince("2026-01-01T00:00:00Z", "2026-01-01T00:03:05Z"), "3:05");
    assert.equal(elapsedSince("2026-01-01T00:00:00Z", "2026-01-01T01:00:09Z"), "1:00:09");
  });
});

describe("candidate window", () => {
  const candidates = [
    { candidate_id: "0", timestamp: "2026-01-01T00:10:00Z", prompt: { current_candidate: "t0" } },
    { candidate_id: "1", timestamp: "2026-01-01T00:20:00Z", prompt: {} },
  ];

  it("runs from the candidate before to the candidate's own event", () => {
    assert.deepEqual(candidateWindow(candidates, "1", "1"), {
      label: "1",
      after: "2026-01-01T00:10:00Z",
      until: "2026-01-01T00:20:00Z",
      treeId: null,
      lane: null,
    });
    assert.equal(candidateWindow([{ ...candidates[1]!, lane: "explore-gepa" }], "1", "1")!.lane, "explore-gepa");
    assert.equal(candidateWindow(candidates, "9", "9"), null);
  });

  it("takes the steps in the window or on the candidate's tree", () => {
    const first = candidateWindow(candidates, "0", "0")!;
    const second = candidateWindow(candidates, "1", "1")!;
    const step = (created_at: string, tree_id: string | null = null) => ({ created_at, tree_id });
    assert.equal(inWindow(step("2026-01-01T00:05:00Z"), first), true);
    assert.equal(inWindow(step("2026-01-01T00:10:01Z"), first), true);
    assert.equal(inWindow(step("2026-01-01T00:10:05Z"), first), false);
    assert.equal(inWindow(step("2026-01-01T00:15:00Z", "t0"), first), false);
    assert.equal(inWindow(step("2026-01-01T00:10:00Z"), second), false);
    assert.equal(inWindow(step("2026-01-01T00:15:00Z"), second), true);
  });

  it("takes an earlier step on the candidate's tree, but not the next candidate's steps on it", () => {
    const window = { label: "1", after: "2026-01-01T00:10:00Z", until: "2026-01-01T00:20:00Z", treeId: "t1", lane: null };
    const step = (created_at: string) => ({ created_at, tree_id: "t1" });
    assert.equal(inWindow(step("2026-01-01T00:05:00Z"), window), true);
    // The next candidate reads the files (cat, pytest) on this tree before its first edit.
    assert.equal(inWindow(step("2026-01-01T00:25:00Z"), window), false);
  });

  it("compares the window's first write with the tree before the window", () => {
    const window = { label: "1", after: "2026-01-01T00:10:00Z", until: "2026-01-01T00:20:00Z", treeId: null, lane: null };
    const loaded = [
      { created_at: "2026-01-01T00:05:00Z", tree_id: "T1", call: null },
      { created_at: "2026-01-01T00:10:00Z", tree_id: "EMPTY", call: "evaluate" },
      { created_at: "2026-01-01T00:12:00Z", tree_id: "T2", call: null },
    ];
    const { steps, bases } = windowSteps(loaded, window);
    assert.deepEqual(steps, [loaded[2]]);
    assert.deepEqual(bases, ["T1"]);
  });

  it("knows the window is loaded once a step is past its end", () => {
    const first = candidateWindow(candidates, "0", "0")!;
    assert.equal(passedWindow([], first), false);
    assert.equal(passedWindow([{ created_at: "2026-01-01T00:09:00Z" }], first), false);
    assert.equal(passedWindow([{ created_at: "2026-01-01T00:11:00Z" }], first), true);
  });
});

describe("replay candidates", () => {
  it("closes a candidate at each evaluation, with the agent work before it", () => {
    const steps = [
      { kind: "command", call: "evaluate" },
      { kind: "command", call: null },
      { kind: "model", call: null },
      { kind: "command", call: "evaluate" },
      { kind: "command", call: "read_file" },
    ];
    assert.deepEqual(replayCandidates(steps), [
      { work: null },
      { work: { start: 1, end: 3 } },
      { work: { start: 4, end: 5 } },
    ]);
    assert.deepEqual(replayCandidates([]), []);
  });
});

describe("replay agent", () => {
  const agents = [{ agent_id: "loop" }, { agent_id: "loop/explore-gepa" }, { agent_id: "loop/explore-shinka_evolve" }];

  it("reads a lane candidate's steps from its lane's agent", () => {
    assert.equal(candidateAgent(agents, "explore-gepa"), "loop/explore-gepa");
    assert.equal(candidateAgent(agents, "explore-shinka_evolve"), "loop/explore-shinka_evolve");
    assert.equal(candidateAgent(agents, "continue-gepa"), null);
    assert.equal(candidateAgent([{ agent_id: "loop" }, { agent_id: "loop/1" }], "1"), "loop/1");
  });

  it("reads a candidate without a lane from the root agent, else the first agent", () => {
    assert.equal(candidateAgent(agents, null), "loop");
    assert.equal(candidateAgent([{ agent_id: "harness" }], null), "harness");
    assert.equal(candidateAgent([], null), null);
  });
});

describe("replay access", () => {
  it("opens the step log only for the owner of a local run", () => {
    assert.equal(canReplay(false, "local", null), true);
    assert.equal(canReplay(false, "local", "viewer"), false);
    assert.equal(canReplay(false, "local", "editor"), false);
    assert.equal(canReplay(true, "local", null), false);
    assert.equal(canReplay(false, "hosted", null), false);
    assert.equal(canReplay(false, undefined, null), false);
  });
});

describe("drawer width", () => {
  it("opens wide for the file browser and narrow for the replay", () => {
    assert.deepEqual(drawerWidthDefault(true), { key: "app.trajectory.drawer.width.files", px: 1080 });
    assert.deepEqual(drawerWidthDefault(false), { key: "app.trajectory.drawer.width", px: 520 });
  });
});

describe("drawer width for the owner", () => {
  const WIDE = { key: "app.trajectory.drawer.width.files", px: 1080 };
  const NARROW = { key: "app.trajectory.drawer.width", px: 520 };
  it("opens wide when the owner expects no replay steps", () => {
    assert.deepEqual(drawerWidthDefault(opensFileBrowser(true, true, true, false)), WIDE);
  });
  it("stays narrow while the replay loads or shows steps", () => {
    assert.deepEqual(drawerWidthDefault(opensFileBrowser(true, true, true, true)), NARROW);
  });
  it("opens wide for a candidate with no files to hide", () => {
    assert.deepEqual(drawerWidthDefault(opensFileBrowser(true, true, false, true)), WIDE);
  });
  it("opens wide for a viewer who does not own the run", () => {
    assert.deepEqual(drawerWidthDefault(opensFileBrowser(true, false, true, true)), WIDE);
  });
  it("stays narrow for a run with no file browser", () => {
    assert.deepEqual(drawerWidthDefault(opensFileBrowser(false, true, true, false)), NARROW);
    assert.deepEqual(drawerWidthDefault(opensFileBrowser(false, false, true, false)), NARROW);
  });
});

describe("replay files", () => {
  it("hides a repository candidate's files only when the owner has its replay", () => {
    assert.equal(replayHidesFiles(true, true, true), true);
    // A rejected or still-scoring candidate has no replay window.
    assert.equal(replayHidesFiles(true, true, false), false);
    assert.equal(replayHidesFiles(false, true, true), false);
    assert.equal(replayHidesFiles(true, false, true), false);
  });
});
