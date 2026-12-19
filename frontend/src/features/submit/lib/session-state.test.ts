import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { WizardV2State } from "./wizard-v2.ts";

const srcUrl = new URL("../../../", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier.startsWith("@/")) {
      return { shortCircuit: true, url: new URL(`${specifier.slice(2)}.ts`, srcUrl).href };
    }
    if (specifier.startsWith("./") && !specifier.endsWith(".ts") && context.parentURL) {
      return { shortCircuit: true, url: new URL(`${specifier}.ts`, context.parentURL).href };
    }
    return nextResolve(specifier, context);
  },
});

const { WIZARD_V2_STEPS, emptyRepoDraft, initialWizardV2State, wizardSteps } = await import("./wizard-v2.ts");
const {
  WIZARD_HARDENING_KEY,
  WIZARD_SCREEN_KEY,
  claimWizardView,
  decodeWizardSession,
  encodeWizardSession,
  keepSessionValue,
  offersLeftSetup,
  readSessionValue,
  setupWorthKeeping,
} = await import("./session-state.ts");

const STEPS = WIZARD_V2_STEPS as readonly string[];

test("a setup comes back on the step it was left on, for the same account only", () => {
  const state = {
    ...initialWizardV2State("guided"),
    step: "optimizer" as const,
    furthestStep: "optimizer" as const,
  };
  state.task = { ...state.task, objective: "Answer refund questions" };
  const raw = encodeWizardSession("a@x.io", state);

  assert.deepEqual(decodeWizardSession(raw, "a@x.io", STEPS), state);
  assert.equal(decodeWizardSession(raw, "b@x.io", STEPS), null);
});

test("an older setup's CLI subscription task model goes back to the default", () => {
  const fresh = initialWizardV2State("guided");
  const good = { ...fresh, task: { ...fresh.task, repo: emptyRepoDraft() } };
  const old = {
    ...good,
    optimizer: {
      ...good.optimizer,
      taskModel: { name: "subscription:codex", subscription_cli: "codex" },
      followsDefaults: { taskModel: false, reflectionModel: false },
    },
  };
  const restored = decodeWizardSession(JSON.stringify({ account: "a", state: old }), "a", STEPS);

  assert.equal(restored?.optimizer.taskModel, null);
  assert.deepEqual(restored?.optimizer.followsDefaults, { taskModel: true, reflectionModel: false });
  const kept = { ...good, optimizer: { ...good.optimizer, taskModel: { name: "gpt-5" } } };
  assert.deepEqual(decodeWizardSession(JSON.stringify({ account: "a", state: kept }), "a", STEPS), kept);
});

test("an older setup with plan shares still loads", () => {
  const good = initialWizardV2State("guided");
  // A setup saved before SKY-1144 removed the plan share still carries it.
  const old = {
    ...good,
    optimizer: {
      ...good.optimizer,
      planShares: [{ cli: "claude", limit: "weekly", percent: 5 }],
      planShareUncapped: true,
    },
  };
  const restored = decodeWizardSession(JSON.stringify({ account: "a", state: old }), "a", STEPS);

  assert.ok(restored);
  assert.equal(restored.optimizer.budgetUncapped, good.optimizer.budgetUncapped);
  assert.equal(restored.optimizer.maxCostCents, good.optimizer.maxCostCents);
});

test("missing, broken or older setups are ignored", () => {
  const good = initialWizardV2State("guided");
  assert.equal(decodeWizardSession(null, "a", STEPS), null);
  assert.equal(decodeWizardSession("{not json", "a", STEPS), null);
  assert.equal(
    decodeWizardSession(
      JSON.stringify({ account: "a", state: { ...good, step: "gone" } }),
      "a",
      STEPS,
    ),
    null,
  );
  const { inputs: _inputs, ...withoutInputs } = good;
  assert.equal(
    decodeWizardSession(JSON.stringify({ account: "a", state: withoutInputs }), "a", STEPS),
    null,
  );
});

test("a draft on the retired Bitbucket host restores with an empty repository; GitHub, GitLab and local drafts stay", () => {
  const good = initialWizardV2State("guided");
  const withRepo = (repo: Record<string, unknown>) => ({
    ...good,
    task: { ...good.task, objective: "Answer refund questions", repo: { ...emptyRepoDraft(), ...repo } },
  });
  const decode = (state: unknown) => decodeWizardSession(JSON.stringify({ account: "a", state }), "a", STEPS);

  const bitbucket = decode(withRepo({ provider: "bitbucket", repository: "acme/bot", branch: "main" }));
  assert.ok(bitbucket);
  assert.deepEqual(bitbucket.task.repo, emptyRepoDraft());
  assert.equal(bitbucket.task.objective, "Answer refund questions");

  for (const repo of [
    { provider: "github", repository: "acme/bot", branch: "main" },
    { provider: "gitlab", repository: "acme/bot", branch: "main" },
    { localPath: "/home/me/bot" },
  ]) {
    const kept = withRepo(repo);
    assert.deepEqual(decode(kept)?.task.repo, kept.task.repo);
  }
});

test("a DSPy program draft from before that target was retired moves onto a repository", () => {
  const good = initialWizardV2State("guided");
  const old = {
    ...good,
    task: { ...good.task, objective: "Answer refund questions", background: "Support desk", repo: null },
    inputs: { ...good.inputs, mode: "pairs" },
    optimizer: { ...good.optimizer, choice: "unknown_engine" },
    workspace: { ...good.workspace, metricCode: "def metric(x):\n    return 1.0\n" },
    meta: { ...good.meta, name: "Refund bot" },
  };
  const restored = decodeWizardSession(JSON.stringify({ account: "a", state: old }), "a", STEPS);

  assert.ok(restored);
  assert.deepEqual(restored.task.repo, emptyRepoDraft());
  assert.equal(restored.inputs.mode, "single");
  assert.equal(restored.optimizer.choice, "auto");
  assert.equal(restored.task.objective, "Answer refund questions");
  assert.equal(restored.task.background, "Support desk");
  assert.equal(restored.workspace.metricCode, "def metric(x):\n    return 1.0\n");
  assert.equal(restored.meta.name, "Refund bot");
});

test("a DSPy program draft left on Inputs reopens on the next step of the repository flow", () => {
  const good = initialWizardV2State("guided");
  const old = { ...good, step: "inputs", furthestStep: "inputs", task: { ...good.task, repo: null } };
  const restored = decodeWizardSession(JSON.stringify({ account: "a", state: old }), "a", STEPS);

  assert.ok(restored);
  assert.equal(restored.step, "optimizer");
  assert.equal(restored.furthestStep, "optimizer");
  assert.ok(wizardSteps(restored, true).includes(restored.step));

  const further = { ...old, furthestStep: "metric" };
  const kept = decodeWizardSession(JSON.stringify({ account: "a", state: further }), "a", STEPS);
  assert.equal(kept?.step, "optimizer");
  assert.equal(kept?.furthestStep, "metric");
});

test("a repository draft keeps its optimizer and data mode", () => {
  const good = initialWizardV2State("guided");
  const state = { ...good, optimizer: { ...good.optimizer, choice: "gepa" as const } };
  const restored = decodeWizardSession(encodeWizardSession("a", state), "a", STEPS);

  assert.deepEqual(restored, state);
});

test("a draft with the retired metric picker still loads", () => {
  const state = initialWizardV2State("guided");
  const raw = JSON.stringify({
    account: "a",
    state: {
      ...state,
      workspace: {
        ...state.workspace,
        metricCode: "llm('score')",
        metricModelMode: "explicit",
        metricModel: { name: "old/judge" },
      },
    },
  });
  const restored = decodeWizardSession(raw, "a", STEPS);
  assert.ok(restored);
  assert.equal(restored.workspace.metricCode, "llm('score')");
  assert.equal(restored.optimizer.reflectionModel, state.optimizer.reflectionModel);
});

test("a restored picker model is not sent when the metric code names another model", async () => {
  const { storedMetricModel, runModels } = await import("./run-floor.ts");
  const state = initialWizardV2State("guided");
  const raw = JSON.stringify({
    account: "a",
    state: {
      ...state,
      workspace: {
        ...state.workspace,
        metricCode: "llm('score', model='new/judge')",
        metricModelMode: "explicit",
        metricModel: { name: "old/judge" },
      },
    },
  });
  const restored = decodeWizardSession(raw, "a", STEPS);
  assert.ok(restored);
  const { metricCode, metricModel } = restored.workspace;
  assert.equal(storedMetricModel(metricModel, metricCode), null);
  const names = runModels(restored.optimizer, true, metricCode, storedMetricModel(metricModel, metricCode))
    .map((model) => model.name);
  assert.equal(names.includes("old/judge"), false);
});

test("a saved spending limit survives any number of reloads", async () => {
  const { restoreSavedLimit } = await import("./budget-limit.ts");
  const AUTO_DEFAULT = 52;
  let raw = encodeWizardSession("a@x.io", {
    ...initialWizardV2State("guided"),
    step: "optimizer" as const,
    furthestStep: "optimizer" as const,
    optimizer: { ...initialWizardV2State("guided").optimizer, maxCostCents: 150 },
  });
  for (let reload = 1; reload <= 3; reload += 1) {
    const restored = decodeWizardSession(raw, "a@x.io", STEPS);
    assert.ok(restored);
    let draft = restored;
    const patchSaved = (patch: Partial<typeof draft.optimizer>) => {
      draft = { ...draft, optimizer: { ...draft.optimizer, ...patch } };
    };
    // The page-load budget starts unset, so the limit card's mount effect,
    // which runs before the wizard's, fills its default into both first.
    let serverLimit: number | null = AUTO_DEFAULT;
    patchSaved({ maxCostCents: AUTO_DEFAULT });
    restoreSavedLimit(restored.optimizer, {
      budget: {
        setMaxCostCents: (cents) => {
          serverLimit = cents;
        },
        setBudgetUncapped: () => {},
      },
      patchSaved,
    });
    assert.equal(serverLimit, 150, `reload ${reload}: the limit shown`);
    assert.equal(draft.optimizer.maxCostCents, 150, `reload ${reload}: the limit saved`);
    raw = encodeWizardSession("a@x.io", draft);
  }
});

test("a Remote limit survives a This Mac switch, a reload and a switch back", async () => {
  const { localRunUncapped, restoreSavedLimit } = await import("./budget-limit.ts");
  const base = initialWizardV2State("guided");
  let draft: WizardV2State = { ...base, optimizer: { ...base.optimizer, maxCostCents: 2000 } };
  const server = { limit: 2000 as number | null, uncapped: false };
  // The wizard's This Mac effect: apply the default to the server budget and the slice.
  const settle = (localRun: boolean, entered = false) => {
    const next = localRunUncapped(
      localRun,
      entered,
      server.uncapped,
      draft.optimizer.budgetUncappedForced ?? false,
      server.limit,
      500,
      true,
    );
    if (!next) return;
    server.uncapped = next.uncapped;
    draft = {
      ...draft,
      optimizer: {
        ...draft.optimizer,
        budgetUncapped: next.uncapped,
        budgetUncappedForced: next.forced,
      },
    };
  };

  settle(true, true);
  assert.equal(server.uncapped, true, "a This Mac run starts at No limit");
  const restored = decodeWizardSession(encodeWizardSession("a@x.io", draft), "a@x.io", STEPS);
  assert.ok(restored);
  draft = restored;
  // The page-load server budget starts unset.
  server.limit = null;
  server.uncapped = false;
  restoreSavedLimit(restored.optimizer, {
    budget: {
      setMaxCostCents: (cents) => {
        server.limit = cents;
      },
      setBudgetUncapped: (uncapped) => {
        server.uncapped = uncapped;
      },
    },
    patchSaved: (patch) => {
      draft = { ...draft, optimizer: { ...draft.optimizer, ...patch } };
    },
  });
  settle(true);
  assert.equal(server.uncapped, true, "after the reload, This Mac still has No limit");
  settle(false);
  assert.equal(server.uncapped, false, "back on Remote, the limit applies again");
  assert.equal(server.limit, 2000, "back on Remote, the user's limit comes back");
  assert.equal(draft.optimizer.budgetUncapped, false);
  assert.equal(draft.optimizer.maxCostCents, 2000);
});

test("a limit set once is still known after a reload, and an older draft still loads", async () => {
  const { localRunUncapped } = await import("./budget-limit.ts");
  const base = initialWizardV2State("guided");
  // The user cleared the limit on Web, then This Mac set its default "No limit".
  const cleared: WizardV2State = {
    ...base,
    optimizer: { ...base.optimizer, maxCostCents: null, budgetUncapped: true, budgetUncappedForced: true, limitSet: true },
  };
  const restored = decodeWizardSession(encodeWizardSession("a@x.io", cleared), "a@x.io", STEPS);
  assert.ok(restored);
  assert.equal(restored.optimizer.limitSet, true);
  // After the reload the in-memory flag is false again; the saved one keeps the cleared limit.
  assert.deepEqual(localRunUncapped(false, false, true, true, null, 500, false || (restored.optimizer.limitSet ?? false)), {
    uncapped: false,
    forced: false,
  });

  const { limitSet: _limitSet, ...older } = cleared.optimizer;
  const old = decodeWizardSession(
    JSON.stringify({ account: "a@x.io", state: { ...cleared, optimizer: older } }),
    "a@x.io",
    STEPS,
  );
  assert.ok(old);
  assert.equal(old.optimizer.limitSet, undefined);
});

test("a user's own No limit stays on a switch to This Mac and back", async () => {
  const { localRunUncapped } = await import("./budget-limit.ts");
  assert.equal(localRunUncapped(true, true, true, false, 1500, 500, true), null);
  assert.equal(localRunUncapped(false, false, true, false, 1500, 500, true), null);
  assert.deepEqual(localRunUncapped(true, true, false, false, 1500, 500, true), { uncapped: true, forced: true });
  assert.deepEqual(localRunUncapped(false, false, true, true, 1500, 500, true), { uncapped: false, forced: false });
  assert.deepEqual(localRunUncapped(false, false, true, true, null, 500, false), {
    uncapped: false,
    forced: false,
    limit: 500,
  });
});

test("a This Mac run keeps a limit the user sets after the default", async () => {
  const { localRunUncapped } = await import("./budget-limit.ts");
  // The default applies only when the run opens on or moves to This Mac.
  assert.equal(localRunUncapped(true, false, false, false, 1500, 500, true), null);
  assert.equal(localRunUncapped(true, false, false, false, null, 500, false), null);
});

test("a limit the user cleared stays cleared on a switch to This Mac and back", async () => {
  const { localRunUncapped } = await import("./budget-limit.ts");
  assert.deepEqual(localRunUncapped(false, false, true, true, null, 500, true), {
    uncapped: false,
    forced: false,
  });
});

test("the default written on a switch back to Remote follows the floor until the user edits it", async () => {
  const { followDefaultLimit } = await import("./budget-limit.ts");
  // The floor loads after the switch: the written default moves up with it.
  assert.deepEqual(followDefaultLimit(500, 500, 812, false), { written: 812, limit: 812 });
  assert.deepEqual(followDefaultLimit(812, 812, 812, false), { written: 812 });
  // The user changed the limit: it is theirs, and it no longer follows.
  assert.deepEqual(followDefaultLimit(500, 2000, 812, false), { written: null });
  assert.deepEqual(followDefaultLimit(500, null, 812, false), { written: null });
  // "No limit" or no written default: nothing to follow.
  assert.deepEqual(followDefaultLimit(500, 500, 812, true), { written: 500 });
  assert.deepEqual(followDefaultLimit(null, 500, 812, false), { written: null });
});

test("only a setup with an answer, data or a later step is worth offering back", () => {
  const fresh = initialWizardV2State();
  assert.equal(setupWorthKeeping(fresh), false);
  assert.equal(setupWorthKeeping({ ...fresh, task: { ...fresh.task, objective: "Shorter replies" } }), true);
  assert.equal(setupWorthKeeping({ ...fresh, meta: { ...fresh.meta, name: "Replies" } }), true);
  assert.equal(setupWorthKeeping({ ...fresh, furthestStep: WIZARD_V2_STEPS[1] }), true);
  assert.equal(
    setupWorthKeeping({ ...fresh, task: { ...fresh.task, repo: { ...fresh.task.repo, repository: "acme/agent" } } }),
    true,
  );
});

test("a saved setup keeps its repository secrets without their values", () => {
  const state = initialWizardV2State("guided");
  state.task = {
    ...state.task,
    repo: {
      repository: "example/site",
      branch: "",
      commit: "",
      editablePaths: ["."],
      setupCommand: "",
      secrets: [
        {
          name: "API_KEY",
          value: "do-not-store",
          allowedHosts: "api.example.com",
          hostIssue: "API_KEY has no allowed hosts.",
        },
      ],
    },
  };
  const raw = encodeWizardSession("a@x.io", state);
  assert.equal(raw.includes("do-not-store"), false);
  const restored = decodeWizardSession(raw, "a@x.io", STEPS);
  assert.deepEqual(restored?.task.repo?.secrets, [
    { name: "API_KEY", value: "", allowedHosts: "api.example.com" },
  ]);
  assert.equal(state.task.repo?.secrets?.[0].value, "do-not-store");
});

test("the left setup is offered only when no clone or readable tab setup takes its place", () => {
  const left = encodeWizardSession("a@x.io", initialWizardV2State("guided"));
  const tab = encodeWizardSession("a@x.io", initialWizardV2State("guided"));
  const otherAccount = encodeWizardSession("b@x.io", initialWizardV2State("guided"));
  const leftReadable = decodeWizardSession(left, "a@x.io", STEPS) !== null;
  const base = { tab: null, leftReadable, account: "a@x.io", steps: STEPS, cloning: false };

  assert.equal(offersLeftSetup(base), true);
  assert.equal(offersLeftSetup({ ...base, cloning: true }), false);
  assert.equal(offersLeftSetup({ ...base, tab }), false);
  assert.equal(offersLeftSetup({ ...base, tab: "{not json" }), true);
  assert.equal(offersLeftSetup({ ...base, tab: otherAccount }), true);
  assert.equal(offersLeftSetup({ ...base, leftReadable: false }), false);
  assert.equal(offersLeftSetup({ ...base, tab, leftReadable: false }), false);
});

test("a chat switch drops the last chat's hardening draft id and screen", () => {
  const store = new Map<string, string>();
  const sessionStorage = {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => void store.set(key, value),
    removeItem: (key: string) => void store.delete(key),
  };
  const had = "window" in globalThis;
  Object.assign(globalThis, { window: { sessionStorage } });
  try {
    claimWizardView("chat-a");
    keepSessionValue(WIZARD_HARDENING_KEY, "draft-a");
    keepSessionValue(WIZARD_SCREEN_KEY, "metric");
    // A reload of chat A keeps its view.
    claimWizardView("chat-a");
    assert.equal(readSessionValue(WIZARD_HARDENING_KEY), "draft-a");
    claimWizardView("chat-b");
    assert.equal(readSessionValue(WIZARD_HARDENING_KEY), null);
    assert.equal(readSessionValue(WIZARD_SCREEN_KEY), null);
    // A new chat starts clean, and keeps its own view when it gets its id.
    keepSessionValue(WIZARD_HARDENING_KEY, "draft-b");
    claimWizardView(null);
    assert.equal(readSessionValue(WIZARD_HARDENING_KEY), null);
    keepSessionValue(WIZARD_HARDENING_KEY, "draft-new");
    claimWizardView("chat-c", true);
    claimWizardView("chat-c");
    assert.equal(readSessionValue(WIZARD_HARDENING_KEY), "draft-new");
  } finally {
    if (!had) delete (globalThis as { window?: unknown }).window;
  }
});
