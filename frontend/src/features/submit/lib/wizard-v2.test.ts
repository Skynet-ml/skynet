import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const unifiedRunUrl = new URL("../../../shared/types/unified-run.ts", import.meta.url).href;
const secretHostsUrl = new URL("../../../shared/lib/secret-hosts.ts", import.meta.url).href;

registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/types/unified-run") {
      return { shortCircuit: true, url: unifiedRunUrl };
    }
    if (specifier === "@/shared/lib/secret-hosts") {
      return { shortCircuit: true, url: secretHostsUrl };
    }
    return nextResolve(specifier, context);
  },
});

const {
  WIZARD_V2_STEPS,
  deleteWorkspaceFile,
  emptyRepoDraft,
  fileProposerCommand,
  initialWizardV2State,
  optimizerModelsReady,
  defaultModels,
  presetEngine,
  objectiveIssue,
  repoTaskIssue,
  taskIssue,
  branchLast,
  withBranch,
  withRepository,
  withTaskPatch,
  wizardSteps,
  withDefaultModels,
  withLevel,
  withOptimizerPatch,
  workspacePathIssue,
  writeWorkspaceFile,
} = await import("./wizard-v2.ts");
const { optimizerTitleKey, stepPages } = await import("./wizard-pages.ts");
const { agentRepoFields, isLocalRepo, repoIssue, sandboxCatalogForRepo, withLocalFolder } = await import("./wizard-v2.ts");
const { agentRepoCheckFields, repoCheckIssue, repoCheckRefused, repoCheckTarget } = await import("./wizard-v2.ts");

// A repository run whose interview found it needs data, so every step shows.
function filledState() {
  const state = initialWizardV2State();
  return {
    ...state,
    task: { ...state.task, repo: { ...emptyRepoDraft(), repository: "acme/bot" }, needsData: true },
    inputs: {
      ...state.inputs,
      mode: "pairs" as const,
      cases: [{ input: { q: "a" }, expected: { answer: "b" } }],
      inputFields: ["q"],
      expectedField: "answer",
    },
    workspace: { ...state.workspace, metricCode: "def score(i, o): ..." },
  };
}

test("a new wizard starts at Expert on Auto, with the Settings scorer runs or no cap", () => {
  const state = initialWizardV2State();
  assert.equal(state.level, "expert");
  assert.equal(state.optimizer.choice, "auto");
  assert.equal(state.optimizer.budget.max_scorer_runs, null);
  assert.equal(initialWizardV2State("guided").level, "guided");
  assert.equal(initialWizardV2State("standard", 50).optimizer.budget.max_scorer_runs, 50);
});

const noDefaults = { taskModel: null, reflectionModel: null };

test("without Settings defaults the catalog default names both models", () => {
  assert.deepEqual(defaultModels(noDefaults, "openai/gpt-default"), {
    taskModel: { name: "openai/gpt-default", token_source: "managed" },
    reflectionModel: { name: "openai/gpt-default", token_source: "managed" },
  });
});

test("the Settings default models win over the catalog default, role by role", () => {
  const mine = { name: "anthropic/claude-x", token_source: "managed" as const };
  assert.deepEqual(
    defaultModels({ taskModel: mine, reflectionModel: { name: "" } }, "openai/gpt-default"),
    {
      taskModel: mine,
      reflectionModel: { name: "openai/gpt-default", token_source: "managed" },
    },
  );
  assert.deepEqual(defaultModels({ taskModel: mine, reflectionModel: mine }, null), {
    taskModel: mine,
    reflectionModel: mine,
  });
});

test("an Automatic model resolves to whatever the catalog default is now", () => {
  const automatic = { taskModel: null, reflectionModel: { name: "" } };
  assert.equal(defaultModels(automatic, "openai/gpt-old").taskModel?.name, "openai/gpt-old");
  const later = defaultModels(automatic, "anthropic/claude-new");
  assert.equal(later.taskModel?.name, "anthropic/claude-new");
  assert.equal(later.reflectionModel?.name, "anthropic/claude-new");
});

test("reflection Automatic runs the strongest model while the task model stays on best value", () => {
  const models = defaultModels(noDefaults, "openai/gpt-value", "anthropic/claude-strong");
  assert.equal(models.taskModel?.name, "openai/gpt-value");
  assert.equal(models.reflectionModel?.name, "anthropic/claude-strong");
  assert.equal(
    defaultModels(noDefaults, "openai/gpt-value", null).reflectionModel?.name,
    "openai/gpt-value",
  );
  assert.deepEqual(defaultModels(noDefaults, null), noDefaults);
});

const strong = { name: "anthropic/claude-opus", token_source: "managed" as const };
const haiku = { name: "anthropic/claude-haiku", token_source: "managed" as const };
const value = { name: "openai/gpt-value", token_source: "managed" as const };

test("a new setup takes the defaults and follows them when Settings change", () => {
  const fresh = initialWizardV2State().optimizer;
  const first = withDefaultModels(fresh, { taskModel: value, reflectionModel: strong });
  assert.deepEqual(first.taskModel, value);
  assert.deepEqual(first.reflectionModel, strong);

  const changed = withDefaultModels(first, { taskModel: value, reflectionModel: haiku });
  assert.deepEqual(changed.reflectionModel, haiku);
  assert.deepEqual(changed.taskModel, value);
  assert.deepEqual(changed.followsDefaults, { taskModel: true, reflectionModel: true });
});

test("a reopened setup follows defaults that changed while it was kept", () => {
  const kept = withDefaultModels(initialWizardV2State().optimizer, {
    taskModel: value,
    reflectionModel: strong,
  });
  const reopened = JSON.parse(JSON.stringify(kept)) as typeof kept;
  assert.deepEqual(
    withDefaultModels(reopened, { taskModel: value, reflectionModel: haiku }).reflectionModel,
    haiku,
  );
});

test("a model someone picked stays when the defaults change, role by role", () => {
  const preset = withDefaultModels(initialWizardV2State().optimizer, {
    taskModel: value,
    reflectionModel: strong,
  });
  const picked = withOptimizerPatch(preset, { reflectionModel: strong });
  assert.deepEqual(picked.followsDefaults, { taskModel: true, reflectionModel: false });

  const changed = withDefaultModels(picked, { taskModel: haiku, reflectionModel: haiku });
  assert.deepEqual(changed.reflectionModel, strong);
  assert.deepEqual(changed.taskModel, haiku);

  const removed = withOptimizerPatch(changed, { taskModel: null });
  assert.equal(
    withDefaultModels(removed, { taskModel: value, reflectionModel: haiku }).taskModel,
    null,
  );
});

test("a patch that names no model keeps both roles following", () => {
  const preset = withDefaultModels(initialWizardV2State().optimizer, {
    taskModel: value,
    reflectionModel: strong,
  });
  const patched = withOptimizerPatch(preset, { choice: "gepa", maxCostCents: 100 });
  assert.deepEqual(patched.followsDefaults, { taskModel: true, reflectionModel: true });
  assert.equal(patched.choice, "gepa");
});

test("unchanged defaults, a role with no default and an untracked setup leave the models alone", () => {
  const preset = withDefaultModels(initialWizardV2State().optimizer, {
    taskModel: value,
    reflectionModel: strong,
  });
  assert.equal(withDefaultModels(preset, { taskModel: value, reflectionModel: strong }), preset);
  assert.equal(withDefaultModels(preset, noDefaults), preset);

  const { followsDefaults: _, ...untracked } = preset;
  const old = untracked as typeof preset;
  assert.equal(withDefaultModels(old, { taskModel: haiku, reflectionModel: haiku }), old);
  assert.deepEqual(withOptimizerPatch(old, { taskModel: haiku }).followsDefaults, {
    taskModel: false,
    reflectionModel: false,
  });
});
test("the Settings default engine applies only from Auto and only when it fits the task", () => {
  assert.equal(presetEngine("auto", "gepa"), "gepa");
  assert.equal(presetEngine("best_of_n", "gepa"), null);
  assert.equal(presetEngine("auto", "auto"), null);
});

function readyState(level: "guided" | "standard" | "expert", withModels = true) {
  const state = filledState();
  const model = { name: "openai/gpt-default", token_source: "managed" as const };
  return {
    ...state,
    level,
    optimizer: {
      ...state.optimizer,
      taskModel: withModels ? model : null,
      reflectionModel: withModels ? model : null,
    },
  };
}

const withoutOptimizer = WIZARD_V2_STEPS.filter((step) => step !== "optimizer");

test("Guided skips the Optimizer step; Standard and Expert walk it", () => {
  assert.deepEqual(wizardSteps(readyState("guided"), false), withoutOptimizer);
  assert.deepEqual(wizardSteps(readyState("standard"), false), WIZARD_V2_STEPS);
  assert.deepEqual(wizardSteps(readyState("expert"), false), WIZARD_V2_STEPS);
});

test("Guided shows the Optimizer step when its defaults can't run or the user is on it", () => {
  assert.deepEqual(wizardSteps(readyState("guided"), true), WIZARD_V2_STEPS);
  assert.deepEqual(
    wizardSteps({ ...readyState("guided"), step: "optimizer" }, false),
    WIZARD_V2_STEPS,
  );
});

test("Inputs is one screen, before and after data arrives", () => {
  const empty = initialWizardV2State("standard");
  assert.deepEqual(stepPages("inputs", empty), ["source"]);
  assert.deepEqual(stepPages("inputs", readyState("expert")), ["source"]);
});

test("Optimizer screens: Standard sees the plan and budget screens, Expert and a blocked Guided the three", () => {
  assert.deepEqual(stepPages("optimizer", readyState("standard")), ["plan", "budget"]);
  assert.deepEqual(stepPages("optimizer", readyState("expert")), ["optimizer", "models", "budget"]);
  assert.deepEqual(stepPages("optimizer", readyState("guided", false)), [
    "optimizer",
    "models",
    "budget",
  ]);
});

test("the optimizer step title follows the screen on view", () => {
  assert.equal(optimizerTitleKey("plan"), "submit.v2.optimizer.title");
  assert.equal(optimizerTitleKey("optimizer"), "submit.v2.optimizer.title");
  assert.equal(optimizerTitleKey("models"), "submit.v2.optimizer.models.title");
  assert.equal(optimizerTitleKey("budget"), "submit.v2.optimizer.budget.question");
});

test("switching to Guided on the Optimizer step moves on to the next step", () => {
  const onOptimizer = { ...readyState("standard"), step: "optimizer" as const };
  const guided = withLevel(onOptimizer, "guided", false);
  assert.equal(guided.level, "guided");
  assert.equal(guided.step, "metric");
  assert.equal(guided.furthestStep, "metric");
  assert.equal(withLevel(onOptimizer, "guided", true).step, "optimizer");
  assert.equal(withLevel(onOptimizer, "expert", false).step, "optimizer");
  assert.equal(withLevel(onOptimizer, "standard", false), onOptimizer);
});

test("switching level keeps every answer and re-lays out the current step", () => {
  const onOptimizer = {
    ...readyState("standard"),
    step: "optimizer" as const,
    optimizer: { ...readyState("standard").optimizer, choice: "gepa" as const },
  };
  const expert = withLevel(onOptimizer, "expert", false);
  assert.equal(expert.step, "optimizer");
  assert.deepEqual({ ...expert, level: "standard" }, onOptimizer);
  assert.deepEqual(stepPages("optimizer", onOptimizer), ["plan", "budget"]);
  assert.deepEqual(stepPages("optimizer", expert), ["optimizer", "models", "budget"]);

  const onMetric = { ...readyState("guided"), step: "metric" as const };
  const standard = withLevel(onMetric, "standard", false);
  assert.equal(standard.step, "metric");
  assert.deepEqual(wizardSteps(onMetric, false), withoutOptimizer);
  assert.deepEqual(wizardSteps(standard, false), WIZARD_V2_STEPS);
  assert.deepEqual({ ...standard, level: "guided" }, onMetric);
});

test("the Optimizer step needs only a reflection model", () => {
  const state = readyState("guided");
  assert.equal(optimizerModelsReady({ ...state, optimizer: { ...state.optimizer, taskModel: null } }), true);
  assert.equal(optimizerModelsReady(readyState("guided", false)), false);
});

test("before the data mode exists the Optimizer step has one placeholder screen", () => {
  const state = initialWizardV2State("expert");
  assert.deepEqual(stepPages("optimizer", { ...state, inputs: { ...state.inputs, mode: null } }), ["optimizer"]);
});

test("the task step clears once a repository is named, with no separate confirm", () => {
  const empty = { ...initialWizardV2State().task, objective: "Answer faster." };
  assert.equal("confirmed" in empty, false);
  assert.equal(taskIssue(empty), "submit.v2.repo.issue.repository");
  assert.equal(taskIssue({ ...empty, repo: { ...empty.repo, repository: "acme/bot" } }), null);
});

test("a hosted repository that Skynet could not verify holds the task step", () => {
  const repo = { ...emptyRepoDraft(), repository: "acme/bot" };
  assert.equal(repoCheckTarget(repo), "github:acme/bot");
  assert.equal(repoCheckTarget({ ...repo, provider: "gitlab" as const }), "gitlab:acme/bot");
  // No check runs for a malformed name or a local folder: their own issues hold them.
  assert.equal(repoCheckTarget({ ...repo, repository: "nope" }), null);
  assert.equal(repoCheckTarget(withLocalFolder(repo, "/Users/me/app")), null);
  assert.equal(repoCheckIssue(withLocalFolder(repo, "/Users/me/app"), null), null);

  assert.equal(repoCheckIssue(repo, null), "submit.v2.repo.issue.checking");
  // A check of another repository is stale: it does not clear this one.
  assert.equal(repoCheckIssue(repo, { target: "github:acme/old", ok: true }), "submit.v2.repo.issue.checking");
  assert.equal(repoCheckIssue(repo, { target: "github:acme/bot", ok: false }), "submit.v2.repo.issue.unverified");
  assert.equal(repoCheckIssue(repo, { target: "github:acme/bot", ok: true }), null);

  assert.deepEqual(agentRepoCheckFields(repo, null), { repo_check: "checking", repo_checked: "acme/bot" });
  assert.deepEqual(agentRepoCheckFields(repo, { target: "github:acme/bot", ok: false }), {
    repo_check: "unverified",
    repo_checked: "acme/bot",
  });
  assert.deepEqual(agentRepoCheckFields(repo, { target: "github:acme/bot", ok: true }), {
    repo_check: "ok",
    repo_checked: "acme/bot",
  });
  // A check that ended with no answer from the host lets the run go, but the agent must not read it as verified.
  const unchecked = { target: "github:acme/bot", ok: true, unchecked: true };
  assert.equal(repoCheckIssue(repo, unchecked), null);
  assert.deepEqual(agentRepoCheckFields(repo, unchecked), { repo_check: "unchecked", repo_checked: "acme/bot" });
  assert.deepEqual(agentRepoCheckFields(withLocalFolder(repo, "/Users/me/app"), null), {
    repo_check: undefined,
    repo_checked: undefined,
  });
});

test("only the host's not-found or forbidden answer holds a repository check", () => {
  // The connector routes map a host 404 to `not_found` and a 401 or 403 to `rejected`.
  assert.equal(repoCheckRefused({ status: 404, code: "connectors.not_found" }), true);
  assert.equal(repoCheckRefused({ status: 409, code: "connectors.rejected" }), true);
  // An unlinked GitLab or Bitbucket account: a run still reads a public repository.
  assert.equal(repoCheckRefused({ status: 409, code: "connectors.not_connected" }), false);
  assert.equal(repoCheckRefused({ status: 502, code: "connectors.provider_error" }), false);
  assert.equal(repoCheckRefused({ status: 502, code: "connectors.unreachable" }), false);
  assert.equal(repoCheckRefused({ status: 429, code: "connectors.rate_limited" }), false);
  assert.equal(repoCheckRefused({ status: 500 }), false);
  // A network drop reaches the caller as a plain Error with no code.
  assert.equal(repoCheckRefused(new Error("network")), false);
  assert.equal(repoCheckRefused(null), false);
});

test("an empty or blank objective holds the task step and names the Objective", () => {
  const task = initialWizardV2State().task;
  const named = { ...task, repo: { ...task.repo, repository: "acme/bot" } };
  assert.equal(objectiveIssue(named), "submit.v2.task.issue.objective");
  assert.equal(taskIssue(named), "submit.v2.task.issue.objective");
  assert.equal(taskIssue({ ...named, objective: "  \n " }), "submit.v2.task.issue.objective");
  assert.equal(taskIssue({ ...named, objective: "Answer faster." }), null);
  // The repository card shows only its own problems.
  assert.equal(repoTaskIssue(named.repo), null);
});

test("run.py and metric.py write through to the run and metric code; others are extra files", () => {
  const ws = initialWizardV2State().workspace;
  assert.deepEqual(writeWorkspaceFile(ws, "run.py", "r"), { runCode: "r" });
  assert.deepEqual(writeWorkspaceFile(ws, "metric.py", "m"), { metricCode: "m" });
  const withHelper = { ...ws, ...writeWorkspaceFile(ws, "lib/helpers.py", "X = 1") };
  assert.deepEqual(withHelper.files, { "lib/helpers.py": "X = 1" });
});

test("only extra files can be deleted", () => {
  const ws = { ...initialWizardV2State().workspace, files: { "helpers.py": "X = 1" } };
  assert.equal(deleteWorkspaceFile(ws, "run.py"), null);
  assert.equal(deleteWorkspaceFile(ws, "metric.py"), null);
  assert.equal(deleteWorkspaceFile(ws, "nope.py"), null);
  assert.deepEqual(deleteWorkspaceFile(ws, "helpers.py"), { files: {}, filesBase: undefined });
});

test("deleting the last draft file forgets the commit the drafts were read at", () => {
  const files = { "a.py": "a = 1\n", "b.py": "b = 1\n" };
  const ws = { ...initialWizardV2State().workspace, files, filesBase: "c".repeat(40) };
  assert.deepEqual(deleteWorkspaceFile(ws, "a.py"), { files: { "b.py": "b = 1\n" } });
  const last = { ...ws, files: { "b.py": "b = 1\n" } };
  assert.deepEqual(deleteWorkspaceFile(last, "b.py"), { files: {}, filesBase: undefined });
});

test("a user's write to a deleted path clears its delete", () => {
  const ws = { ...initialWizardV2State().workspace, deleted: ["old.py", "gone.py"] };
  assert.deepEqual(writeWorkspaceFile(ws, "old.py", "x = 1\n"), {
    files: { "old.py": "x = 1\n" },
    deleted: ["gone.py"],
  });
});

test("a new file's path must be relative, clean, a known suffix and free", () => {
  const files = { "helpers.py": "", "lib/a.py": "" };
  assert.equal(workspacePathIssue("utils.py", files), null);
  assert.equal(workspacePathIssue("data/notes.md", files), null);
  assert.equal(workspacePathIssue("", files), "submit.v2.metric.files.error.length");
  assert.equal(workspacePathIssue("/etc/x.py", files), "submit.v2.metric.files.error.relative");
  assert.equal(workspacePathIssue("C:x.py", files), "submit.v2.metric.files.error.relative");
  assert.equal(workspacePathIssue("../x.py", files), "submit.v2.metric.files.error.chars");
  assert.equal(workspacePathIssue("a/./x.py", files), "submit.v2.metric.files.error.chars");
  assert.equal(workspacePathIssue(".env.py", files), "submit.v2.metric.files.error.chars");
  assert.equal(workspacePathIssue("a/b/c/d/x.py", files), "submit.v2.metric.files.error.depth");
  assert.equal(workspacePathIssue("run.py", files), "submit.v2.metric.files.error.reserved");
  assert.equal(workspacePathIssue("x.exe", files), "submit.v2.metric.files.error.suffix");
  assert.equal(workspacePathIssue("helpers.py", files), "submit.v2.metric.files.error.exists");
  assert.equal(workspacePathIssue("lib", files), "submit.v2.metric.files.error.suffix");
  assert.equal(workspacePathIssue("lib/a.py/b.py", files), "submit.v2.metric.files.error.exists");
  const full = Object.fromEntries(Array.from({ length: 20 }, (_, i) => [`f${i}.py`, ""]));
  assert.equal(workspacePathIssue("one_more.py", full), "submit.v2.metric.files.error.count");
});

const withoutInputs = WIZARD_V2_STEPS.filter((step) => step !== "inputs");

test("a repository skips Inputs by default", () => {
  assert.deepEqual(wizardSteps(initialWizardV2State("standard"), false), withoutInputs);
});

test("a repository that needs data keeps Inputs", () => {
  const state = initialWizardV2State("standard");
  const repo = { ...state, task: { ...state.task, repo: emptyRepoDraft(), needsData: true } };
  assert.deepEqual(wizardSteps(repo, false), WIZARD_V2_STEPS);
  assert.deepEqual(
    wizardSteps({ ...repo, task: { ...repo.task, needsData: false } }, false),
    withoutInputs,
  );
});

test("branchLast applies a branch after the repository of a later write", () => {
  assert.deepEqual(branchLast(["repo_branch", "repository"]), ["repository", "repo_branch"]);
  assert.deepEqual(branchLast(["job_name", "repository"]), ["job_name", "repository"]);
});

test("withRepository picks a repository from its default branch", () => {
  const pinned = { ...emptyRepoDraft(), repository: "acme/old", branch: "dev", commit: "abc1234" };
  assert.deepEqual(withRepository(pinned, "acme/bot"), {
    ...pinned,
    repository: "acme/bot",
    branch: "",
    commit: "",
  });
  assert.equal(withRepository(pinned, "acme/old"), pinned);
});

test("withBranch moves the draft to the agent's branch and drops a pinned commit", () => {
  const pinned = { ...emptyRepoDraft(), repository: "acme/bot", branch: "main", commit: "abc1234" };
  assert.deepEqual(withBranch(pinned, "feat/x"), { ...pinned, branch: "feat/x", commit: "" });
  assert.deepEqual(withBranch(pinned, "main"), { ...pinned, commit: "" });
  assert.deepEqual(withBranch(pinned, ""), { ...pinned, branch: "", commit: "" });
  const unpinned = { ...pinned, commit: "" };
  assert.equal(withBranch(unpinned, "main"), unpinned);
});

test("withTaskPatch drops the draft files when the repository, branch or commit moves", () => {
  const start = initialWizardV2State();
  const repo = { ...emptyRepoDraft(), repository: "acme/bot", branch: "main" };
  const files = { "ascent.toml": "version = 1\n", "src/app.py": "x = 2\n" };
  const filesBase = "c".repeat(40);
  const state = {
    ...start,
    task: { ...start.task, repo },
    workspace: { ...start.workspace, files, filesBase },
  };

  assert.deepEqual(withTaskPatch(state, { objective: "Faster" }).workspace.files, files);
  assert.equal(withTaskPatch(state, { objective: "Faster" }).workspace.filesBase, filesBase);
  assert.deepEqual(withTaskPatch(state, { repo: { ...repo, setupCommand: "npm ci" } }).workspace.files, files);
  for (const moved of [
    withRepository(repo, "acme/other"),
    { ...repo, branch: "dev" },
    { ...repo, commit: "a".repeat(40) },
    { ...repo, provider: "gitlab" as const },
  ]) {
    const next = withTaskPatch(state, { repo: moved });
    assert.deepEqual(next.workspace.files, {});
    assert.equal(next.workspace.filesBase, undefined);
    assert.equal(next.task.repo, moved);
  }
});

test("withTaskPatch keeps the draft files for the branch and commit they were read at", () => {
  const start = initialWizardV2State();
  const repo = { ...emptyRepoDraft(), repository: "acme/bot", branch: "main" };
  const files = { "src/app.py": "x = 2\n" };
  const filesBase = "c0ffee".padEnd(40, "1");
  const state = {
    ...start,
    task: { ...start.task, repo },
    workspace: { ...start.workspace, files, filesBase },
  };

  for (const kept of [
    { ...repo },
    { ...repo, commit: filesBase },
    { ...repo, commit: filesBase.slice(0, 7).toUpperCase() },
    { ...repo, branch: "dev", commit: filesBase },
  ]) {
    const next = withTaskPatch(state, { repo: kept });
    assert.deepEqual(next.workspace.files, files);
    assert.equal(next.workspace.filesBase, filesBase);
  }
  for (const moved of [
    { ...repo, commit: filesBase.slice(0, 6) },
    { ...repo, commit: "d".repeat(40) },
    { ...repo, repository: "acme/other", commit: filesBase },
  ]) {
    assert.deepEqual(withTaskPatch(state, { repo: moved }).workspace.files, {});
  }
});

test("withRepository clears the created-by-Skynet flag for another repository", () => {
  const created = { ...emptyRepoDraft(), repository: "acme/new", createdBySkynet: true };
  assert.equal(withRepository(created, "acme/other").createdBySkynet, false);
  assert.equal(withRepository(created, "acme/new").createdBySkynet, true);
});

test("the contract file's proposer runs until the user picks a built-in agent (SKY-771)", () => {
  const command = ["python", "agent/propose.py"];
  const { proposer } = initialWizardV2State().optimizer;
  // A fresh setup picks no agent, so the file's command is selected by default.
  assert.deepEqual(fileProposerCommand(proposer, command, "autoresearch"), command);
  // A picked agent replaces the file's command (SKY-753).
  assert.equal(fileProposerCommand({ ...proposer, harness: "codex" }, command, "autoresearch"), null);
  // A contract with no command, or no answer yet, keeps today's picker.
  assert.equal(fileProposerCommand(proposer, null, "autoresearch"), null);
  assert.equal(fileProposerCommand(proposer, [], "autoresearch"), null);
});

test("every harness-step engine offers the contract file's proposer, Auto does not (SKY-1118)", () => {
  const proposer = initialWizardV2State().optimizer.proposer;
  const command = ["bash", "propose.sh"];
  for (const choice of ["autoresearch", "gepa", "best_of_n", "shinka_evolve"] as const) {
    assert.deepEqual(fileProposerCommand(proposer, command, choice), command);
  }
  // The server refuses [proposer] entry for an Auto run until SKY-1097, so the picker keeps its old item.
  assert.equal(fileProposerCommand(proposer, command, "auto"), null);
});

// SKY-993: a folder on this computer as the run source.
const localRepo = (path: string) => ({ ...emptyRepoDraft(), localPath: path, editablePaths: ["src"] });

test("a local folder source needs a path and the editable paths, not a repository or commit", () => {
  assert.equal(isLocalRepo(emptyRepoDraft()), false);
  assert.equal(isLocalRepo(localRepo("")), true);
  assert.equal(repoIssue(localRepo("")), "submit.v2.repo.issue.local_path");
  assert.equal(repoIssue(localRepo("   ")), "submit.v2.repo.issue.local_path");
  assert.equal(repoIssue(localRepo("/Users/me/Documents/Skynet/app")), null);
  assert.equal(repoIssue({ ...localRepo("/Users/me/app"), editablePaths: [" "] }), "submit.v2.repo.issue.paths");
});

test("a folder pick drops the old git repository, host, branch, commit and Skynet flag", () => {
  const git = {
    ...emptyRepoDraft(),
    provider: "gitlab" as const,
    repository: "acme/bot",
    branch: "dev",
    commit: "a".repeat(40),
    createdBySkynet: true,
    editablePaths: ["src"],
    setupCommand: "make",
    secrets: [{ name: "API_KEY", value: "", allowedHosts: "" }],
  };
  const folder = withLocalFolder(git, "/Users/me/app");
  assert.equal("provider" in folder, false);
  assert.equal(folder.repository, "");
  assert.equal(folder.branch, "");
  assert.equal(folder.commit, "");
  assert.equal(folder.createdBySkynet, false);
  assert.equal(folder.localPath, "/Users/me/app");
  // The paths, setup command and secrets work the same as for a git source.
  assert.deepEqual(folder.editablePaths, ["src"]);
  assert.equal(folder.setupCommand, "make");
  assert.deepEqual(folder.secrets, git.secrets);
  assert.equal(repoIssue(folder), null);
  // The agent and the metric step see no repository, so no repository file is read.
  assert.equal(agentRepoFields(folder).repository, undefined);
  assert.equal(isLocalRepo(withLocalFolder(git, "")), true);
});

test("the agent sees a local folder as provider local with its path, and a git source as before", () => {
  assert.deepEqual(agentRepoFields(localRepo("/Users/me/app")), {
    repository: undefined,
    repo_provider: "local",
    repo_branch: undefined,
    repo_path: "/Users/me/app",
  });
  assert.equal(agentRepoFields(localRepo("  ")).repo_path, undefined);
  const git = agentRepoFields({ ...emptyRepoDraft(), provider: "gitlab", repository: "acme/bot", branch: "dev" });
  assert.equal(git.repository, "acme/bot");
  assert.equal(git.repo_provider, "gitlab");
  assert.equal(git.repo_branch, "dev");
  assert.equal(git.repo_path, undefined);
});

test("a local folder runs only in a local box", () => {
  const catalog = {
    providers: [
      { id: "vercel", label: "Vercel" },
      { id: "docker", label: "Docker" },
    ],
    default_provider: "vercel",
  };
  assert.deepEqual(sandboxCatalogForRepo(catalog, localRepo("/Users/me/app")), {
    providers: [{ id: "docker", label: "Docker" }],
    default_provider: "docker",
  });
  assert.deepEqual(sandboxCatalogForRepo(catalog, emptyRepoDraft()), catalog);
});

test("a local folder keeps the Apple container box that the local server offers (SKY-878)", () => {
  const container = { id: "apple_container", label: "Apple container" };
  const catalog = { providers: [container], default_provider: "apple_container" };
  assert.deepEqual(sandboxCatalogForRepo(catalog, localRepo("/Users/me/app")), catalog);
  const mixed = { providers: [{ id: "vercel", label: "Vercel" }, container], default_provider: "vercel" };
  assert.deepEqual(sandboxCatalogForRepo(mixed, localRepo("/Users/me/app")), {
    providers: [container],
    default_provider: "apple_container",
  });
});

test("withTaskPatch drops the draft files when the local folder changes, and keeps them for the same folder", () => {
  const state = initialWizardV2State();
  const files = { "src/app.py": "x = 1\n" };
  const base = {
    ...state,
    task: { ...state.task, repo: localRepo("/Users/me/a") },
    workspace: { ...state.workspace, files },
  };
  assert.deepEqual(withTaskPatch(base, { repo: { ...localRepo("/Users/me/a"), setupCommand: "make" } }).workspace.files, files);
  assert.deepEqual(withTaskPatch(base, { repo: localRepo("/Users/me/b") }).workspace.files, {});
  assert.deepEqual(withTaskPatch(base, { repo: { ...emptyRepoDraft(), repository: "acme/bot" } }).workspace.files, {});
});

