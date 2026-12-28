/*
 * use-hardening.ts imports the wizard context (.tsx) and `@/` paths, which
 * node --test cannot load. Under `npm run test:unit` this file only spawns
 * itself in a jiti child, where the cases below run.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { fileURLToPath } from "node:url";

const self = fileURLToPath(import.meta.url);
const frontend = path.resolve(path.dirname(self), "../../../..");

if (!process.env.JITI_ALIAS) {
  void it("use-hardening tests pass under jiti", () => {
    // The hook reads the wizard through `./use-unified-wizard`, whose provider
    // needs a router, a session and a budget. The child aliases that import to
    // this stub, which serves the context a case puts on globalThis.
    const stubDir = mkdtempSync(path.join(tmpdir(), "use-hardening-"));
    const stub = path.join(stubDir, "wizard-stub.ts");
    writeFileSync(
      stub,
      "export const useWizardV2 = () => (globalThis as { __hardeningWizard?: unknown }).__hardeningWizard;\n",
    );
    // Without NODE_TEST_CONTEXT the child prints its own TAP report, not the
    // parent's binary test stream, so the `# fail 0` check below can read it.
    const { NODE_TEST_CONTEXT: _parent, ...env } = process.env;
    const result = spawnSync(path.join(frontend, "node_modules/.bin/jiti"), [self], {
      cwd: frontend,
      encoding: "utf8",
      env: {
        ...env,
        JITI_JSX: "1",
        JITI_ALIAS: JSON.stringify({ "@/": `${path.join(frontend, "src")}/`, "./use-unified-wizard": stub }),
      },
    });
    rmSync(stubDir, { recursive: true, force: true });
    assert.equal(result.status, 0, `${result.stdout}\n${result.stderr}`);
    assert.match(result.stdout, /# fail 0/);
  });
} else {
  const React = await import("react");
  // The classic JSX transform the test loader applies reads a global React.
  (globalThis as { React?: unknown }).React = React;
  const { registerHooks } = await import("node:module");
  // The wizard context pulls in a stylesheet, which Node cannot load.
  registerHooks({
    load: (url, context, next) =>
      url.endsWith(".css") ? { format: "module", source: "", shortCircuit: true } : next(url, context),
  });
  const { applyMetricFix, hardeningErrorText, hardeningTarget, requestHardeningJob, useHardening } = await import(
    "./use-hardening"
  );
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { createRoot } = await import("react-dom/client");
  const { JSDOM } = await import("jsdom");
  const { emptyRepoDraft, withLocalFolder } = await import("../lib/wizard-v2");
  const { msg } = await import("@/shared/lib/messages");
  const { buildActiveCatalog } = await import("@/shared/lib/messages.server");
  const { setClientLocale } = await import("@/shared/lib/runtime-locale");
  const { setServerMessages } = await import("@/shared/lib/runtime-messages");
  setServerMessages(buildActiveCatalog("en"), "en");
  setClientLocale("en");

  void describe("hardeningTarget", () => {
    void it("sends a valid repository draft as the run submit's repo target, trimmed and without secrets", () => {
      const target = hardeningTarget({
        ...emptyRepoDraft(),
        repository: "  acme/widgets ",
        branch: " main ",
        commit: "",
        editablePaths: [" src/ ", "", "  "],
        setupCommand: " pip install -e . ",
      });
      assert.deepEqual(target, {
        kind: "repo",
        repo: {
          provider: "github",
          repository: "acme/widgets",
          branch: "main",
          commit: null,
          editable_paths: ["src/"],
        },
        setup_command: "pip install -e .",
      });
      assert.equal(target?.repo?.secrets, undefined);
    });

    void it("marks a repository Skynet created", () => {
      const target = hardeningTarget({ ...emptyRepoDraft(), repository: "acme/new", createdBySkynet: true });
      assert.equal(target?.repo?.created_by_skynet, true);
      assert.equal(target?.setup_command, null);
    });

    void it("sends a folder source as the run submit's local target, with no git fields", () => {
      const repo = withLocalFolder(
        { ...emptyRepoDraft(), repository: "acme/widgets", branch: "main", editablePaths: [" src/ ", ""] },
        " /Users/me/widgets ",
      );
      const target = hardeningTarget({ ...repo, setupCommand: " make " });
      assert.deepEqual(target, {
        kind: "repo",
        repo: { provider: "local", path: "/Users/me/widgets", editable_paths: ["src/"] },
        setup_command: "make",
      });
    });

    void it("refuses a folder source without a folder, so no job starts", () => {
      assert.throws(() => hardeningTarget(withLocalFolder(emptyRepoDraft(), " ")), {
        message: "submit.v2.repo.issue.local_path",
      });
    });

    void it("sends no target for a setup without a repository", () => {
      assert.equal(hardeningTarget(null), null);
      assert.equal(hardeningTarget(undefined), null);
    });

    void it("refuses a broken repository draft with its issue key, so no job starts", () => {
      assert.throws(
        () => hardeningTarget({ ...emptyRepoDraft(), repository: "not a repo" }),
        { message: "submit.v2.repo.issue.repository" },
      );
      assert.throws(
        () => hardeningTarget({ ...emptyRepoDraft(), repository: "acme/widgets", editablePaths: [" "] }),
        { message: "submit.v2.repo.issue.paths" },
      );
    });
  });

  const settings = {
    rounds: 3,
    round_cap_usd: 2,
    attacker_model: "attacker",
    judge_model: "judge",
    view: "black_box" as const,
  };
  const scorer = { kind: "python" as const, metric_code: "def score(x):\n    return 1.0", timeout_seconds: 60 };

  void describe("requestHardeningJob", () => {
    void it("sends the repository target and the wizard budget id with the settings", async () => {
      const sent: unknown[] = [];
      const job = { id: "job-1" };
      const result = await requestHardeningJob(
        settings,
        "draft-1",
        { ...emptyRepoDraft(), repository: "acme/widgets" },
        scorer,
        async () => ({ id: "budget-1" }),
        async (body) => {
          sent.push(body);
          return job as never;
        },
      );
      assert.equal(result, job);
      assert.deepEqual(sent, [
        {
          ...settings,
          draft_id: "draft-1",
          target: {
            kind: "repo",
            repo: {
              provider: "github",
              repository: "acme/widgets",
              branch: null,
              commit: null,
              editable_paths: ["."],
            },
            setup_command: null,
          },
          binding_id: "budget-1",
          scorer,
        },
      ]);
    });

    void it("sends a null target without a repository", async () => {
      let body: { target?: unknown; binding_id?: unknown } | null = null;
      await requestHardeningJob(settings, "draft-1", null, scorer, async () => ({ id: "budget-2" }), async (b) => {
        body = b;
        return {} as never;
      });
      assert.equal(body!.target, null);
      assert.equal(body!.binding_id, "budget-2");
    });

    void it("opens no budget and sends no request for a broken repository", async () => {
      let budgets = 0;
      let creates = 0;
      await assert.rejects(
        requestHardeningJob(
          settings,
          "draft-1",
          { ...emptyRepoDraft(), repository: "not a repo" },
          scorer,
          async () => {
            budgets += 1;
            return { id: "budget-1" };
          },
          async () => {
            creates += 1;
            return {} as never;
          },
        ),
        { message: "submit.v2.repo.issue.repository" },
      );
      assert.equal(budgets, 0);
      assert.equal(creates, 0);
    });

    void it("opens no budget and sends no request without a scorer", async () => {
      let budgets = 0;
      let creates = 0;
      await assert.rejects(
        requestHardeningJob(
          settings,
          "draft-1",
          { ...emptyRepoDraft(), repository: "acme/widgets" },
          null,
          async () => {
            budgets += 1;
            return { id: "budget-1" };
          },
          async () => {
            creates += 1;
            return {} as never;
          },
        ),
        { message: "submit.v2.harden.no_scorer" },
      );
      assert.equal(budgets, 0);
      assert.equal(creates, 0);
    });
  });

  void describe("hardeningErrorText", () => {
    void it("translates the budget and repository issue keys", () => {
      assert.equal(hardeningErrorText(new Error("budget.invalid")), msg("budget.invalid"));
      assert.notEqual(msg("budget.invalid"), "budget.invalid");
      assert.equal(
        hardeningErrorText(new Error("submit.v2.repo.issue.repository")),
        msg("submit.v2.repo.issue.repository"),
      );
      assert.notEqual(msg("submit.v2.repo.issue.repository"), "submit.v2.repo.issue.repository");
    });

    void it("keeps a server message as it is", () => {
      assert.equal(hardeningErrorText(new Error("submit.v2.harden.no_scorer")), msg("submit.v2.harden.no_scorer"));
      assert.notEqual(msg("submit.v2.harden.no_scorer"), "submit.v2.harden.no_scorer");
      assert.equal(hardeningErrorText(new Error("A hardening job is already running.")), "A hardening job is already running.");
    });

    void it("falls back to the generic message for an empty error", () => {
      assert.equal(hardeningErrorText(new Error("")), msg("errors.generic"));
      assert.notEqual(msg("errors.generic"), "errors.generic");
      assert.equal(hardeningErrorText(undefined), msg("errors.generic"));
      assert.equal(hardeningErrorText({ detail: "x" }), msg("errors.generic"));
      assert.equal(hardeningErrorText("budget.invalid"), msg("errors.generic"));
    });

    void it("shows no toast for an aborted request", () => {
      const abort = new Error("The operation was aborted.");
      abort.name = "AbortError";
      assert.equal(hardeningErrorText(abort), null);
      assert.equal(hardeningErrorText(new DOMException("aborted", "AbortError")), null);
    });
  });

  // The hook as the wizard uses it: the wizard context's repository and
  // budget reach the create request that start() sends.
  void describe("useHardening start", () => {
    type Sent = { url: string; method?: string; body: Record<string, unknown> };

    const workspace = { metricCode: "def score(repo_path, case=None):\n    return 1.0", metricModel: null, metricTimeoutSeconds: 60 };
    const optimizer = {
      choice: "gepa",
      taskModel: null,
      reflectionModel: { name: "anthropic/reflect", token_source: "managed" },
      extraReflectionModels: [],
      proposer: {},
    };

    async function startWith(
      repo: unknown,
      ws: unknown = workspace,
      opt: unknown = optimizer,
      runSource = "local",
    ): Promise<{ sent: Sent[]; budgets: number; order: string[]; hasScorer: boolean }> {
      const sent: Sent[] = [];
      const order: string[] = [];
      let budgets = 0;
      (globalThis as { __hardeningWizard?: unknown }).__hardeningWizard = {
        state: { task: { repo }, workspace: ws, optimizer: opt },
        runSource,
        ensureBudget: async () => {
          budgets += 1;
          order.push("budget");
          return { id: "budget-9" };
        },
      };
      const realFetch = globalThis.fetch;
      globalThis.fetch = (async (url: string, init?: RequestInit) => {
        sent.push({ url: String(url), method: init?.method, body: JSON.parse(String(init?.body ?? "{}")) });
        if (init?.method === "POST") order.push("create");
        return new Response(JSON.stringify({ id: "job-9" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }) as typeof fetch;
      try {
        let start: ((s: typeof settings) => Promise<void>) | null = null;
        let hasScorer = false;
        const Probe = () => {
          const h = useHardening(false);
          start = h.start;
          hasScorer = h.hasScorer;
          return null;
        };
        renderToStaticMarkup(React.createElement(Probe));
        await start!(settings);
        return { sent, budgets, order, hasScorer };
      } finally {
        globalThis.fetch = realFetch;
      }
    }

    void it("a hosted run hardens without the user's CLI", async () => {
      const before = process.env.APP_LOCAL_MODE;
      process.env.APP_LOCAL_MODE = "1";
      try {
        const repo = { ...emptyRepoDraft(), repository: "acme/widgets" };
        const onCli = { ...optimizer, proposer: { subscription_cli: "codex" } };
        const model = async (runSource: string) => {
          const { sent } = await startWith(repo, workspace, onCli, runSource);
          return sent.find((request) => request.method === "POST")!.body.metric_model;
        };
        assert.deepEqual(await model("local"), { source: "cli", cli: "codex", model: null });
        assert.equal(await model("hosted"), undefined);
      } finally {
        if (before === undefined) delete process.env.APP_LOCAL_MODE;
        else process.env.APP_LOCAL_MODE = before;
      }
    });

    void it("opens the budget, then sends the wizard's repository target and budget id", async () => {
      const { sent, budgets, order } = await startWith({ ...emptyRepoDraft(), repository: " acme/widgets " });
      assert.equal(budgets, 1);
      assert.deepEqual(order, ["budget", "create"]);
      const create = sent.filter((r) => r.method === "POST");
      assert.equal(create.length, 1);
      assert.match(create[0]!.url, /\/hardening\/jobs$/);
      assert.equal(create[0]!.body.binding_id, "budget-9");
      assert.deepEqual(create[0]!.body.target, {
        kind: "repo",
        repo: { provider: "github", repository: "acme/widgets", branch: null, commit: null, editable_paths: ["."] },
        setup_command: null,
      });
      assert.equal(create[0]!.body.rounds, settings.rounds);
      assert.deepEqual(create[0]!.body.scorer, {
        kind: "python",
        metric_code: workspace.metricCode,
        timeout_seconds: 60,
      });
    });

    void it("sends the scorer model without a provider key, endpoint or secret", async () => {
      const { sent } = await startWith(
        { ...emptyRepoDraft(), repository: "acme/widgets" },
        {
          metricCode: "llm('x', model='anthropic/judge')",
          metricModel: {
            name: "anthropic/judge",
            token_source: "byok",
            byok_provider: "acme",
            base_url: "https://top.example",
            extra: {
              api_key: "sk-test-not-real",
              api_base: "https://base.example",
              base_url: "https://extra.example",
              top_p: 0.5,
            },
          },
          metricTimeoutSeconds: 60,
        },
      );
      const create = sent.filter((r) => r.method === "POST");
      assert.equal(create.length, 1);
      const scorer = create[0]!.body.scorer as Record<string, unknown>;
      assert.deepEqual(scorer.model, {
        name: "anthropic/judge",
        token_source: "byok",
        byok_provider: "acme",
        extra: { top_p: 0.5 },
      });
      assert.equal("secret" in scorer, false);
      const raw = JSON.stringify(create[0]!.body);
      for (const leak of ["sk-test-not-real", "top.example", "base.example", "extra.example"]) {
        assert.equal(raw.includes(leak), false, leak);
      }
    });

    const createdScorer = (sent: Sent[]) => {
      const create = sent.filter((r) => r.method === "POST");
      assert.equal(create.length, 1);
      return create[0]!.body.scorer as Record<string, unknown>;
    };
    const repo = { ...emptyRepoDraft(), repository: "acme/widgets" };
    const llmMetric = (call: string) => ({
      metricCode: `from openascent import llm\n\ndef score(repo_path, case=None):\n    return float(${call})`,
      metricModel: null,
      metricTimeoutSeconds: 60,
    });

    void it("gives an llm() metric without model= the reflection model, without its key", async () => {
      const { sent } = await startWith(repo, llmMetric("llm('judge this')"), {
        ...optimizer,
        reflectionModel: {
          name: "openai/reflect",
          token_source: "byok",
          byok_provider: "openai",
          extra: { api_key: "sk-test-not-real", temperature: 0.2 },
        },
      });
      const scorer = createdScorer(sent);
      assert.deepEqual(scorer.model, {
        name: "openai/reflect",
        token_source: "byok",
        byok_provider: "openai",
        extra: { temperature: 0.2 },
      });
      assert.equal(JSON.stringify(sent).includes("sk-test-not-real"), false);
    });

    void it("gives an llm() metric with one model= name that model, billed like the reflection model", async () => {
      const { sent } = await startWith(repo, llmMetric("llm('judge this', model='anthropic/judge')"));
      assert.deepEqual(createdScorer(sent).model, { name: "anthropic/judge", token_source: "managed" });
    });

    void it("bills a model= name that matches the task model like the reflection model, as the run does", async () => {
      // The repository run sends no task model, so the server never matches its name.
      const { sent } = await startWith(repo, llmMetric("llm('judge this', model='openai/task')"), {
        ...optimizer,
        taskModel: { name: "openai/task", token_source: "byok", byok_provider: "openai" },
      });
      assert.deepEqual(createdScorer(sent).model, { name: "openai/task", token_source: "managed" });
    });

    void it("gives a bare or same-provider BYOK model= name the reflection model's connection", async () => {
      const reflectionModel = { name: "openai/reflect", token_source: "byok", byok_provider: "openai" };
      for (const name of ["gpt-4o-mini", "openai/gpt-4o-mini"]) {
        const { sent } = await startWith(repo, llmMetric(`llm('judge this', model='${name}')`), {
          ...optimizer,
          reflectionModel,
        });
        assert.deepEqual(createdScorer(sent).model, { name, token_source: "byok", byok_provider: "openai" });
      }
      const { sent } = await startWith(repo, llmMetric("llm('judge this', model='anthropic/judge')"), {
        ...optimizer,
        reflectionModel,
      });
      assert.deepEqual(createdScorer(sent).model, { name: "anthropic/judge", token_source: "byok" });
    });

    void it("takes the connection from the reflection name when the BYOK reflection model has no byok_provider", async () => {
      for (const [reflectionName, provider] of [
        ["openai/gpt-4o", "openai"],
        ["gemini/gemini-2.5-pro", "google"],
      ]) {
        const { sent } = await startWith(repo, llmMetric("llm('judge this', model='gpt-4o-mini')"), {
          ...optimizer,
          reflectionModel: { name: reflectionName, token_source: "byok" },
        });
        assert.deepEqual(createdScorer(sent).model, {
          name: "gpt-4o-mini",
          token_source: "byok",
          byok_provider: provider,
        });
      }
    });

    void it("treats an extra reflection model name as a new config when the engine is not ShinkaEvolve", async () => {
      const { sent } = await startWith(repo, llmMetric("llm('judge this', model='gpt-4o-mini')"), {
        ...optimizer,
        reflectionModel: { name: "openai/reflect", token_source: "byok", byok_provider: "openai" },
        // Left over from an earlier ShinkaEvolve choice; GEPA does not use it.
        extraReflectionModels: [{ name: "gpt-4o-mini", token_source: "byok" }],
      });
      assert.deepEqual(createdScorer(sent).model, {
        name: "gpt-4o-mini",
        token_source: "byok",
        byok_provider: "openai",
      });
    });

    void it("gives a ShinkaEvolve extra reflection model name that role's config, with no byok_provider added", async () => {
      const { sent } = await startWith(repo, llmMetric("llm('judge this', model='gpt-4o-mini')"), {
        ...optimizer,
        choice: "shinka_evolve",
        reflectionModel: { name: "openai/reflect", token_source: "byok", byok_provider: "openai" },
        extraReflectionModels: [{ name: "gpt-4o-mini", token_source: "byok" }],
      });
      assert.deepEqual(createdScorer(sent).model, { name: "gpt-4o-mini", token_source: "byok" });
    });

    void it("gives an openai/ name on a custom-endpoint connection that connection", async () => {
      const { sent } = await startWith(repo, llmMetric("llm('judge this', model='openai/y')"), {
        ...optimizer,
        reflectionModel: { name: "openai/x", token_source: "byok", byok_provider: "together" },
      });
      assert.deepEqual(createdScorer(sent).model, {
        name: "openai/y",
        token_source: "byok",
        byok_provider: "together",
      });
    });

    void it("adds no model for a metric without llm() or with two model names", async () => {
      assert.equal("model" in createdScorer((await startWith(repo)).sent), false);
      const two = llmMetric("llm('a', model='x/one') + llm('b', model='x/two')");
      assert.equal("model" in createdScorer((await startWith(repo, two)).sent), false);
    });

    void it("sends no job and reports no scorer while metric.py is empty", async () => {
      const { sent, budgets, hasScorer } = await startWith(
        { ...emptyRepoDraft(), repository: "acme/widgets" },
        { ...workspace, metricCode: "  " },
      );
      assert.equal(hasScorer, false);
      assert.equal(budgets, 0);
      assert.equal(sent.filter((r) => r.method === "POST").length, 0);
    });

    void it("opens no budget and sends no job for a broken repository", async () => {
      const { sent, budgets } = await startWith({ ...emptyRepoDraft(), repository: "not a repo" });
      assert.equal(budgets, 0);
      assert.equal(sent.filter((r) => r.method === "POST").length, 0);
    });
  });

  const metric = "def score(repo_path, case=None):\n    value = run(repo_path)\n\n    return value\n";
  const fixDiff = [
    "diff --git a/metric.py b/metric.py",
    "--- a/metric.py",
    "+++ b/metric.py",
    "@@ -2,3 +2,4 @@ def score(repo_path, case=None):",
    "     value = run(repo_path)",
    "",
    "+    value = min(value, 1.0)",
    "     return value",
  ].join("\n");

  void describe("applyMetricFix", () => {
    void it("applies the metric.py hunk, with a blank context line the model wrote without its space", () => {
      assert.equal(
        applyMetricFix(metric, fixDiff),
        "def score(repo_path, case=None):\n    value = run(repo_path)\n\n    value = min(value, 1.0)\n    return value\n",
      );
    });

    void it("finds a hunk whose line number is off", () => {
      const shifted = fixDiff.replace("@@ -2,3 +2,4 @@", "@@ -9,3 +9,4 @@");
      assert.equal(applyMetricFix(metric, shifted), applyMetricFix(metric, fixDiff));
    });

    void it("returns null for a diff with no metric.py hunk, or one that does not match", () => {
      assert.equal(applyMetricFix(metric, fixDiff.replaceAll("metric.py", "run.py")), null);
      assert.equal(applyMetricFix(metric, ""), null);
      assert.equal(applyMetricFix("def score():\n    return 0\n", fixDiff), null);
    });
  });

  // The hook in a live React root: a fix decision and a stop reach the API,
  // and an approved fix reaches the editor's metric.py.
  void describe("useHardening fix and stop", () => {
    type Sent = { url: string; method?: string; body: Record<string, unknown> };
    const job = {
      id: "job-7",
      status: "waiting_fix",
      round: 1,
      rounds: 3,
      rounds_detail: [
        {
          index: 1,
          status: "waiting_fix",
          exploits: [],
          fix: { diff: fixDiff, checks: {}, user_decision: null },
        },
      ],
    };

    async function withHook(
      reply: (sent: Sent) => unknown,
      run: (h: ReturnType<typeof useHardening>) => Promise<void>,
    ): Promise<{ sent: Sent[]; patches: unknown[] }> {
      const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
      Object.assign(globalThis, {
        window: dom.window,
        document: dom.window.document,
        sessionStorage: dom.window.sessionStorage,
        IS_REACT_ACT_ENVIRONMENT: true,
      });
      const sent: Sent[] = [];
      const patches: unknown[] = [];
      (globalThis as { __hardeningWizard?: unknown }).__hardeningWizard = {
        state: {
          task: { repo: null },
          workspace: { metricCode: metric, metricModel: null, metricTimeoutSeconds: 60 },
          optimizer: { choice: "gepa", taskModel: null, reflectionModel: null, extraReflectionModels: [], proposer: {} },
        },
        ensureBudget: async () => ({ id: "budget-1" }),
        patchWorkspace: (patch: unknown) => patches.push(patch),
      };
      const realFetch = globalThis.fetch;
      globalThis.fetch = (async (url: string, init?: RequestInit) => {
        const one = { url: String(url), method: init?.method, body: JSON.parse(String(init?.body ?? "{}")) };
        sent.push(one);
        return new Response(JSON.stringify(reply(one)), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }) as typeof fetch;
      let current: ReturnType<typeof useHardening> | null = null;
      const Probe = () => {
        current = useHardening(true);
        return null;
      };
      const root = createRoot(document.getElementById("root")!);
      try {
        await React.act(async () => root.render(React.createElement(Probe)));
        assert.equal(current!.job?.id, "job-7");
        await React.act(async () => run(current!));
      } finally {
        await React.act(async () => root.unmount());
        globalThis.fetch = realFetch;
      }
      return { sent: sent.filter((r) => r.method === "POST"), patches };
    }

    void it("sends a reject with the user's note, and keeps metric.py", async () => {
      const { sent, patches } = await withHook(
        (r) => (r.method === "POST" ? { ...job, status: "running" } : job),
        (h) => h.decideFix(false, "It blocks valid answers."),
      );
      assert.equal(sent.length, 1);
      assert.match(sent[0]!.url, /\/hardening\/jobs\/job-7\/fix$/);
      assert.deepEqual(sent[0]!.body, { approve: false, note: "It blocks valid answers." });
      assert.deepEqual(patches, []);
    });

    void it("puts an approved fix in the editor's metric.py", async () => {
      const { sent, patches } = await withHook(
        (r) => (r.method === "POST" ? { ...job, status: "running" } : job),
        (h) => h.decideFix(true),
      );
      assert.deepEqual(sent[0]!.body, { approve: true });
      assert.deepEqual(patches, [{ metricCode: applyMetricFix(metric, fixDiff) }]);
    });

    void it("stops the job with the stop endpoint", async () => {
      const { sent } = await withHook(
        (r) => (r.method === "POST" ? { ...job, status: "clean_stop" } : job),
        (h) => h.stop(),
      );
      assert.equal(sent.length, 1);
      assert.match(sent[0]!.url, /\/hardening\/jobs\/job-7\/stop$/);
    });

    void it("times a status only when the reads saw its start and its end", async () => {
      const { mock } = await import("node:test");
      const dom = new JSDOM("<div id='root'></div>", { url: "https://app.test" });
      Object.assign(globalThis, {
        window: dom.window,
        document: dom.window.document,
        sessionStorage: dom.window.sessionStorage,
        IS_REACT_ACT_ENVIRONMENT: true,
      });
      let poll: () => void = () => {};
      Object.assign(dom.window, {
        setTimeout: (run: () => void) => {
          poll = run;
          return 1;
        },
        clearTimeout: () => {},
      });
      (globalThis as { __hardeningWizard?: unknown }).__hardeningWizard = {
        state: {
          task: { repo: null },
          workspace: { metricCode: metric, metricModel: null, metricTimeoutSeconds: 60 },
          optimizer: {
            choice: "gepa",
            taskModel: null,
            reflectionModel: null,
            extraReflectionModels: [],
            proposer: {},
          },
        },
        ensureBudget: async () => ({ id: "budget-1" }),
        patchWorkspace: () => {},
      };
      let now = 100_000;
      const clock = mock.method(Date, "now", () => now);
      let status = "preflight";
      const realFetch = globalThis.fetch;
      globalThis.fetch = (async () =>
        new Response(JSON.stringify({ ...job, status }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        })) as typeof fetch;
      let current: ReturnType<typeof useHardening> | null = null;
      const Probe = () => {
        current = useHardening(true);
        return null;
      };
      const root = createRoot(document.getElementById("root")!);
      const read = async (next: string, ms: number) => {
        status = next;
        now += ms;
        await React.act(async () => {
          poll();
          await new Promise((resolve) => setTimeout(resolve, 5));
        });
        assert.equal(current!.job?.status, next);
        return [current!.since, current!.timed];
      };
      try {
        await React.act(async () => {
          root.render(React.createElement(Probe));
          await new Promise((resolve) => setTimeout(resolve, 5));
        });
        // The first read found the job at work, so its start is unknown.
        assert.deepEqual([current!.since, current!.timed], [null, false]);
        assert.deepEqual(await read("running", 4000), [104_000, false]);
        // A read that brings no change keeps the start.
        assert.deepEqual(await read("running", 4000), [104_000, false]);
        assert.deepEqual(await read("waiting_review", 4000), [112_000, true]);
        await React.act(async () => {
          status = "running";
          await current!.verdict("e1", true);
        });
        assert.deepEqual([current!.since, current!.timed], [112_000, true]);
        // A long gap hides when the status changed.
        assert.deepEqual(await read("waiting_fix", 60_000), [null, false]);
      } finally {
        await React.act(async () => root.unmount());
        clock.mock.restore();
        globalThis.fetch = realFetch;
      }
    });
  });
}
