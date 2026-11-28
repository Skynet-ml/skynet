import assert from "node:assert/strict";
import path from "node:path";
import { test } from "node:test";
import { createJiti } from "jiti";

// run-view reads the status helpers through the app's `@/` paths.
const jiti = createJiti(import.meta.url, {
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const { DEFAULT_RUN_VIEW, filterByOwner, isFiltered, mergeRunLists, parseRunView } =
  await jiti.import<typeof import("./run-view.ts")>("./run-view");

type Job = Parameters<typeof mergeRunLists>[0]["mine"][number];
const job = (id: string, created_at: string, source: "local" | "hosted" = "local") =>
  ({ optimization_id: id, created_at, source, status: "success" }) as Job;

test("the shared list adds only runs the caller does not own, newest first", () => {
  const mine = [job("a", "2026-11-03T00:00:00Z"), job("b", "2026-11-01T00:00:00Z")];
  const shared = [job("b", "2026-11-01T00:00:00Z"), job("c", "2026-11-02T00:00:00Z")];
  const { jobs, sharedKeys } = mergeRunLists({ mine, shared });
  assert.deepEqual(jobs.map((j) => j.optimization_id), ["a", "c", "b"]);
  assert.deepEqual([...sharedKeys], ["local:c"]);
});

test("without shared runs the owned list stays as the server sent it", () => {
  const mine = [job("b", "2026-11-01T00:00:00Z"), job("a", "2026-11-03T00:00:00Z")];
  const { jobs } = mergeRunLists({ mine, shared: [] });
  assert.equal(jobs, mine);
});

test("the owner filter keeps all, only owned, or only shared runs", () => {
  const { jobs, sharedKeys } = mergeRunLists({
    mine: [job("a", "2026-11-03T00:00:00Z")],
    // The same id on the hosted side is another run.
    shared: [job("a", "2026-11-02T00:00:00Z", "hosted")],
  });
  const ids = (owner: "all" | "mine" | "shared") =>
    filterByOwner(jobs, sharedKeys, owner).map((j) => `${j.source}:${j.optimization_id}`);
  assert.deepEqual(ids("all"), ["local:a", "hosted:a"]);
  assert.deepEqual(ids("mine"), ["local:a"]);
  assert.deepEqual(ids("shared"), ["hosted:a"]);
});

test("a saved owner filter comes back, an unknown one drops, and it counts as a filter", () => {
  assert.equal(parseRunView(JSON.stringify({ owner: "shared" })).owner, "shared");
  assert.equal(parseRunView(JSON.stringify({ owner: "others" })).owner, "all");
  assert.equal(parseRunView(null).owner, "all");
  assert.equal(isFiltered(DEFAULT_RUN_VIEW), false);
  assert.equal(isFiltered({ ...DEFAULT_RUN_VIEW, owner: "mine" }), true);
});
