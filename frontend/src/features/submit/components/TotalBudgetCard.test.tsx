import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { msg } from "@/shared/lib/messages";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { setClientLocale } from "@/shared/lib/runtime-locale";
import { setServerMessages } from "@/shared/lib/runtime-messages";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";

(globalThis as { React?: typeof React }).React = React;
registerHooks({
  load(url, context, nextLoad) {
    if (url.endsWith(".css")) return { format: "module", source: "", shortCircuit: true };
    return nextLoad(url, context);
  },
});
const { ExecutionBudgetProvider } = await import("../hooks/use-execution-budget");
const { TotalBudgetCard, limitExplainerKey, runLedger } = await import("./TotalBudgetCard");

setServerMessages(buildActiveCatalog("en"), "en");
setClientLocale("en");

void test("BYOK budget card renders without a model fee line", () => {
  const html = renderToStaticMarkup(
    <TooltipProvider>
      <ExecutionBudgetProvider>
        <TotalBudgetCard
          mode="byok"
          w={{
            runFloor: null,
            maxCostCents: 100,
            setMaxCostCents: () => {},
            budgetUncapped: false,
            setBudgetUncapped: () => {},
          }}
        />
      </ExecutionBudgetProvider>
    </TooltipProvider>,
  );
  assert.match(html, /id="totalBudgetInput"/);
  assert.match(html, /charges no model fee/);
  assert.match(html, /budget covers sandbox usage only/);
});

void test("the budget ledger counts the run's own spend and holds, not the setup check's", () => {
  const budget = {
    id: "b1",
    total_cents: 500,
    revision: 1,
    generation: 0,
    state: "open",
    job_id: null,
    setup_spent_cents: "60",
    run_spent_cents: "0",
    reserved_cents: "12.5",
    available_cents: "500",
    billed_cents: 60,
    wallet_setup_spent_cents: "60",
    wallet_run_spent_cents: "0",
    wallet_reserved_cents: 13,
    account_available_cents: 1000,
    external_spent_cents: "0",
    pending_operations: 1,
    blocked_reason: null,
    uncapped: false,
    setup_in_total: false,
  };
  assert.deepEqual(runLedger(budget), { spent: "0", reserved: "0" });
  // A setup_in_total limit counts the setup check's holds before attach, as available_cents does.
  assert.deepEqual(runLedger({ ...budget, setup_in_total: true, run_spent_cents: "60" }), {
    spent: "60",
    reserved: "12.5",
  });
  assert.deepEqual(runLedger({ ...budget, job_id: "job-1", run_spent_cents: "40.25" }), {
    spent: "40.25",
    reserved: "12.5",
  });
});

void test("the limit tooltip says setup counts in the limit only when the account turned off wallet setup billing", () => {
  assert.equal(limitExplainerKey(true), "submit.budget.explainer");
  assert.equal(limitExplainerKey(null), "submit.budget.explainer");
  assert.equal(limitExplainerKey(false), "submit.budget.explainer.setup_in_limit");
  assert.match(msg(limitExplainerKey(true)), /paid from your balance/);
  assert.match(msg(limitExplainerKey(false)), /count against this limit/);
});

void test("a limit above the balance that funds the run shows a field error", () => {
  const render = (balanceCents: number | null) =>
    renderToStaticMarkup(
      <TooltipProvider>
        <ExecutionBudgetProvider>
          <TotalBudgetCard
            mode="managed"
            w={{
              runFloor: { boxHoldCents: 50, spareCents: 50, floorCents: 100, unpriced: false },
              maxCostCents: 5000,
              setMaxCostCents: () => {},
              budgetUncapped: false,
              setBudgetUncapped: () => {},
              balanceCents,
            }}
          />
        </ExecutionBudgetProvider>
      </TooltipProvider>,
    );
  assert.match(render(1000), /id="totalBudgetMessage"/);
  assert.match(render(1000), /aria-invalid="true"/);
  assert.doesNotMatch(render(5000), /aria-invalid="true"/);
  assert.doesNotMatch(render(null), /aria-invalid="true"/);
});

void test("a This Mac run shows a usage limit at API value with no balance check", () => {
  const render = (budgetUncapped: boolean) =>
    renderToStaticMarkup(
      <TooltipProvider>
        <ExecutionBudgetProvider>
          <TotalBudgetCard
            mode="managed"
            w={{
              runFloor: { boxHoldCents: 50, spareCents: 50, floorCents: 100, unpriced: false },
              maxCostCents: 5000,
              setMaxCostCents: () => {},
              budgetUncapped,
              setBudgetUncapped: () => {},
              localRun: true,
              // A balance under the limit holds a Remote run; the user's plan pays here.
              balanceCents: 1000,
            }}
          />
        </ExecutionBudgetProvider>
      </TooltipProvider>,
    );
  const capped = render(false);
  assert.ok(capped.includes(msg("submit.budget.local_label")));
  assert.ok(!capped.includes(msg("submit.budget.label")));
  assert.match(capped, /id="totalBudgetInput"/);
  assert.doesNotMatch(capped, /aria-invalid="true"/);
  assert.ok(capped.includes(msg("submit.budget.mode.uncapped")));
  assert.ok(capped.includes(msg("submit.budget.local_note").replace(/'/g, "&#x27;")));
  assert.ok(capped.includes(msg("submit.budget.local_note_limit")));

  const uncapped = render(true);
  assert.doesNotMatch(uncapped, /id="totalBudgetInput"/);
  assert.ok(uncapped.includes(msg("submit.budget.local_label")));
  // With no limit, the note says who pays and nothing about a limit.
  assert.ok(uncapped.includes(msg("submit.budget.local_note").replace(/'/g, "&#x27;")));
  assert.ok(!uncapped.includes(msg("submit.budget.local_note_limit")));
});

void test("a typed limit shows its error when the user leaves the field, and saves each edit at once", async () => {
  const dom = new JSDOM("<!doctype html><html><body></body></html>", {
    url: "https://example.test/",
    pretendToBeVisual: true,
  });
  Object.assign(globalThis, {
    window: dom.window,
    document: dom.window.document,
    HTMLElement: dom.window.HTMLElement,
    Element: dom.window.Element,
    Node: dom.window.Node,
    getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
    IS_REACT_ACT_ENVIRONMENT: true,
  });
  Object.assign(dom.window, {
    __APP_MESSAGES__: buildActiveCatalog("en"),
    matchMedia: () => ({ matches: false, addEventListener() {}, removeEventListener() {} }),
  });
  const { createRoot } = await import("react-dom/client");
  const root = createRoot(dom.window.document.body.appendChild(dom.window.document.createElement("div")));
  const saved: Array<number | null> = [];
  let setLimit: (cents: number | null) => void = () => {};
  let setUncapped: (uncapped: boolean) => void = () => {};
  function Harness() {
    const [cents, setCents] = React.useState<number | null>(5000);
    const [uncapped, setUncappedState] = React.useState(false);
    setLimit = setCents;
    setUncapped = setUncappedState;
    return (
      <TotalBudgetCard
        mode="managed"
        w={{
          runFloor: { boxHoldCents: 50, spareCents: 50, floorCents: 100, unpriced: false },
          maxCostCents: cents,
          setMaxCostCents: (next) => {
            saved.push(next);
            setCents(next);
          },
          budgetUncapped: uncapped,
          setBudgetUncapped: setUncappedState,
          localRun: true,
        }}
      />
    );
  }
  await React.act(async () =>
    root.render(
      <TooltipProvider>
        <ExecutionBudgetProvider>
          <Harness />
        </ExecutionBudgetProvider>
      </TooltipProvider>,
    ),
  );
  const { document } = dom.window;
  const field = () => document.querySelector<HTMLInputElement>("#totalBudgetInput")!;
  const message = () => document.querySelector("#totalBudgetMessage");
  const type = async (value: string) => {
    await React.act(async () => {
      field().focus();
      Object.getOwnPropertyDescriptor(dom.window.HTMLInputElement.prototype, "value")!.set!.call(field(), value);
      field().dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    });
  };
  const blur = () => React.act(async () => field().blur());
  const expectError = (shown: boolean, when: string) => {
    assert.equal(field().getAttribute("aria-invalid"), shown ? "true" : null, when);
    assert.equal(/totalBudgetMessage/.test(field().getAttribute("aria-describedby")!), shown, when);
    if (message()) assert.equal(message()!.closest('[class*="#totalBudgetMessage]:invisible"]') !== null, !shown, when);
    else assert.equal(shown, false, when);
  };

  // The unit lies over the field and never takes its press.
  assert.ok(document.querySelector("#totalBudgetUnit")!.classList.contains("pointer-events-none"));

  await type("0");
  expectError(false, "while the user types");
  assert.ok(message(), "the waiting error holds its line");
  await blur();
  expectError(true, "after the user leaves");
  await type("0.");
  expectError(false, "an error on view clears with the next key");
  await type("0.50");
  expectError(false, "a limit under the floor also waits");
  await blur();
  expectError(true, "a limit under the floor after the user leaves");
  await type("abc");
  await type("12");
  await blur();
  expectError(false, "a good limit");
  assert.deepEqual(saved, [null, null, 50, null, 1200]);

  // A limit from elsewhere is not the user's typing.
  await type("0");
  await React.act(async () => setLimit(20));
  expectError(true, "a limit the agent writes while the field has focus");

  // The field can go away before it loses focus.
  await type("0");
  await React.act(async () => setUncapped(true));
  await React.act(async () => setUncapped(false));
  expectError(true, "the field comes back with its error");

  await type("00");
  await React.act(async () => field().click());
  expectError(false, "a press in the field");
  await React.act(async () => document.body.click());
  assert.equal(document.activeElement, field());
  expectError(true, "a press on a button that does not take the focus");

  await type("0.01");
  const decrease = document.querySelector<HTMLButtonElement>("button[aria-label]")!;
  assert.equal(decrease.disabled, true);
  await type("1.50");
  await React.act(async () => decrease.click());
  assert.equal(field().value, "0.50");
  expectError(true, "a button press is a finished edit");

  await React.act(async () => root.unmount());
  dom.window.close();
});
