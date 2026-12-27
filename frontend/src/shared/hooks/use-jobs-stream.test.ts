import assert from "node:assert/strict";
import path from "node:path";
import { after, afterEach, beforeEach, it, mock } from "node:test";
import * as React from "react";
import { createJiti } from "jiti";
import { JSDOM } from "jsdom";

// A visual document is a visible one, as in an open browser tab.
const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});
after(() => dom.window.close());
const jiti = createJiti(import.meta.url, {
  jsx: true,
  alias: { "@/": `${path.join(process.cwd(), "src")}/` },
});
const { JobsStreamProvider, useJobsStream } =
  await jiti.import<typeof import("./use-jobs-stream.tsx")>("./use-jobs-stream");
const { getOptimizationCounts, listJobs } =
  await jiti.import<typeof import("../lib/api.ts")>("@/shared/lib/api");
const { createRoot } = await import("react-dom/client");

interface Run {
  optimization_id: string;
  status: string;
  name: string | null;
  log_count: number;
  progress_count: number;
  latest_metrics: Record<string, number>;
}
const run = (id: string, more: Partial<Run> = {}): Run => ({
  optimization_id: id,
  status: "running",
  name: id,
  log_count: 0,
  progress_count: 0,
  latest_metrics: {},
  ...more,
});

let stream: ReadableStreamDefaultController<Uint8Array>;
let streams = 0;
let listReads = 0;
let rounds = 0;
let closeStream = false;
globalThis.fetch = async (input) => {
  if (String(input).endsWith("/optimizations/stream")) {
    streams += 1;
    if (closeStream) return new Response(null, { status: 503 });
    return new Response(
      new ReadableStream<Uint8Array>({ start: (controller) => void (stream = controller) }),
    );
  }
  listReads += 1;
  return Response.json({ items: [], total: 0 });
};
const settle = () =>
  React.act(async () => {
    for (let i = 0; i < 10; i += 1) await new Promise((resolve) => setImmediate(resolve));
  });
async function send(event: string, data: string) {
  stream.enqueue(new TextEncoder().encode(`event: ${event}\ndata: ${data}\n\n`));
  await settle();
}
/** One server tick, 3 s after the one before. */
async function tick(runs: Run[] | object) {
  await React.act(async () => mock.timers.tick(3000));
  await send(
    "message",
    JSON.stringify(Array.isArray(runs) ? { active_jobs: runs, active_count: runs.length } : runs),
  );
}

let unmount = async () => {};
let now = 1_000_000;
/** Mounts one list that reads its rows and its counts on each broadcast, as the Dashboard does. */
async function open(active = true) {
  function List() {
    useJobsStream({
      active,
      onTick: () => {
        rounds += 1;
        void listJobs();
        void getOptimizationCounts();
      },
    });
    return null;
  }
  const root = createRoot(document.createElement("div"));
  unmount = () => React.act(async () => root.unmount());
  await React.act(async () =>
    root.render(React.createElement(JobsStreamProvider, null, React.createElement(List))),
  );
  await settle();
}
beforeEach(() => {
  now += 1_000_000;
  mock.timers.enable({ apis: ["setTimeout", "setInterval", "Date"], now });
  streams = listReads = rounds = 0;
  closeStream = false;
});
afterEach(async () => {
  await unmount();
  mock.timers.reset();
});
/** Opens the list and passes the first tick and its follow-up. */
async function openQuiet() {
  await open();
  await tick([run("a")]);
  await tick([run("a")]);
  assert.equal(rounds, 2);
  rounds = listReads = 0;
}

void it("a quiet minute refetches the lists each 9 s, not each 3 s", async () => {
  await openQuiet();
  for (let i = 1; i <= 20; i += 1) {
    await tick([run("a", { log_count: i, progress_count: i, latest_metrics: { score: i } })]);
  }
  console.log(`list requests in 60 s with no listed change: ${listReads} in ${rounds} rounds`);
  assert.equal(rounds, 6);
  assert.equal(listReads, 12);
});

const changes: [string, Run[]][] = [
  ["a new status", [run("a", { status: "validating" })]],
  ["a new name", [run("a", { name: "renamed" })]],
  ["a new run", [run("b"), run("a")]],
  ["a run that ended", []],
];
for (const [name, next] of changes) {
  void it(`${name} refetches at once and on the next tick`, async () => {
    await openQuiet();
    await tick(next);
    assert.equal(rounds, 1);
    await tick(next);
    assert.equal(rounds, 2);
    await tick(next);
    assert.equal(rounds, 2);
  });
}

void it("a tick that cannot be read refetches", async () => {
  await openQuiet();
  await tick({ active_count: 1 });
  await tick({ active_count: 1 });
  await tick({ active_count: 1 });
  assert.equal(rounds, 3);
});

void it("idle always refetches, because only a list that sees the run end can open the stream again", async () => {
  await openQuiet();
  await tick([]);
  await send("idle", '{"active_count": 0}');
  assert.equal(rounds, 2);
  await send("message", "{}");
  assert.equal(rounds, 2, "the stream is closed");
});

void it("the poll fallback refetches on each cycle", async () => {
  closeStream = true;
  await open();
  for (let i = 0; i < 4; i += 1) await React.act(async () => mock.timers.tick(15_000));
  assert.equal(rounds, 4);
});
