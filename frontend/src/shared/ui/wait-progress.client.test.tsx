/*
 * Mounts a wait in jsdom and moves the clock.
 * wait-progress.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { afterEach, beforeEach, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/" });
Object.assign(dom.window, { __APP_MESSAGES__: buildActiveCatalog("en") });
let now = 0;
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  localStorage: dom.window.localStorage,
  HTMLElement: dom.window.HTMLElement,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const { act } = React;
const { createRoot } = await import("react-dom/client");
const { useWait } = await import("@/shared/hooks/use-wait");
const { expectedWait, rememberWait } = await import("@/shared/lib/wait-estimate");
const { WaitProgress } = await import("@/shared/ui/wait-progress");

type Options = Parameters<typeof useWait>[0];

function Probe({ options }: { options: Options }) {
  return <WaitProgress wait={useWait(options)} label="Reading" />;
}

let root: ReturnType<typeof createRoot>;
let host: HTMLElement;

async function show(options: Options) {
  await act(async () => root.render(<Probe options={options} />));
}

async function pass(ms: number) {
  now += ms;
  await act(async () => mock.timers.tick(ms));
}

beforeEach(() => {
  now = 0;
  mock.timers.enable({ apis: ["setInterval"] });
  mock.method(performance, "now", () => now);
  dom.window.localStorage.clear();
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  mock.timers.reset();
  mock.restoreAll();
});

void test("a short wait shows nothing and teaches nothing", async () => {
  await show({ key: "short", active: true, typicalMs: 10_000 });
  await pass(500);
  assert.equal(host.textContent, "");
  await show({ key: "short", active: false });
  assert.equal(expectedWait("short"), null);
});

void test("a wait without an estimate shows its elapsed time and no share", async () => {
  await show({ key: "new", active: true });
  await pass(3000);
  assert.match(host.textContent ?? "", /Reading.*3/);
  assert.doesNotMatch(host.textContent ?? "", /%|left/);
});

void test("a finished wait becomes the next estimate", async () => {
  await show({ key: "learned", active: true });
  await pass(20_000);
  await show({ key: "learned", active: false });
  assert.equal(expectedWait("learned"), 20_000);

  await show({ key: "learned", active: true });
  await pass(5000);
  assert.match(host.textContent ?? "", /about 15.*left/);
  await pass(20_000);
  assert.match(host.textContent ?? "", /takes longer than usual/);
  assert.doesNotMatch(host.textContent ?? "", /100%/);
});

void test("a failed wait and a replaced wait teach nothing", async () => {
  await show({ key: "failed", active: true });
  await pass(5000);
  await show({ key: "failed", active: false, failed: true });
  assert.equal(expectedWait("failed"), null);

  await show({ key: "7d", active: true });
  await pass(5000);
  await show({ key: "30d", active: true });
  assert.equal(expectedWait("7d"), null);
  await pass(8000);
  await show({ key: "30d", active: false });
  assert.equal(expectedWait("30d"), 8000);
});

void test("real progress wins over the estimate", async () => {
  rememberWait("measured", 100_000);
  await show({ key: "measured", active: true, measured: { done: 25, total: 100 } });
  await pass(5000);
  assert.match(host.textContent ?? "", /25%/);
  assert.match(host.textContent ?? "", /about 15.*left/);
});

void test("another subject starts the wait again and the first one teaches nothing", async () => {
  await show({ key: "chat", active: true, subject: "a" });
  await pass(5000);
  await show({ key: "chat", active: true, subject: "b" });
  await pass(3000);
  await show({ key: "chat", active: false, subject: "b" });
  assert.equal(expectedWait("chat"), 3000);
});

void test("a view that opens during the work counts from the start of the work", async () => {
  mock.method(Date, "now", () => 60_000 + now);
  await show({ key: "joined", active: true, startedAt: 50_000 });
  await pass(5000);
  assert.match(host.textContent ?? "", /15/);
  await show({ key: "joined", active: false, startedAt: 50_000 });
  assert.equal(expectedWait("joined"), 15_000);
});

void test("a wait with an unknown size does not mix with the time per unit", async () => {
  rememberWait("import", 10_000, 1000);
  await show({ key: "import", active: true, size: null });
  await pass(4000);
  assert.doesNotMatch(host.textContent ?? "", /left|usual/);
  await show({ key: "import", active: false, size: null });
  assert.equal(expectedWait("import", 1000), 10_000);
  await show({ key: "import", active: true, size: null });
  await pass(1000);
  assert.match(host.textContent ?? "", /about 5.*left/);
});
