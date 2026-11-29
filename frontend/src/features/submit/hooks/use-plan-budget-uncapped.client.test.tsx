/*
 * Mounts the run-place "No limit" hook in jsdom, with no Budget step on screen.
 * use-plan-budget-uncapped.render.test.ts runs this file through jiti inside
 * `npm run test:unit`. To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, test } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { createRoot } = await import("react-dom/client");
const { usePlanBudgetUncapped } = await import("./use-plan-budget-uncapped");
const { limitCleared } = await import("../lib/budget-limit");

/** The default limit the wizard passes: what the Budget card would fill. */
const STARTING_LIMIT = 500;

after(() => dom.window.close());

interface Setup {
  limit: number | null;
  /** The server budget's and the slice's "No limit" (they move together). */
  uncapped: boolean;
  forced: boolean;
  /** The slice's "the limit had a value once" flag; unset in an older draft. */
  limitSet?: boolean;
}

/** Where the run goes, the default limit, and whether the limit had a value since the page loaded. */
interface Place {
  planBudget: boolean;
  startingLimit: number;
  limitSeen: boolean;
}

/** The wizard provider's budget wiring, reduced to what the hook reads and writes. */
async function mountWizard(initial: Setup) {
  let payloadLimit: number | null | undefined;
  let setup = initial;
  function Wizard({ planBudget, startingLimit, limitSeen }: Place) {
    const [state, setState] = React.useState(initial);
    const setBudgetUncapped = React.useCallback(
      (uncapped: boolean) => setState((prev) => ({ ...prev, uncapped })),
      [],
    );
    const patchOptimizer = React.useCallback(
      (patch: { budgetUncappedForced?: boolean; limitSet?: boolean }) =>
        setState((prev) => ({
          ...prev,
          forced: patch.budgetUncappedForced ?? prev.forced,
          limitSet: patch.limitSet ?? prev.limitSet,
        })),
      [],
    );
    const setMaxCostCents = React.useCallback(
      (limit: number | null) => setState((prev) => ({ ...prev, limit })),
      [],
    );
    usePlanBudgetUncapped(
      planBudget,
      state.uncapped,
      state.forced,
      setBudgetUncapped,
      patchOptimizer,
      state.limit,
      startingLimit,
      setMaxCostCents,
      limitSeen,
      state.limitSet ?? false,
    );
    // The submit request's limit, as the provider builds it.
    payloadLimit = state.uncapped ? null : state.limit;
    setup = state;
    return null;
  }
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const place = async (planBudget: boolean, startingLimit = STARTING_LIMIT, limitSeen = false) => {
    await React.act(async () =>
      root.render(<Wizard planBudget={planBudget} startingLimit={startingLimit} limitSeen={limitSeen} />),
    );
    return { payloadLimit, setup };
  };
  const unmount = async () => {
    await React.act(async () => root.unmount());
    container.remove();
  };
  return { place, unmount };
}

void test("a switch to Web after a This Mac reload sends the user's own limit", async () => {
  // A reloaded This Mac setup: the saved limit is back on the server budget, "No limit" is forced.
  const wizard = await mountWizard({ limit: 2000, uncapped: true, forced: true });
  try {
    assert.equal((await wizard.place(true)).payloadLimit, null, "This Mac sets no money limit");
    const web = await wizard.place(false);
    assert.equal(web.payloadLimit, 2000, "the Web run gets the user's limit");
    assert.equal(web.setup.forced, false);
  } finally {
    await wizard.unmount();
  }
});

void test("a fresh switch to This Mac forces No limit, and Web gives the limit back", async () => {
  const wizard = await mountWizard({ limit: 1500, uncapped: false, forced: false });
  try {
    const mac = await wizard.place(true);
    assert.equal(mac.payloadLimit, null);
    assert.equal(mac.setup.forced, true);
    assert.equal((await wizard.place(false)).payloadLimit, 1500);
  } finally {
    await wizard.unmount();
  }
});

void test("a user's own No limit stays on a switch to This Mac and back", async () => {
  const wizard = await mountWizard({ limit: 1500, uncapped: true, forced: false });
  try {
    assert.equal((await wizard.place(false)).payloadLimit, null);
    assert.equal((await wizard.place(true)).payloadLimit, null);
    const web = await wizard.place(false);
    assert.equal(web.payloadLimit, null, "the user's own No limit stays");
    assert.equal(web.setup.forced, false);
  } finally {
    await wizard.unmount();
  }
});

void test("a fresh This Mac setup that switches to Web gets the default limit", async () => {
  // A fresh setup: the Budget step shows the plan shares, so no limit card filled a default.
  const wizard = await mountWizard({ limit: null, uncapped: false, forced: false });
  try {
    assert.equal((await wizard.place(true)).payloadLimit, null);
    const web = await wizard.place(false);
    assert.equal(web.payloadLimit, STARTING_LIMIT, "the Web run gets the default limit");
    assert.equal(
      limitCleared(web.setup, false, ["task", "inputs", "optimizer", "metric"], "metric"),
      false,
      "the metric step does not hold for a limit the user never cleared",
    );
  } finally {
    await wizard.unmount();
  }
});

void test("a limit the user cleared on Web stays empty and holds", async () => {
  const wizard = await mountWizard({ limit: null, uncapped: false, forced: false });
  try {
    const web = await wizard.place(false);
    assert.equal(web.setup.limit, null, "the hook fills no limit the user cleared");
    assert.equal(limitCleared(web.setup, true, ["task", "inputs", "optimizer", "metric"], "metric"), true);
  } finally {
    await wizard.unmount();
  }
});

void test("the default written on a switch to Web follows the floor that loads after it", async () => {
  const wizard = await mountWizard({ limit: null, uncapped: false, forced: false });
  try {
    await wizard.place(true);
    // The hosted floor is not loaded yet on the render of the switch.
    assert.equal((await wizard.place(false)).payloadLimit, STARTING_LIMIT);
    assert.equal((await wizard.place(false, 812, true)).payloadLimit, 812, "the default follows the floor");
    assert.equal((await wizard.place(false, 812, true)).payloadLimit, 812);
  } finally {
    await wizard.unmount();
  }
});

void test("a limit the user cleared on Web stays empty after a switch to This Mac and back", async () => {
  const wizard = await mountWizard({ limit: null, uncapped: false, forced: false });
  try {
    await wizard.place(false, STARTING_LIMIT, true);
    assert.equal((await wizard.place(true, STARTING_LIMIT, true)).payloadLimit, null);
    const web = await wizard.place(false, STARTING_LIMIT, true);
    assert.equal(web.setup.limit, null, "the hook keeps the limit the user cleared");
    assert.equal(web.setup.uncapped, false);
    assert.equal(web.setup.forced, false);
  } finally {
    await wizard.unmount();
  }
});

void test("a limit the user cleared on Web stays empty after This Mac, a reload and a switch back", async () => {
  const before = await mountWizard({ limit: null, uncapped: false, forced: false });
  let saved: Setup;
  try {
    await before.place(false, STARTING_LIMIT, true);
    saved = (await before.place(true, STARTING_LIMIT, true)).setup;
    assert.equal(saved.forced, true);
  } finally {
    await before.unmount();
  }
  // The reload restores the slice, but the in-memory limitSeen starts false again.
  const after = await mountWizard(saved);
  try {
    assert.equal((await after.place(true)).payloadLimit, null);
    const web = await after.place(false);
    assert.equal(web.setup.limit, null, "the hook keeps the limit the user cleared");
    assert.equal(web.setup.uncapped, false);
  } finally {
    await after.unmount();
  }
});
