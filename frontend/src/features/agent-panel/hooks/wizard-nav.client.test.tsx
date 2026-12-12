/*
 * Mounts the wizard state provider in jsdom and checks how it holds the
 * agent's screen moves (SKY-1188). wizard-nav.render.test.ts runs this file
 * through jiti inside `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { ScreenNavigator } from "../lib/screen-agent";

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
  Node: dom.window.Node,
  localStorage: dom.window.localStorage,
  sessionStorage: dom.window.sessionStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});
Object.defineProperty(globalThis, "navigator", { configurable: true, value: dom.window.navigator });

const { createRoot } = await import("react-dom/client");
const { WizardStateProvider, useWizardStateOptional } = await import("./use-wizard-state");

after(() => dom.window.close());

type Ctx = NonNullable<ReturnType<typeof useWizardStateOptional>>;

async function mountProvider(): Promise<{ ctx: () => Ctx; unmount: () => void }> {
  let current: Ctx | null = null;
  function Probe() {
    current = useWizardStateOptional();
    return null;
  }
  const container = document.createElement("div");
  const root = createRoot(container);
  await React.act(async () =>
    root.render(
      <WizardStateProvider>
        <Probe />
      </WizardStateProvider>,
    ),
  );
  return { ctx: () => current!, unmount: () => root.unmount() };
}

function wizard(calls: string[], screen: string, pulse: number): ScreenNavigator {
  return {
    screen,
    pulse,
    forward: () => calls.push(`forward:${screen}`),
    goToScreen: (s) => calls.push(`go:${s}`),
    goForwardTo: (s) => calls.push(`to:${s}`),
  };
}

void test("an agent Continue waits until the wizard's form holds the agent's write", async () => {
  const { ctx, unmount } = await mountProvider();
  const calls: string[] = [];
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "brief", 0)));
  // One tool result: the write and the move arrive together.
  await React.act(async () => {
    ctx().applyAgentPatch({ task_objective: "Geocode addresses" });
    ctx().navigateScreen({ action: "continue", from: "brief" });
  });
  assert.deepEqual(calls, [], "the move ran on the form without the Objective");
  // The wizard registers again once its form holds write 1.
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "brief", 1)));
  assert.deepEqual(calls, ["forward:brief"]);
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "brief", 1)));
  assert.deepEqual(calls, ["forward:brief"], "the move ran twice");
  unmount();
});

void test("a move behind a held Continue still runs after the commit, with no new registration", async () => {
  const { ctx, unmount } = await mountProvider();
  const calls: string[] = [];
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "brief", 0)));
  await React.act(async () => {
    ctx().applyAgentPatch({ task_objective: "Geocode addresses" });
    ctx().navigateScreen({ action: "continue", from: "brief" });
    ctx().navigateScreen({ action: "back", from: "brief", screen: "data", request: "" });
  });
  assert.deepEqual(calls, []);
  // The Continue's budget hold keeps the wizard on "brief": nothing registers again.
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "brief", 1)));
  assert.deepEqual(calls, ["forward:brief", "go:data"]);
  unmount();
});

void test("three waiting Continues each run once, on the screen the move before opened", async () => {
  const screens = ["brief", "artifact", "data", "metric"];
  const calls: string[] = [];
  let ctxRef: Ctx | null = null;
  // Registers like UnifiedWizard: in a layout effect, again on each screen and pulse.
  function Frame() {
    const ctx = useWizardStateOptional()!;
    ctxRef = ctx;
    const [index, setIndex] = React.useState(0);
    const pulse = ctx.agentPulseTick;
    React.useLayoutEffect(() => {
      const screen = screens[index]!;
      ctx.setScreenNavigator({
        screen,
        pulse,
        forward: () => {
          calls.push(`forward:${screen}`);
          setIndex((i) => i + 1);
        },
        goToScreen: (s) => calls.push(`go:${s}`),
        goForwardTo: (s) => calls.push(`to:${s}`),
      });
    }, [ctx, index, pulse]);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  await React.act(async () =>
    root.render(
      <WizardStateProvider>
        <Frame />
      </WizardStateProvider>,
    ),
  );
  await React.act(async () => {
    ctxRef!.applyAgentPatch({ task_objective: "Geocode addresses" });
    ctxRef!.navigateScreen({ action: "continue", from: "brief" });
    ctxRef!.navigateScreen({ action: "continue", from: "artifact" });
    ctxRef!.navigateScreen({ action: "continue", from: "data" });
  });
  assert.deepEqual(calls, ["forward:brief", "forward:artifact", "forward:data"]);
  root.unmount();
});

void test("a move with no wizard on view is dropped, and unmount and reset clear waiting moves", async () => {
  const { ctx, unmount } = await mountProvider();
  const calls: string[] = [];
  await React.act(async () => {
    ctx().applyAgentPatch({ task_objective: "a" });
    ctx().navigateScreen({ action: "back", from: "plan", screen: "brief", request: "" });
  });
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "plan", 1)));
  assert.deepEqual(calls, [], "a later wizard ran a move sent with no wizard on view");

  await React.act(async () => {
    ctx().applyAgentPatch({ task_objective: "b" });
    ctx().navigateScreen({ action: "continue", from: "plan" });
  });
  await React.act(async () => ctx().setScreenNavigator(null));
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "plan", 2)));
  assert.deepEqual(calls, [], "a waiting move outlived the wizard's unmount");

  await React.act(async () => {
    ctx().applyAgentPatch({ task_objective: "c" });
    ctx().navigateScreen({ action: "continue", from: "plan" });
  });
  await React.act(async () => ctx().reset());
  await React.act(async () => ctx().setScreenNavigator(wizard(calls, "plan", 3)));
  assert.deepEqual(calls, [], "a waiting move outlived reset()");
  unmount();
});
