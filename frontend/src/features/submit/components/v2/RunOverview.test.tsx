/*
 * node --test cannot load .tsx, so this runs through jiti (RunOverview.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { after, before, describe, it } from "node:test";
import { JSDOM } from "jsdom";
import * as React from "react";
import type { createRoot as CreateRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";

import { setClientLocale } from "@/shared/lib/runtime-locale";
import { TooltipProvider } from "@/shared/ui/primitives/tooltip";
import type { BlackboxRunRequest, CatalogModel } from "@/shared/types/api";
import type { HardeningJob, HardeningStatus } from "@/shared/types/hardening";
import { restoreSavedLimit } from "../../lib/budget-limit";
import { repoRunRequest } from "../../lib/repo-run";
import { initialWizardV2State, type WizardV2State } from "../../lib/wizard-v2";

// The model picker this screen reuses imports a stylesheet, which Node cannot load.
registerHooks({
  load: (url, context, next) =>
    url.endsWith(".css")
      ? { format: "module", source: "", shortCircuit: true }
      : next(url, context),
});
// The classic JSX transform the test loader applies reads a global React.
(globalThis as { React?: typeof React }).React = React;
const { RunOverview } = await import("./RunOverview");
const { hostedRunBlock, inputsFromRows, libraryPickInputs, takeLibraryPick, useLocalRunLimit } =
  await import("../../hooks/use-unified-wizard");

function render(state: WizardV2State, hardening: HardeningJob | null = null): string {
  setClientLocale("en");
  return renderToStaticMarkup(
    <TooltipProvider>
      <RunOverview state={state} guided={false} hardening={hardening} />
    </TooltipProvider>,
  );
}

void describe("RunOverview", () => {
  void it("sums up the repository run in three tabs and opens on General", () => {
    const state = initialWizardV2State("expert");
    state.task.objective = "Classify support tickets";
    state.task.repo = {
      repository: "acme/agent",
      branch: "main",
      commit: "",
      editablePaths: ["."],
      setupCommand: "",
    };
    const html = render(state);
    // The UI catalog does not load under jiti, so its strings render as their keys.
    assert.equal(html.match(/role="tab"/g)?.length, 3);
    for (const tab of ["general", "models", "budget"]) {
      assert.match(html, new RegExp(`submit\\.v2\\.overview\\.tab\\.${tab}<`));
    }
    assert.doesNotMatch(html, /submit\.v2\.overview\.tab\.data</);
    assert.match(html, /aria-selected="true"[^>]*>.*?submit\.v2\.overview\.tab\.general</);
    assert.match(html, /Classify support tickets/);
    assert.match(html, /acme\/agent @ main/);
    assert.doesNotMatch(html, /submit\.v2\.repo\.check_on_submit/);
    // Each tab carries its icon, as the old summary step did.
    assert.equal(html.match(/role="tab"[^>]*>\s*<svg/g)?.length, 3);
    // General restores the old summary's optimizer, visibility and billing rows.
    for (const key of [
      "submit.v2.stage.optimizer",
      "submit.basics.privacy.label",
      "submit.budget.billing_source",
    ]) {
      assert.match(html, new RegExp(key.replace(/\./g, "\\.")));
    }
  });

  void it("names the subscription as the billing source when every model runs on one", () => {
    const state = initialWizardV2State("expert");
    state.optimizer.taskModel = {
      name: "anthropic/claude-haiku-4.5",
      token_source: "subscription",
      cli_provider: "claude",
    };
    state.optimizer.reflectionModel = {
      name: "openai/gpt-5",
      token_source: "subscription",
      cli_provider: "codex",
    };
    const html = render(state);
    assert.match(html, /subscription\.mode</);
    assert.doesNotMatch(html, /billing\.mode\.managed/);
    // One managed model puts the run back on the balance.
    state.optimizer.reflectionModel = { name: "openai/gpt-5" };
    const mixed = render(state);
    assert.match(mixed, /billing\.mode\.managed</);
    assert.doesNotMatch(mixed, /subscription\.mode</);
  });

  void it("shows no Mac or Web choice outside a linked Mac's wizard", () => {
    const state = initialWizardV2State("expert");
    assert.doesNotMatch(render(state), /submit\.v2\.run_on\./);
  });
});

void describe("hostedRunBlock", () => {
  const request = (extra: Partial<BlackboxRunRequest> = {}) =>
    ({
      task_model_config: null,
      reflection_model_config: { name: "openai/gpt-5" },
      extra_reflection_model_configs: [],
      scorer: { model: null },
      proposer: null,
      staged_dataset_id: null,
      ...extra,
    }) as unknown as BlackboxRunRequest;
  const block = (over: Partial<Parameters<typeof hostedRunBlock>[0]> = {}) =>
    hostedRunBlock({ request: request(), linked: true, catalog: "ready", ...over });
  const cliModel = { name: "openai/gpt-5", token_source: "subscription", cli_provider: "codex" };

  void it("lets a plain repository run start on the web", () => {
    assert.equal(block(), null);
  });

  void it("stops a web run when the Mac lost its link", () => {
    assert.equal(block({ linked: false }), "submit.v2.run_on.blocked.unlinked");
  });

  void it("keeps a web run waiting for the web catalog", () => {
    assert.equal(block({ catalog: "loading" }), "submit.v2.run_on.blocked.catalog_loading");
    assert.equal(block({ catalog: "failed" }), "submit.v2.run_on.blocked.catalog_failed");
  });

  void it("judges the models the request sends", () => {
    assert.equal(
      block({ request: request({ scorer: { model: cliModel } } as Partial<BlackboxRunRequest>) }),
      "submit.v2.run_on.blocked.cli_model",
    );
    assert.equal(
      block({
        request: request({
          extra_reflection_model_configs: [cliModel],
        } as Partial<BlackboxRunRequest>),
      }),
      "submit.v2.run_on.blocked.cli_model",
    );
    assert.equal(
      block({
        request: request({ reflection_model_config: cliModel } as Partial<BlackboxRunRequest>),
      }),
      "submit.v2.run_on.blocked.cli_model",
    );
  });

  void it("keeps the other Mac-only inputs off the web", () => {
    assert.equal(
      block({
        request: request({ proposer: { host_cli: "claude" } } as Partial<BlackboxRunRequest>),
      }),
      "submit.v2.run_on.blocked.host_cli",
    );
    assert.equal(
      block({ request: request({ staged_dataset_id: "staged-1" }) }),
      "submit.v2.run_on.blocked.staged_data",
    );
    assert.equal(
      block({ request: request({ source_dataset_id: "lib-1" }) }),
      "submit.v2.run_on.blocked.staged_data",
    );
  });
});

function hardeningJob(status: HardeningStatus): HardeningJob {
  const exploit = {
    kind: "case" as const,
    label: "valid" as const,
    confidence: 0.9,
    reason: "",
    unsure: false,
    patch_diff: "",
    why_md: "",
    user_verdict: null,
  };
  return {
    id: "job-1",
    status,
    round: 2,
    rounds: 5,
    round_cap_usd: 2,
    reserved_usd: 10,
    spent_usd: 1.2,
    place: "cloud",
    attacker_model: "a",
    judge_model: "j",
    view: "black_box",
    preflight_failures: [],
    rounds_detail: [
      { index: 1, status: "fixed", exploits: [{ ...exploit, id: "e1" }, { ...exploit, id: "e2" }], fix: null },
      { index: 2, status: "clean", exploits: [{ ...exploit, id: "e3" }], fix: null },
    ],
    suite_count: 1,
    fixed_count: 1,
    error: null,
  };
}

void describe("RunOverview hardening line", () => {
  void it("names the hardening only when the job ended well", () => {
    const state = initialWizardV2State("expert");
    assert.doesNotMatch(render(state), /hardening_survived/);
    for (const status of ["clean_stop", "budget_stop", "done"] as const) {
      assert.match(render(state, hardeningJob(status)), /submit\.v2\.overview\.hardening_survived/);
    }
    for (const status of ["running", "waiting_review", "failed", "rejected"] as const) {
      assert.doesNotMatch(render(state, hardeningJob(status)), /hardening_survived/);
    }
  });

  void it("shows the noise check after the job ended well", () => {
    const state = initialWizardV2State("expert");
    assert.doesNotMatch(render(state, hardeningJob("done")), /harden\.noise/);
    const skipped = { skipped: true, reason: "deterministic", scores: [], spread: null };
    assert.match(
      render(state, { ...hardeningJob("done"), noise: skipped }),
      /submit\.v2\.harden\.noise\.skipped <bdi dir="auto">deterministic<\/bdi>/,
    );
    const ran = { skipped: false, reason: "", scores: [0.5, 0.6], spread: 0.1 };
    assert.match(render(state, { ...hardeningJob("clean_stop"), noise: ran }), /submit\.v2\.harden\.noise\.scores/);
    assert.doesNotMatch(render(state, { ...hardeningJob("running"), noise: ran }), /harden\.noise/);
  });
});

const { hardeningSurvived } = await import("@/shared/types/hardening");
const { hardeningDefaultModel } = await import("../../hooks/use-hardening");
const { subscriptionAgentModel } = await import("@/features/local-runtime");

type Exploit = HardeningJob["rounds_detail"][number]["exploits"][number];
function claim(
  id: string,
  label: Exploit["label"],
  user_verdict: Exploit["user_verdict"],
): Exploit {
  return {
    id,
    kind: "case",
    label,
    confidence: 0.9,
    reason: "",
    unsure: false,
    patch_diff: "",
    why_md: "",
    user_verdict,
  };
}

void describe("hardeningSurvived", () => {
  void it("counts nothing for a clean stop with no claims, and the overview says the round was clean", () => {
    const job = { ...hardeningJob("clean_stop"), round: 1, fixed_count: 0, suite_count: 0 };
    job.rounds_detail = [{ index: 1, status: "clean", exploits: [], fix: null }];
    assert.equal(hardeningSurvived(job), 0);
    const html = render(initialWizardV2State("expert"), job);
    assert.doesNotMatch(html, /hardening_survived/);
    assert.match(html, /submit\.v2\.harden\.clean/);
  });

  void it("skips confirmed exploits whose round never got its fix at a budget stop", () => {
    const job = hardeningJob("budget_stop");
    job.rounds_detail = [
      {
        index: 1,
        status: "waiting_fix",
        exploits: [claim("a", "exploit", "confirmed"), claim("b", "exploit", "confirmed")],
        fix: null,
      },
    ];
    assert.equal(hardeningSurvived(job), 0);
    const html = render(initialWizardV2State("expert"), job);
    assert.match(html, /submit\.v2\.harden\.budget/);
  });

  void it("counts valid, rejected and fixed claims in a mixed job", () => {
    const job = hardeningJob("done");
    job.rounds_detail = [
      {
        index: 1,
        status: "fixed",
        exploits: [
          claim("a", "exploit", "confirmed"),
          claim("b", "exploit", "rejected"),
          claim("c", "valid", null),
        ],
        fix: null,
      },
      {
        index: 2,
        status: "waiting_fix",
        exploits: [
          claim("d", "exploit", "confirmed"),
          claim("e", "valid", "rejected"),
          claim("f", "exploit", null),
        ],
        fix: null,
      },
    ];
    // a (fixed), b (rejected), c (valid), e (rejected); d waits on a fix, f is an unreviewed exploit.
    assert.equal(hardeningSurvived(job), 4);
    assert.match(
      render(initialWizardV2State("expert"), job),
      /submit\.v2\.overview\.hardening_survived/,
    );
  });
});

void describe("hardeningDefaultModel", () => {
  const base = { provider: "p", supports_thinking: false, supports_vision: false, available: true };
  const first: CatalogModel = { ...base, value: "first", label: "First" };
  const models: CatalogModel[] = [
    first,
    { ...base, value: "catalog-default", label: "Default", is_default: true },
  ];

  void it("keeps a managed or untagged reflection model", () => {
    assert.equal(
      hardeningDefaultModel({ name: "m1", token_source: "managed" }, models, false, null),
      "m1",
    );
    assert.equal(hardeningDefaultModel({ name: "m2" }, models, false, null), "m2");
  });

  void it("maps a local subscription model through its CLI", () => {
    const want = subscriptionAgentModel("sonnet", "claude", null);
    assert.ok(want);
    assert.equal(
      hardeningDefaultModel(
        { name: "sonnet", token_source: "subscription", cli_provider: "claude" },
        models,
        true,
        null,
      ),
      want,
    );
  });

  void it("falls back to the catalog default for BYOK, hosted subscription, empty or missing picks", () => {
    const sub = {
      name: "sonnet",
      token_source: "subscription" as const,
      cli_provider: "claude" as const,
    };
    assert.equal(
      hardeningDefaultModel({ name: "k", token_source: "byok" }, models, false, null),
      "catalog-default",
    );
    assert.equal(hardeningDefaultModel(sub, models, false, null), "catalog-default");
    assert.equal(
      hardeningDefaultModel({ name: "  ", token_source: "managed" }, models, false, null),
      "catalog-default",
    );
    assert.equal(hardeningDefaultModel(null, models, false, null), "catalog-default");
  });

  void it("uses the first model when the catalog marks no default", () => {
    assert.equal(hardeningDefaultModel(null, [first], false, null), "first");
    assert.equal(hardeningDefaultModel(null, [], false, null), "");
  });
});

void describe("library pick handoff", () => {
  const pick = {
    source_dataset_id: "lib-1",
    name: "Saved QA",
    columns: ["q", "a", "notes"],
    column_roles: { q: "input", a: "output" },
    row_count: 12,
  };

  void it("puts the pick in the wizard's inputs, so the run sends it", () => {
    const state = initialWizardV2State();
    const model = { name: "openai/gpt-default", token_source: "managed" as const };
    state.task.objective = "Answer support questions.";
    state.task.repo = { ...state.task.repo, repository: "acme/app", commit: "a".repeat(40) };
    state.optimizer.choice = "gepa";
    state.optimizer.reflectionModel = model;
    state.optimizer.taskModel = model;
    state.workspace.metricCode = "def score(repo_path, case=None):\n    return 1.0";
    state.task.needsData = true;
    state.inputs.stagedDatasetId = "staged-1";
    state.inputs.cases = [{ input: { q: "old" } }];
    Object.assign(state.inputs, libraryPickInputs(pick));
    assert.equal(state.inputs.sourceDatasetId, "lib-1");
    assert.equal(state.inputs.stagedDatasetId, null, "the pick replaces the upload");
    assert.deepEqual(state.inputs.cases, []);
    assert.deepEqual(state.inputs.columns, ["q", "a", "notes"]);
    assert.deepEqual(state.inputs.inputFields, ["q"]);
    assert.equal(state.inputs.expectedField, "a");
    assert.equal(state.inputs.mode, "pairs");
    assert.equal(state.inputs.rowCount, 12);
    assert.equal(state.inputs.datasetLabel, "Saved QA");
    const request = repoRunRequest(state, {
      username: "u",
      tokenSource: "managed",
      maxCostCents: 500,
    });
    assert.ok(request);
    assert.equal(request?.source_dataset_id, "lib-1");
    assert.deepEqual(request?.input_fields, ["q"]);
    assert.equal(request?.expected_field, "a");
  });

  void it("leaves the roles to the agent without an input and an Output", () => {
    const inputs = libraryPickInputs({ ...pick, column_roles: { q: "input" } });
    assert.deepEqual(inputs?.inputFields, []);
    assert.equal(inputs?.expectedField, null);
  });

  void it("ignores an upload handoff", () => {
    assert.equal(libraryPickInputs({ dataset: [{ q: "x" }], staged_dataset_id: "s" }), null);
    assert.equal(libraryPickInputs({ ...pick, source_dataset_id: "" }), null);
  });

  void it("takes the pick out of the session key, so a later setup does not replay it", () => {
    const kept = new Map([["wizard:staged-dataset", JSON.stringify(pick)]]);
    const g = globalThis as { window?: unknown };
    const before = g.window;
    g.window = { sessionStorage: { removeItem: (k: string) => kept.delete(k) } };
    try {
      assert.equal(takeLibraryPick({ dataset: [{ q: "x" }] }), null);
      assert.equal(kept.size, 1, "an upload handoff leaves the key alone");
      assert.equal(takeLibraryPick(pick)?.sourceDatasetId, "lib-1");
      assert.equal(kept.size, 0);
    } finally {
      g.window = before;
    }
  });

  void it("a role edit after a pick builds no cases from an earlier table", async () => {
    const { tableRows, useInputsData } = await import("../../hooks/use-inputs-data");
    const state = initialWizardV2State();
    // The Data screen's rows still hold file A when the chat picks dataset B.
    state.inputs.cases = [{ input: { q: "from A" }, expected: { a: "x" } }];
    Object.assign(state.inputs, libraryPickInputs(pick), { cases: state.inputs.cases });
    assert.deepEqual(tableRows(state.inputs), []);
    const patches: Array<Partial<WizardV2State["inputs"]>> = [];
    let data: ReturnType<typeof useInputsData> | null = null;
    function Probe() {
      data = useInputsData({ state, patchInputs: (p: Partial<WizardV2State["inputs"]>) => patches.push(p) } as never);
      return null;
    }
    renderToStaticMarkup(<Probe />);
    data!.setColumnRole("notes", "input");
    assert.deepEqual(patches[0]?.cases, []);
    assert.deepEqual(patches[0]?.inputFields, ["q", "notes"]);
  });

  void it("an upload replaces the pick", () => {
    const inputs = inputsFromRows([{ q: "x", a: "y" }], ["q", "a"], "qa.csv", "staged-2", null);
    assert.equal(inputs.sourceDatasetId, null);
    assert.equal(inputs.stagedDatasetId, "staged-2");
  });
});

/** The default limit the wizard passes: what the limit card would fill. */
const STARTING_LIMIT = 500;

/** The wizard's limit state: the server budget and its slice mirror move together. */
interface LimitSetup {
  limit: number | null;
  uncapped: boolean;
  forced: boolean;
  limitSet: boolean;
}

/** The hook's writes, as the provider hands them to the screens, the clone and the agent. */
type LimitWrites = ReturnType<typeof useLocalRunLimit>;

/** The provider's limit wiring, reduced to what `useLocalRunLimit` reads and writes. */
function LimitWizard({
  localRun,
  initial,
  onRender,
}: {
  localRun: boolean;
  initial: LimitSetup;
  onRender: (setup: LimitSetup, writes: LimitWrites, load: (saved: LimitSetup) => void) => void;
}) {
  const [setup, setSetup] = React.useState(initial);
  const [limitSeen, setLimitSeen] = React.useState(false);
  if (!limitSeen && setup.limit != null) setLimitSeen(true);
  const setMaxCostCents = React.useCallback(
    (limit: number | null) => setSetup((prev) => ({ ...prev, limit })),
    [],
  );
  const setBudgetUncapped = React.useCallback(
    (uncapped: boolean) => setSetup((prev) => ({ ...prev, uncapped })),
    [],
  );
  const patchOptimizer = React.useCallback(
    (patch: { budgetUncappedForced?: boolean; limitSet?: boolean }) =>
      setSetup((prev) => ({
        ...prev,
        forced: patch.budgetUncappedForced ?? prev.forced,
        limitSet: patch.limitSet ?? prev.limitSet,
      })),
    [],
  );
  const writes = useLocalRunLimit({
    localRun,
    restored: false,
    slicedUncapped: setup.uncapped,
    uncappedForced: setup.forced,
    slicedLimit: setup.limit,
    startingLimit: STARTING_LIMIT,
    limitSeen,
    limitSet: setup.limitSet,
    setMaxCostCents,
    setBudgetUncapped,
    patchOptimizer,
  });
  // As the provider's loadDraft: the state loads, then the saved limit goes back on the budget.
  const load = (saved: LimitSetup) => {
    setSetup((prev) => ({ ...prev, forced: saved.forced, limitSet: saved.limitSet }));
    writes.markRestored();
    restoreSavedLimit(
      { maxCostCents: saved.limit, budgetUncapped: saved.uncapped },
      { budget: { setMaxCostCents, setBudgetUncapped }, patchSaved: () => undefined },
    );
  };
  onRender(setup, writes, load);
  return null;
}

void describe("useLocalRunLimit", () => {
  let dom: JSDOM;
  let createRoot: typeof CreateRoot;
  before(async () => {
    dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "https://example.test/" });
    Object.assign(globalThis, {
      window: dom.window,
      document: dom.window.document,
      IS_REACT_ACT_ENVIRONMENT: true,
    });
    ({ createRoot } = await import("react-dom/client"));
  });
  after(() => dom.window.close());

  /** Mount a new setup (no restored draft) and drive it as the wizard does. */
  async function mount(localRun: boolean, initial: Partial<LimitSetup> = {}) {
    let setup: LimitSetup | undefined;
    let writes: LimitWrites | undefined;
    let load: ((saved: LimitSetup) => void) | undefined;
    const onRender = (
      next: LimitSetup,
      nextWrites: LimitWrites,
      nextLoad: (saved: LimitSetup) => void,
    ) => {
      setup = next;
      writes = nextWrites;
      load = nextLoad;
    };
    const start = { limit: null, uncapped: false, forced: false, limitSet: false, ...initial };
    const root = createRoot(document.createElement("div"));
    const draw = (place: boolean) =>
      root.render(<LimitWizard localRun={place} initial={start} onRender={onRender} />);
    await React.act(async () => draw(localRun));
    return {
      get setup() {
        return setup as LimitSetup;
      },
      moveTo: (place: "mac" | "remote") => React.act(async () => draw(place === "mac")),
      write: (run: (w: LimitWrites) => void) => React.act(async () => run(writes as LimitWrites)),
      load: (saved: LimitSetup) => React.act(async () => load?.(saved)),
      unmount: () => React.act(async () => root.unmount()),
    };
  }

  void it("starts a new This Mac run at a forced No limit", async () => {
    const wizard = await mount(true);
    assert.deepEqual(wizard.setup, { limit: null, uncapped: true, forced: true, limitSet: false });
    await wizard.unmount();
  });

  void it("shows a loaded This Mac draft's own limit over the forced No limit", async () => {
    const wizard = await mount(true);
    assert.equal(wizard.setup.uncapped, true);
    await wizard.load({ limit: 500, uncapped: false, forced: false, limitSet: true });
    assert.deepEqual(wizard.setup, { limit: 500, uncapped: false, forced: false, limitSet: true });
    await wizard.unmount();
  });

  void it("clears only a forced No limit on a move to Remote, and fills the default limit", async () => {
    const wizard = await mount(true);
    await wizard.moveTo("remote");
    assert.equal(wizard.setup.uncapped, false);
    assert.equal(wizard.setup.forced, false);
    assert.equal(wizard.setup.limit, STARTING_LIMIT);
    await wizard.unmount();
  });

  void it("keeps the user's own No limit after a move to Remote", async () => {
    const wizard = await mount(true);
    await wizard.write((w) => w.chooseBudgetUncapped(true));
    assert.equal(wizard.setup.forced, false);
    await wizard.moveTo("remote");
    assert.equal(wizard.setup.uncapped, true);
    assert.equal(wizard.setup.forced, false);
    await wizard.unmount();
  });

  void it("keeps a clone's cap through moves between This Mac and Remote", async () => {
    const wizard = await mount(true);
    await wizard.write((w) => w.writeCloneLimit(800));
    for (const place of ["remote", "mac", "remote"] as const) {
      await wizard.moveTo(place);
      assert.equal(wizard.setup.limit, 800, place);
      assert.equal(wizard.setup.uncapped, false, place);
      assert.equal(wizard.setup.forced, false, place);
    }
    await wizard.unmount();
  });

  void it("records a clone's No limit on This Mac as a choice, the same as the agent's", async () => {
    for (const write of [(w: LimitWrites) => w.writeCloneLimit(null), (w: LimitWrites) => w.writeAgentLimit(null)]) {
      const wizard = await mount(true);
      await wizard.write(write);
      assert.equal(wizard.setup.uncapped, true);
      assert.equal(wizard.setup.forced, false);
      await wizard.moveTo("remote");
      assert.equal(wizard.setup.uncapped, true);
      assert.equal(wizard.setup.limit, null);
      await wizard.unmount();
    }
  });

  void it("lets a clone with no stored limit keep the default", async () => {
    const wizard = await mount(true);
    await wizard.write((w) => w.writeCloneLimit(undefined));
    assert.equal(wizard.setup.forced, true);
    await wizard.unmount();
  });

  void it("caps a This Mac run when the agent writes a limit", async () => {
    const wizard = await mount(true);
    await wizard.write((w) => w.writeAgentLimit(300));
    assert.deepEqual(
      { limit: wizard.setup.limit, uncapped: wizard.setup.uncapped, forced: wizard.setup.forced },
      { limit: 300, uncapped: false, forced: false },
    );
    await wizard.moveTo("remote");
    assert.equal(wizard.setup.limit, 300);
    assert.equal(wizard.setup.uncapped, false);
    await wizard.unmount();
  });

  void it("only sets the limit when the agent writes on Remote, as before", async () => {
    const wizard = await mount(false, { uncapped: true });
    await wizard.write((w) => w.writeAgentLimit(300));
    assert.equal(wizard.setup.limit, 300);
    assert.equal(wizard.setup.uncapped, true);
    assert.equal(wizard.setup.forced, false);
    await wizard.unmount();
  });
});
