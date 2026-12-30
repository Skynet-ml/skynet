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
const { OnPageCover } = await import("@/shared/lib/page-visible");
const { PageCover } = await import("@/shared/ui/page-cover");
const { LoadingState } = await import("@/shared/ui/loading-state");
const { Spinner } = await import("@/shared/ui/spinner");

type Options = Parameters<typeof useWait>[0];

function Probe({ options }: { options: Options }) {
  return <WaitProgress wait={useWait(options)} label="Reading" />;
}

/** Put the window on screen or hide it, as the user would. */
async function setVisible(visible: boolean) {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value: visible ? "visible" : "hidden",
  });
  await act(async () => document.dispatchEvent(new dom.window.Event("visibilitychange")));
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
  mock.timers.enable({ apis: ["setInterval", "setTimeout"] });
  mock.method(performance, "now", () => now);
  dom.window.localStorage.clear();
  host = document.body.appendChild(document.createElement("div"));
  root = createRoot(host);
});

afterEach(async () => {
  await setVisible(true);
  await act(async () => root.unmount());
  host.remove();
  mock.timers.reset();
  mock.restoreAll();
});

void test("a wait with no slow history keeps its skeleton for 5 seconds", async () => {
  await show({ key: "slow", active: true, typicalMs: 2000 });
  await pass(4500);
  assert.equal(host.textContent, "");
  await pass(500);
  assert.match(host.textContent ?? "", /Reading/);
});

void test("a wait shows at once when the last waits were slow, until they get fast", async () => {
  const load = { key: "slow" };
  await show({ ...load, active: true });
  await pass(8000);
  await show({ ...load, active: false });

  await show({ ...load, active: true });
  assert.match(host.textContent ?? "", /Reading/);
  await pass(300);
  await show({ ...load, active: false });
  assert.equal(expectedWait("slow"), 300);

  await show({ ...load, active: true });
  assert.equal(host.textContent, "");
});

void test("a wait without an estimate shows its elapsed time and no share", async () => {
  await show({ key: "new", active: true });
  await pass(6000);
  assert.match(host.textContent ?? "", /Reading.*6/);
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
  await pass(6000);
  assert.doesNotMatch(host.textContent ?? "", /left|usual/);
  await show({ key: "import", active: false, size: null });
  assert.equal(expectedWait("import", 1000), 10_000);
  await show({ key: "import", active: true, size: null });
  await pass(1000);
  assert.match(host.textContent ?? "", /about 5.*left/);
});

void test("a slow load takes the place of its skeleton with a ring over the line", async () => {
  function Area({ options }: { options: Options }) {
    return (
      <div className="relative">
        <p />
        <WaitProgress floating wait={useWait(options)} label="Reading" />
      </div>
    );
  }
  await act(async () => root.render(<Area options={{ key: "slow", active: true }} />));
  await pass(500);
  assert.equal(host.querySelector("[data-slow-load]"), null, "a fast load shows its skeleton only");
  await pass(5000);
  // globals.css hides the other children of this parent.
  const loader = host.querySelector(".relative > [data-slow-load]");
  assert.ok(loader);
  assert.ok(loader.querySelector("svg.animate-spin"));
  assert.ok(loader.querySelector('[role="progressbar"]'));
  assert.equal(loader.querySelector(".absolute"), null, "it is not a layer over the content");
});

void test("the forecast leaves out the work that ran before the user could see it", async () => {
  mock.method(Date, "now", () => 60_000 + now);
  rememberWait("late", 8000);
  await show({ key: "late", active: true, startedAt: 56_000 });
  assert.equal(host.textContent, "", "4 of 8 seconds are left: a skeleton");
  await show({ key: "late", active: false, startedAt: 56_000, failed: true });

  await setVisible(false);
  await show({ key: "late", active: true });
  await pass(4000);
  await setVisible(true);
  assert.equal(host.textContent, "", "the hidden window took 4 of the 8 seconds");
});

void test("a chat load starts with its skeleton even with a slow history", async () => {
  rememberWait("chat", 20_000);
  await show({ key: "chat", active: true, skeletonFirst: true });
  assert.equal(host.textContent, "");
  await pass(5000);
  assert.match(host.textContent ?? "", /Reading/);
});

/** Show the button wait `name`, whose last time took `lastMs`. */
async function spin(name: string, lastMs?: number) {
  if (lastMs !== undefined) rememberWait(`spinner:${name}`, lastMs);
  await act(async () => root.render(<Spinner name={name} idle={<i />} />));
}

void test("a spinner with a long forecast turns at once", async () => {
  await spin("save", 3000);
  assert.ok(host.querySelector("svg.animate-spin"));
  assert.equal(host.querySelector("i"), null);
});

void test("a spinner with a short or no forecast keeps its icon, also after 3 seconds", async () => {
  for (const [name, last] of [["short", 2900], ["unknown", undefined]] as const) {
    await spin(name, last);
    await pass(4000);
    assert.ok(host.querySelector("i"));
    assert.equal(host.querySelector("svg"), null);
    await act(async () => root.render(null));
  }
});

void test("a spinner whose forecast was wrong turns after 5 visible seconds and learns", async () => {
  await spin("wrong", 500);
  await pass(5000);
  assert.ok(host.querySelector("svg.animate-spin"));
  await act(async () => root.render(null));
  assert.equal(expectedWait("spinner:wrong"), 500);
  await spin("wrong");
  await pass(6000);
  await act(async () => root.render(null));
  assert.equal(expectedWait("spinner:wrong"), 5000);
});

void test("the time under a full-screen cover does not count as waiting", async () => {
  rememberWait("covered", 8000);
  const page = (cover: boolean, options: Options) => (
    <>
      <Probe options={options} />
      {cover && <PageCover />}
    </>
  );
  const load = { key: "covered", active: true };
  await act(async () => root.render(page(true, load)));
  await pass(4000);
  await act(async () => root.render(page(false, load)));
  assert.equal(host.textContent, "", "4 of 8 seconds are left: a skeleton");
  await pass(4500);
  assert.equal(host.textContent, "", "the user saw 4.5 seconds");
  await pass(500);
  assert.match(host.textContent ?? "", /Reading/);
});

void test("a wait on the cover itself counts", async () => {
  await act(async () =>
    root.render(
      <OnPageCover value={true}>
        <PageCover />
        <Probe options={{ key: "on-cover", active: true }} />
      </OnPageCover>,
    ),
  );
  await pass(5000);
  assert.match(host.textContent ?? "", /Reading/);
});

void test("a spinner under a cover forecasts from the moment the cover goes", async () => {
  rememberWait("spinner:under", 4000);
  const page = (cover: boolean) => (
    <>
      {cover && <PageCover />}
      <Spinner name="under" idle={<i />} />
    </>
  );
  await act(async () => root.render(page(true)));
  await pass(2000);
  await act(async () => root.render(page(false)));
  assert.ok(host.querySelector("i"), "2 of 4 seconds are left: the icon stays");
  assert.equal(host.querySelector("svg"), null);
});

void test("a loading state learns its time when the content replaces it", async () => {
  await act(async () => root.render(<LoadingState name="page-part" />));
  await pass(700);
  await act(async () => root.render(null));
  assert.equal(expectedWait("load:page-part"), 700);
});
