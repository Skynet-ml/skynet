import assert from "node:assert/strict";
import path from "node:path";
import { test } from "node:test";
import { createJiti } from "jiti";

// run-view reads the status helpers through the app's `@/` paths.
const jiti = createJiti(import.meta.url, {
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const {
  DEFAULT_RUN_VIEW,
  applyRunView,
  filterByOwner,
  freshPolls,
  isDefaultRunView,
  isFiltered,
  landPages,
  mergeRunLists,
  newlyShownLists,
  pagedLists,
  parseRunView,
  pollLists,
  removeRun,
  streamActive,
} =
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

test("without shared runs the owned list sorts the same way, newest first", () => {
  const mine = [job("b", "2026-11-01T00:00:00Z"), job("a", "2026-11-03T00:00:00Z")];
  const { jobs } = mergeRunLists({ mine, shared: [] });
  assert.deepEqual(jobs.map((j) => j.optimization_id), ["a", "b"]);
});

test("a later page of one list adds rows only below the rows already shown", () => {
  const firstMine = [job("m1", "2026-11-10T00:00:00Z"), job("m2", "2026-11-08T00:00:00Z")];
  const shared = [job("s1", "2026-11-09T00:00:00Z"), job("s2", "2026-11-01T00:00:00Z")];
  const first = mergeRunLists({ mine: firstMine, shared }, { mine: true, shared: false });
  // s2 is older than the last loaded owned row, and the owned list has more pages.
  assert.deepEqual(first.jobs.map((j) => j.optimization_id), ["m1", "s1", "m2"]);

  const mine = [...firstMine, job("m3", "2026-11-05T00:00:00Z")];
  const next = mergeRunLists({ mine, shared }, { mine: false, shared: false });
  const ids = next.jobs.map((j) => j.optimization_id);
  assert.deepEqual(ids.slice(0, first.jobs.length), first.jobs.map((j) => j.optimization_id));
  assert.deepEqual(ids, ["m1", "s1", "m2", "m3", "s2"]);
});

test("a poll reads only the lists the owner filter shows", () => {
  assert.deepEqual(pollLists("all", false), { mine: true, shared: true });
  assert.deepEqual(pollLists("mine", false), { mine: true, shared: false });
  assert.deepEqual(pollLists("shared", false), { mine: false, shared: true });
  // An active owned run keeps the Dashboard badge live.
  assert.deepEqual(pollLists("shared", true), { mine: true, shared: true });
});

test("only a polled list keeps the live stream open", () => {
  assert.equal(streamActive("mine", false, true), false);
  assert.equal(streamActive("all", false, true), true);
  assert.equal(streamActive("shared", false, true), true);
  assert.equal(streamActive("mine", true, false), true);
  assert.equal(streamActive("all", false, false), false);
});

test("a deleted run stays out when a later page lands on the loaded rows", () => {
  const before = { mine: [job("x", "2026-11-03T00:00:00Z"), job("y", "2026-11-02T00:00:00Z")], shared: [] };
  const after = removeRun(before, "x");
  assert.deepEqual(after.mine.map((j) => j.optimization_id), ["y"]);
  const landed = landPages(after, ["mine"], [{ items: [job("z", "2026-11-01T00:00:00Z")], totals: { local: 2, hosted: null } }]);
  assert.deepEqual(landed?.lists.mine.map((j) => j.optimization_id), ["y", "z"]);
});

test("a poll drops only the lists that a loadMore page grew while it ran", () => {
  const results = { mine: "mine rows", shared: "shared rows" };
  assert.deepEqual(freshPolls(results, { mine: 0, shared: 0 }, { mine: 0, shared: 0 }), results);
  assert.deepEqual(freshPolls(results, { mine: 0, shared: 2 }, { mine: 1, shared: 2 }), {
    mine: null,
    shared: "shared rows",
  });
  assert.deepEqual(freshPolls({ mine: null, shared: "shared rows" }, { mine: 0, shared: 0 }, { mine: 0, shared: 1 }), {
    mine: null,
    shared: null,
  });
});

test("a new owner filter reads at once only the lists the old filter's polls skipped", () => {
  assert.deepEqual(newlyShownLists("mine", "shared", false), { mine: false, shared: true });
  assert.deepEqual(newlyShownLists("mine", "all", false), { mine: false, shared: true });
  assert.deepEqual(newlyShownLists("shared", "mine", false), { mine: true, shared: false });
  assert.equal(newlyShownLists("all", "mine", false), null);
  assert.equal(newlyShownLists("mine", "mine", false), null);
  // An active owned run kept the owned list live under "shared".
  assert.equal(newlyShownLists("shared", "mine", true), null);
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

test("only shown lists with more pages page, so a hidden list never holds back shown rows", () => {
  assert.deepEqual(pagedLists("all", { mine: false, shared: false }), { mine: true, shared: true });
  assert.deepEqual(pagedLists("mine", { mine: false, shared: false }), { mine: true, shared: false });
  assert.deepEqual(pagedLists("shared", { mine: false, shared: false }), { mine: false, shared: true });
  assert.deepEqual(pagedLists("all", { mine: true, shared: false }), { mine: false, shared: true });

  // "Mine" with all own runs loaded keeps an old own run, though shared has more pages.
  const mine = [job("m1", "2026-11-10T00:00:00Z"), job("old", "2026-10-01T00:00:00Z")];
  const shared = [job("s1", "2026-11-09T00:00:00Z")];
  const { jobs, sharedKeys } = mergeRunLists({ mine, shared }, pagedLists("mine", { mine: true, shared: false }));
  assert.deepEqual(filterByOwner(jobs, sharedKeys, "mine").map((j) => j.optimization_id), ["m1", "old"]);
});

test("a page that fails changes nothing, and a page that lands adds its rows", () => {
  const prev = { mine: [job("m1", "2026-11-10T00:00:00Z")], shared: [] as Job[] };
  assert.equal(landPages(prev, ["mine", "shared"], [null, null]), null);

  const landed = landPages(prev, ["mine", "shared"], [
    null,
    { items: [job("s1", "2026-11-09T00:00:00Z")], totals: { local: 1, hosted: null } },
  ]);
  assert.ok(landed);
  assert.equal(landed.lists.mine, prev.mine);
  assert.deepEqual(landed.lists.shared.map((j) => j.optimization_id), ["s1"]);
  assert.deepEqual(landed.done, { shared: true });
});

test("keeps loaded pinned and active rows that are older than another list's last row", () => {
  const pinned = { ...job("p", "2026-10-01T00:00:00Z"), pinned: true } as Job;
  const running = { ...job("r", "2026-10-02T00:00:00Z"), status: "running" } as Job;
  const mine = [job("m", "2026-11-27T00:00:00Z"), pinned, running, job("old", "2026-10-03T00:00:00Z")];
  const shared = [job("s1", "2026-11-26T00:00:00Z"), job("s2", "2026-11-25T00:00:00Z")];
  const { jobs } = mergeRunLists({ mine, shared }, { mine: false, shared: true });
  // "old" waits for the shared list's next page; the pinned and the running row do not.
  assert.deepEqual(jobs.map((j) => j.optimization_id), ["m", "s1", "s2", "r", "p"]);
});

test("a stored organize choice comes back; an old view without one reads as Recent", () => {
  assert.equal(DEFAULT_RUN_VIEW.organize, "recent");
  assert.equal(parseRunView(JSON.stringify({ organize: "workspace" })).organize, "workspace");
  assert.equal(parseRunView(JSON.stringify({ organize: "folder" })).organize, "recent");
  assert.deepEqual(parseRunView(JSON.stringify({ owner: "mine", sort: "name" })), {
    ...DEFAULT_RUN_VIEW,
    owner: "mine",
    sort: "name",
    direction: "asc",
  });
  assert.equal(isFiltered({ ...DEFAULT_RUN_VIEW, organize: "workspace" }), false);
});

test("a stored view from the folder grouping reads as the default view", () => {
  const stored = JSON.stringify({ group: "folder", sort: "recent" });
  assert.deepEqual(parseRunView(stored), DEFAULT_RUN_VIEW);
  assert.deepEqual(parseRunView(JSON.stringify({ group: "none", sort: "name" })), {
    ...DEFAULT_RUN_VIEW,
    sort: "name",
    direction: "asc",
  });
});

test("the sort direction orders names both ways; dates stay newest first", () => {
  const runs = [
    { optimization_id: "b", name: "Beta", status: "success", created_at: "2026-01-03T00:00:00Z" },
    { optimization_id: "a", name: "Alpha", status: "success", created_at: "2026-01-02T00:00:00Z" },
    { optimization_id: "c", name: "Gamma", status: "success", created_at: "2026-01-01T00:00:00Z" },
  ];
  const ids = (view: object) =>
    applyRunView([...runs], { ...DEFAULT_RUN_VIEW, ...view }).map((j) => j.optimization_id);
  assert.deepEqual(ids({}), ["b", "a", "c"]);
  assert.deepEqual(ids({ sort: "name", direction: "asc" }), ["a", "b", "c"]);
  assert.deepEqual(ids({ sort: "name", direction: "desc" }), ["c", "b", "a"]);
  assert.equal(parseRunView(JSON.stringify({ sort: "name", direction: "desc" })).direction, "desc");
  // A view stored when dates had a direction: the server order is newest first.
  assert.equal(
    parseRunView(JSON.stringify({ sort: "recent", direction: "asc" })).direction,
    "desc",
  );
});

test("only the untouched view counts as the default", () => {
  assert.equal(isDefaultRunView(DEFAULT_RUN_VIEW), true);
  assert.equal(isDefaultRunView({ ...DEFAULT_RUN_VIEW, direction: "asc" }), false);
  assert.equal(isDefaultRunView({ ...DEFAULT_RUN_VIEW, owner: "shared" }), false);
});
