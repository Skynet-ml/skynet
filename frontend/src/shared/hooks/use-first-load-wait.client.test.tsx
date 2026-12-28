/*
 * The wait of a first read runs from the real start of that read.
 * use-first-load-wait.render.test.ts runs this file through jiti.
 */
import assert from "node:assert/strict";
import { after, afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { createRoot } = await import("react-dom/client");
const { resetLayoutHintsForTests } = await import("@/shared/lib/layout-hint");
const { expectedWait } = await import("@/shared/lib/wait-estimate");
const { timedRead, useFirstLoadWait } = await import("./use-first-load-wait");
after(() => dom.window.close());

let now = 0;
let root: ReturnType<typeof createRoot>;
beforeEach(() => {
  now = 0;
  mock.timers.enable({ apis: ["setInterval", "Date"], now: 1_000_000 });
  mock.method(performance, "now", () => now);
  root = createRoot(document.createElement("div"));
});
afterEach(async () => {
  await React.act(async () => root.unmount());
  mock.timers.reset();
  mock.restoreAll();
  localStorage.clear();
  resetLayoutHintsForTests();
});
const pass = (ms: number) =>
  React.act(async () => {
    now += ms;
    mock.timers.tick(ms);
  });

function Probe(props: { resource: string; loading: boolean; failed?: boolean }) {
  useFirstLoadWait(props.resource, props.loading, props.failed ?? false);
  return null;
}
const show = (resource: string, loading: boolean, failed = false) =>
  React.act(async () =>
    root.render(<Probe resource={resource} loading={loading} failed={failed} />),
  );
const near = (value: number | null, want: number) =>
  assert.ok(value !== null && Math.abs(value - want) < 600, `${value} is not about ${want}`);

void test("a tab that joins a read teaches the whole time of the read", async () => {
  let end = () => {};
  void timedRead("joined", () => new Promise<void>((done) => (end = done)))();
  await pass(4000);
  await show("joined", true);
  await pass(2000);
  await React.act(async () => end());
  await show("joined", false);
  near(expectedWait("first-load:joined"), 6000);
});

void test("a read with an unknown start teaches nothing", async () => {
  await show("unseen", true);
  await pass(4000);
  await show("unseen", false);
  assert.equal(expectedWait("first-load:unseen"), null);
});

void test("a read that failed teaches nothing, and the next one counts from its own start", async () => {
  await timedRead("again", () => Promise.reject(new Error("down")))().catch(() => undefined);
  await show("again", false, true);
  await pass(60_000);
  void timedRead("again", () => new Promise<void>(() => {}))();
  await show("again", true);
  await pass(3000);
  await show("again", false);
  near(expectedWait("first-load:again"), 3000);
});
