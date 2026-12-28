/*
 * node --test cannot load .tsx, so RunCliSelect.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * node --test --experimental-strip-types src/features/submit/components/v2/RunCliSelect.render.test.ts
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, mock, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import { buildActiveCatalog } from "@/shared/lib/messages.server";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
Object.assign(globalThis, {
  React,
  window: dom.window,
  self: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  DocumentFragment: dom.window.DocumentFragment,
  MutationObserver: dom.window.MutationObserver,
  customElements: dom.window.customElements,
  Node: dom.window.Node,
  Event: dom.window.Event,
  localStorage: dom.window.localStorage,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });
// The icons read a media query on import; jsdom has none.
const matchMedia = () => ({ matches: false, addEventListener() {}, removeEventListener() {} });
Object.assign(globalThis, { matchMedia });
Object.assign(dom.window, {
  matchMedia,
  __APP_ENV__: { localMode: true },
  __APP_MESSAGES__: buildActiveCatalog("en"),
});
// The chat imports a stylesheet, which Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});

const { createRoot } = await import("react-dom/client");
const { msg } = await import("@/shared/lib/messages");
const { useRunClis } = await import("../../hooks/use-run-clis");
const { RunCliSelect } = await import("./RunCliSelect");
const { expectedWait } = await import("@/shared/lib/wait-estimate");

after(() => dom.window.close());

// Runs first: a later test leaves a remembered list, which needs no wait.
void test("a list that the screen left before it loaded teaches no time", async () => {
  let now = 0;
  const clock = mock.method(performance, "now", () => now);
  let answer = () => {};
  globalThis.fetch = (() =>
    new Promise<Response>((resolve) => {
      answer = () => resolve(new Response(JSON.stringify({ clis: [] })));
    })) as typeof fetch;
  const Probe = ({ active }: { active: boolean }) => {
    useRunClis(active);
    return null;
  };
  const root = createRoot(document.createElement("div"));
  try {
    await React.act(async () => root.render(<Probe active />));
    now += 5000;
    await React.act(async () => root.render(<Probe active={false} />));
    assert.equal(expectedWait("run-clis"), null);
    await React.act(async () => root.render(<Probe active />));
    now += 2000;
    await React.act(async () => {
      answer();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    assert.equal(expectedWait("run-clis"), 2000);
  } finally {
    await React.act(async () => root.unmount());
    clock.mock.restore();
  }
});

// The server sends null when a CLI gave no answer, and it accepts that CLI for a run.
void test("only a sign-in of false says that the picked CLI is signed out", async () => {
  const Probe = () => (
    <RunCliSelect
      id="cli"
      value="codex-cli"
      clis={useRunClis(true)}
      before={[]}
      onPick={() => {}}
    />
  );
  const signedOut = msg("submit.v2.run_cli.signed_out", { cli: "Codex" });
  for (const [signed_in, shown] of [
    [null, false],
    [true, false],
    [false, true],
  ] as const) {
    globalThis.fetch = (async () =>
      new Response(
        JSON.stringify({ clis: [{ id: "codex-cli", label: "Codex", available: true, signed_in }] }),
      )) as typeof fetch;
    const container = document.createElement("div");
    document.body.append(container);
    const root = createRoot(container);
    await React.act(async () => root.render(<Probe />));
    await React.act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    assert.match(container.textContent ?? "", /Codex/);
    assert.equal(container.textContent!.includes(signedOut), shown, String(signed_in));
    await React.act(async () => root.unmount());
    container.remove();
  }
});
