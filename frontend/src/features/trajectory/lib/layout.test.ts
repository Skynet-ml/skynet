import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  collapseGhosts,
  interpolateLayout,
  layoutTrajectory,
  minimizesRun,
  TRAJECTORY_LAYOUT,
} from "./layout.ts";
import type { CandidateMetrics, RejectedMetrics } from "./types.ts";

function candidate(id: string, parent: string | null, iteration: number | null): CandidateMetrics {
  return {
    candidate_id: id,
    parent_id: parent,
    parents_extra: [],
    generation: parent === null ? 0 : 1,
    score: Number(id) / 10,
    per_example: [],
    prompt: {},
    discovered_at_evals: 0,
    iteration,
    timestamp: "",
  };
}

function rejection(id: string, parent: string, iteration: number): RejectedMetrics {
  return {
    rejection_id: id,
    iteration,
    parent_id: parent,
    parent_score: 0,
    proposal_score: 0,
    subsample_size: 0,
    proposal_prompt: {},
    parent_prompt: {},
    subsample_ids: [],
    per_example_parent: [],
    per_example_proposal: [],
  };
}

describe("layoutTrajectory", () => {
  const candidates = [candidate("0", null, null), candidate("1", "0", 1), candidate("2", "0", 3)];

  it("starts a tree of its own for a version whose parent has no node", () => {
    const layout = layoutTrajectory([
      candidate("0", null, null),
      candidate("1", "0", 1),
      candidate("3", "2", 3),
      candidate("4", "3", 4),
      candidate("5", "2", 5),
    ]);
    const places = layout.nodes.map((n) => `${n.x},${n.y}`);
    assert.equal(new Set(places).size, places.length);
    assert.ok(layout.nodes.every((n) => n.x > 0 && n.y > 0));
    assert.deepEqual(
      layout.edges.map((edge) => `${edge.from}>${edge.to}`),
      ["0>1", "3>4"],
    );
  });

  it("gives each rejected proposal its own slot one row below its parent", () => {
    const layout = layoutTrajectory(candidates, [rejection("r1", "0", 2)]);
    const [ghost] = layout.ghosts;
    const byId = new Map(layout.nodes.map((n) => [n.candidate_id, n]));
    const kept1 = byId.get("1");
    const kept2 = byId.get("2");
    assert.ok(ghost && kept1 && kept2);
    assert.equal(ghost.y, kept1.y);
    // Ordered by iteration: candidate 1, then the rejection, then candidate 2.
    assert.equal(ghost.x, kept1.x + TRAJECTORY_LAYOUT.gapX);
    assert.equal(kept2.x, ghost.x + TRAJECTORY_LAYOUT.gapX);
    assert.equal(byId.get("0")?.subtreeWidth, 3);
  });

  it("closes the gap when laid out without rejections", () => {
    const withGhost = layoutTrajectory(candidates, [rejection("r1", "0", 2)]);
    const without = layoutTrajectory(candidates);
    assert.equal(without.ghosts.length, 0);
    assert.ok(without.width < withGhost.width);
  });

  it("drops rejections whose parent is not in the tree", () => {
    const layout = layoutTrajectory(candidates, [rejection("r1", "9", 2)]);
    assert.equal(layout.ghosts.length, 0);
  });
});

describe("rejected toggle morph", () => {
  const candidates = [candidate("0", null, null), candidate("1", "0", 1), candidate("2", "0", 3)];
  const full = layoutTrajectory(candidates, [rejection("r1", "0", 2)]);
  const collapsed = collapseGhosts(full, layoutTrajectory(candidates));

  it("retracts each ghost into its parent in the collapsed layout", () => {
    const [ghost] = collapsed.ghosts;
    const parent = collapsed.nodes.find((n) => n.candidate_id === "0");
    assert.ok(ghost && parent);
    assert.equal(ghost.x, parent.x);
    assert.equal(ghost.y, parent.y);
  });

  it("interpolates positions and bounds, landing exactly on both ends", () => {
    const x = (l: typeof full, id: string) => l.nodes.find((n) => n.candidate_id === id)?.x;
    assert.equal(x(interpolateLayout(full, collapsed, 0), "2"), x(full, "2"));
    assert.equal(x(interpolateLayout(full, collapsed, 1), "2"), x(collapsed, "2"));
    const mid = interpolateLayout(full, collapsed, 0.5);
    assert.equal(mid.width, (full.width + collapsed.width) / 2);
    assert.equal(mid.ghosts[0]?.x, ((full.ghosts[0]?.x ?? 0) + (collapsed.ghosts[0]?.x ?? 0)) / 2);
  });
});

describe("SKY-750 metric direction", () => {
  const candidates = [candidate("5", null, null), candidate("3", "5", 1), candidate("7", "5", 2)];

  it("marks the highest score as the winner by default", () => {
    assert.equal(layoutTrajectory(candidates).winnerId, "7");
  });

  it("marks the lowest score as the winner of a minimize run", () => {
    const layout = layoutTrajectory(candidates, [], true);
    assert.equal(layout.winnerId, "3");
    assert.deepEqual([...layout.spineIds].sort(), ["3", "5"]);
  });

  it("reads the direction from the result or from a candidate event", () => {
    assert.equal(minimizesRun({ blackbox_result: null, progress_events: [] }), false);
    assert.equal(
      minimizesRun({
        blackbox_result: null,
        progress_events: [
          { timestamp: "", event: "candidate", metrics: { direction: "minimize" } },
        ],
      }),
      true,
    );
    assert.equal(
      minimizesRun({
        blackbox_result: { direction: "minimize" } as never,
        progress_events: [],
      }),
      true,
    );
  });
});
