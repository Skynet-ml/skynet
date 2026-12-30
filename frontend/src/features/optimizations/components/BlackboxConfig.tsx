"use client";

import type { ReactNode } from "react";
import {
  Brain,
  Coins,
  Columns,
  Cpu,
  Database,
  DiceFive,
  DownloadSimple,
  Engine,
  FlagCheckered,
  Gauge,
  Gear,
  GitMerge,
  Globe,
  Key,
  Lock,
  Package,
  Repeat,
  Robot,
  ChartLineUp,
  RocketLaunch,
  Shuffle,
  Tag,
  Target,
  Terminal,
  Timer,
  Stack,
  Wallet,
} from "@/shared/ui/icons";
import { DEFAULT_HARNESS, harnessLabel } from "@/shared/lib/blackbox-harness";
import { runCliId, runCliLabel } from "@/shared/lib/cli-providers";
import { effortLabel } from "@/shared/lib/model-efforts";
import { SandboxProviderIcon, sandboxProviderLabel } from "@/shared/lib/sandbox-provider";
import { HelpTip } from "@/shared/ui/help-tip";
import { CliModelName } from "@/shared/ui/cli-model-name";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { ProgressBar } from "@/shared/ui/progress-bar";
import { ACTIVE_STATUSES } from "@/shared/constants/job-status";
import type {
  BlackboxBudget,
  BlackboxProposer,
  BlackboxRunRequest,
  BlackboxScorer,
  BlackboxStrategy,
  BlackboxTarget,
  OptimizationStatusResponse,
} from "@/shared/types/api";
import type { ApiSource } from "@/shared/lib/api-route";
import { formatMsg, msg } from "@/shared/lib/messages";
import { tip } from "@/shared/lib/tooltips";
import { perLocale } from "@/shared/lib/per-locale";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { formatBudgetUsd, formatCentsUsd } from "@/features/billing";
import { runEstimateLabelKey } from "@/features/local-runtime";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { TERMS } from "@/shared/lib/terms";
import {
  ConfigCarousel,
  ModelCard,
  SlideHeroCard,
  SlideMiniCard,
  SlideNote,
  SplitBar,
} from "./ConfigCarousel";
import { runtimeLabelKey } from "../lib/runtime-label";
import { budgetPaceLine, runBudgetMode } from "../lib/budget-pace";
import { limitPaceCents } from "../lib/run-lifecycle";

const BLACKBOX_SLIDES = perLocale(() => [
  {
    id: "general",
    label: msg("optimization.config.slide_general"),
    icon: <Tag className="size-5" />,
    tip: tip("config.section.general"),
  },
  {
    id: "optimization",
    label: `${msg("auto.features.optimizations.components.configtab.5")}${TERMS.optimization}`,
    icon: <Gear className="size-5" />,
    tip: tip("blackbox.config.section.optimization"),
  },
  {
    id: "budget",
    label: msg("submit.v2.optimizer.budget.title"),
    icon: <Wallet className="size-5" />,
    tip: tip("blackbox.config.section.budget"),
  },
  {
    id: "models",
    label: msg("auto.features.optimizations.components.configtab.6"),
    icon: <Cpu className="size-5" />,
    tip: tip("blackbox.config.section.models"),
  },
  {
    id: "target",
    label: msg("optimization.blackbox.config.slide_target"),
    icon: <Target className="size-5" />,
    tip: tip("blackbox.config.section.target"),
  },
  {
    id: "data",
    label: msg("auto.features.optimizations.components.configtab.8"),
    icon: <Database className="size-5" />,
    tip: tip("blackbox.config.section.data"),
  },
]);

function modelName(cfg: Record<string, unknown> | null): string {
  if (!cfg) return "—";
  const provider = typeof cfg.provider === "string" ? cfg.provider : "";
  const model = typeof cfg.model === "string" ? cfg.model : "";
  if (!model) return "—";
  return provider ? `${provider}/${model}` : model;
}

// Older payloads carry {provider, model} instead of the ModelConfig `name`;
// bridge both shapes into the card's expected `name` field.
function toModelCard(cfg: unknown): Record<string, unknown> | null {
  if (!cfg || typeof cfg !== "object" || Array.isArray(cfg)) return null;
  const record = cfg as Record<string, unknown>;
  return {
    ...record,
    name: typeof record.name === "string" && record.name ? record.name : modelName(record),
  };
}

function command(value: unknown): string | null {
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

function yesNo(v: boolean): string {
  return v
    ? msg("auto.features.optimizations.components.configtab.literal.14")
    : msg("auto.features.optimizations.components.configtab.literal.15");
}

type ConfigRow = { label: ReactNode; value: ReactNode; icon: ReactNode };

function MiniGrid({ rows }: { rows: ConfigRow[] }) {
  if (rows.length === 0) return null;
  return (
    <div>
      {rows.map((row, index) => (
        <SlideMiniCard key={index} label={row.label} value={row.value} icon={row.icon} />
      ))}
    </div>
  );
}

function CliLogo({ cli }: { cli: string }) {
  return <ProviderLogo slug={runCliId(cli)} size={16} />;
}

/** What a CLI run leaves out of the user's own setup, or that it uses all of it. */
function cliSetupText(setup: BlackboxProposer["cli_setup"]): string {
  const off = [
    ...(["instructions", "skills", "hooks", "mcp_servers"] as const)
      .filter((part) => setup?.[part] === false)
      .map((part) => msg(`submit.v2.run_cli.setup.${part}`)),
    ...(setup?.mcp_servers === false ? [] : (setup?.mcp_servers_off ?? [])),
  ];
  return off.length
    ? formatMsg("submit.v2.run_cli.setup.off", { parts: off.join(", ") })
    : msg("submit.v2.run_cli.setup.full");
}

/**
 * The harness a run's proposer uses. A stored run omits a harness it did not
 * choose (SKY-753), so this is the server default (Pi), or "custom" when the stored environment
 * record names the contract file's `[proposer] entry` command. Before staging,
 * a repository run may still get that command, so it shows no harness yet.
 */
export function runProposerHarness(
  proposer: Partial<BlackboxProposer> | null,
  target: Partial<BlackboxTarget>,
): string | null {
  if (!proposer) return null;
  if (proposer.harness) return proposer.harness;
  if (target.repo?.environment?.proposer_entry) return "custom";
  // SKY-1089 deletes every run from before the Pi default (SKY-1090), so an
  // unset harness always means Pi, never the old Codex default.
  return target.repo && !target.repo.environment ? null : DEFAULT_HARNESS;
}

// Marks where the command goes in the translated row text.
const COMMAND_SLOT = "\u0000";

/** Join a command's parts the way Python's `shlex.join` does, as the run-record note shows them. */
export function shellJoin(parts: readonly string[]): string {
  return parts
    .map((part) =>
      part && !/[^\w@%+=:,./-]/.test(part) ? part : `'${part.replaceAll("'", `'"'"'`)}'`,
    )
    .join(" ");
}

/**
 * The proposer row's text: the contract file's command when the run uses it,
 * else the harness name. The command is left-to-right text, so in Hebrew a
 * command such as `./run.sh --fast` keeps its punctuation in order.
 */
export function runProposerLabel(
  proposer: Partial<BlackboxProposer> | null,
  target: Partial<BlackboxTarget>,
): ReactNode {
  if (proposer?.subscription_cli) return runCliLabel(proposer.subscription_cli);
  const harness = runProposerHarness(proposer, target);
  if (!proposer || !harness) return null;
  const entry = target.repo?.environment?.proposer_entry;
  if (!entry || proposer.harness) return harnessLabel(harness);
  const [before, ...after] = formatMsg("submit.blackbox.review.proposer_file", {
    command: COMMAND_SLOT,
  }).split(COMMAND_SLOT);
  return (
    <>
      {before}
      <bdi dir="ltr">{shellJoin(entry)}</bdi>
      {after.join("")}
    </>
  );
}

/**
 * The score that stops a run's search: `[outcome] target` from ascent.toml
 * (SKY-691), or the retired `budget.stop_at_score` that runs stored before it carry.
 */
export function runStopScore(
  budget: Partial<BlackboxBudget>,
  target: Partial<BlackboxTarget>,
): number | null {
  const legacy = (budget as { stop_at_score?: number | null }).stop_at_score;
  return target.repo?.environment?.outcome?.target ?? legacy ?? null;
}

/**
 * Config view for a black-box run: the same carousel shell as the regular
 * path, with the payload grouped into general / optimization / models /
 * target & scorer / data slides. Reads the raw payload the wizard sent; the
 * scorer secret is deliberately never surfaced — only the scorer kind and,
 * for remote scorers, the endpoint URL.
 */
export function BlackboxConfigCard({
  job,
  payload,
  source,
}: {
  job: OptimizationStatusResponse;
  payload: Record<string, unknown>;
  source?: ApiSource;
}) {
  const locale = getActiveIntlLocale();
  const strategy = (payload.strategy ?? {}) as Partial<BlackboxStrategy>;
  const budget = (payload.budget ?? {}) as Partial<BlackboxBudget>;
  const target = (payload.target ?? {}) as Partial<BlackboxTarget>;
  const scorer = (payload.scorer ?? {}) as Partial<BlackboxScorer>;
  const proposer = (payload.proposer ?? null) as Partial<BlackboxProposer> | null;
  // A single ShinkaEvolve run has no coding-agent proposer, so it shows no
  // proposer rows.
  const shinkaRun = strategy.mode === "single" && strategy.engine === "shinka_evolve";
  const proposerLabel = runProposerLabel(proposer, target);
  const reflectionCard = toModelCard(payload.reflection_model_config);
  const taskCard = toModelCard(payload.task_model_config);
  const scorerModelCard = toModelCard(scorer.model);
  // The user's own CLI, for a run in the Mac app.
  const cli = proposer?.subscription_cli ?? null;
  const metricCli = (payload.metric_model ?? null) as BlackboxRunRequest["metric_model"];
  const noApiModels = cli != null && !reflectionCard && !taskCard && !scorerModelCard;
  const cliModelRows: ConfigRow[] = [];
  if (proposer && cli) {
    cliModelRows.push({
      label: msg("subscription.proposer.model_label"),
      value: (
        <CliModelName
          cli={cli}
          model={
            proposer.subscription_model && `${runCliId(cli)}/${proposer.subscription_model}`
          }
          name={proposer.subscription_model ?? msg("subscription.proposer.model_default")}
        />
      ),
      icon: <Cpu />,
    });
    if (proposer.subscription_effort) {
      cliModelRows.push({
        label: msg("agent.model_menu.effort_label"),
        value: effortLabel(proposer.subscription_effort),
        icon: <Brain />,
      });
    }
    if (metricCli) {
      cliModelRows.push({
        label: msg("submit.v2.run_cli.metric.label"),
        value: (
          <CliModelName
            cli={metricCli.cli}
            model={metricCli.model && `${runCliId(metricCli.cli)}/${metricCli.model}`}
            name={metricCli.model}
          />
        ),
        icon: <Cpu />,
      });
    } else if (!scorerModelCard && /\bllm\s*\(/.test(scorer.metric_code ?? "")) {
      cliModelRows.push({
        label: msg("submit.v2.run_cli.metric.label"),
        value: msg("submit.v2.run_cli.metric.same"),
        icon: <CliLogo cli={cli} />,
      });
    }
  }
  // A run stores the split it chose as ``split`` (SKY-1196); older runs stored
  // ``split_fractions``. A run with neither splits 70/15/15 and shows no row.
  const split = (payload.split ?? payload.split_fractions ?? null) as {
    train: number;
    val: number;
    test: number;
  } | null;
  const cases = Array.isArray(payload.cases) ? payload.cases.length : null;
  const objective = typeof payload.objective === "string" ? payload.objective : "";
  const background = typeof payload.background === "string" ? payload.background : "";
  const engine = job.blackbox_result?.engine_used ?? strategy.engine;
  const timeout =
    typeof scorer.timeout_seconds === "number"
      ? formatMsg("optimization.blackbox.config.scorer_timeout", {
          seconds: scorer.timeout_seconds,
        })
      : null;

  const strategyValue =
    strategy.mode === "single"
      ? msg("submit.blackbox.strategy.single")
      : msg("submit.blackbox.strategy.auto");

  const targetValue =
    target.kind === "agent"
      ? [target.harness ? harnessLabel(target.harness) : null, target.model]
          .filter(Boolean)
          .join(" · ") || msg("optimization.blackbox.config.target_agent")
      : msg("optimization.blackbox.config.target_text");

  const install = command(scorer.install_command);
  const scorerValue =
    scorer.kind === "remote"
      ? `${msg("submit.blackbox.scorer.kind.remote")} · ${scorer.url ?? "—"}`
      : msg("submit.blackbox.scorer.kind.python");

  const holdout = split != null && (split.val > 0 || split.test > 0);

  const name = command(payload.name) ?? command(job.name) ?? "—";
  const description = command(payload.description) ?? command(job.description);
  const isPrivate = typeof payload.is_private === "boolean" ? payload.is_private : null;
  const tokenSource =
    payload.token_source === "byok" || payload.token_source === "managed"
      ? payload.token_source
      : null;
  const runtime = command(payload.proposer_runtime);
  // Runs stored before SKY-606 name no provider; they show no row.
  const sandboxProvider = command(payload.sandbox_provider);
  const hasCostCap = "max_cost_cents" in payload || "estimated_cents_low" in payload;
  const costCap = typeof payload.max_cost_cents === "number" ? payload.max_cost_cents : null;
  const estimateLow =
    typeof payload.estimated_cents_low === "number" ? payload.estimated_cents_low : null;
  const estimateHigh =
    typeof payload.estimated_cents_high === "number" ? payload.estimated_cents_high : null;

  const generalRows: ConfigRow[] = [];
  if (isPrivate != null) {
    generalRows.push({
      label: msg("submit.basics.privacy.label"),
      value: isPrivate ? msg("submit.basics.privacy.private") : msg("submit.basics.privacy.public"),
      icon: isPrivate ? <Lock /> : <Globe />,
    });
  }
  if (tokenSource && !noApiModels) {
    generalRows.push({
      label: msg("submit.budget.billing_source"),
      value: tokenSource === "byok" ? msg("billing.mode.byok") : msg("billing.mode.managed"),
      icon: tokenSource === "byok" ? <Key /> : <Coins />,
    });
  }
  if (runtime) {
    const runtimeKey = runtimeLabelKey(runtime);
    generalRows.push({
      label: msg("optimization.config.runtime"),
      value: runtimeKey ? msg(runtimeKey) : runtime,
      icon: <RocketLaunch />,
    });
  }
  if (sandboxProvider) {
    generalRows.push({
      label: msg("submit.v2.optimizer.sandbox.label"),
      value: sandboxProviderLabel(sandboxProvider),
      icon: <SandboxProviderIcon id={sandboxProvider} />,
    });
  }
  // A This Mac run with no limit shows no money limit.
  const budgetMode = runBudgetMode(job, isLocalMode(), source);
  const moneyBudget = budgetMode.kind === "money";
  const spend = moneyBudget ? job.execution_budget : null;
  const spendCapped = spend != null && !spend.uncapped;
  const spendUsed = spend ? limitPaceCents(spend) : null;
  const pace =
    moneyBudget && ACTIVE_STATUSES.has(job.status)
      ? budgetPaceLine(job.latest_metrics ?? {})
      : null;
  const paceText =
    pace == null
      ? null
      : pace.kind === "calibrating"
        ? msg("usage_tab.pace.calibrating")
        : formatMsg(
            pace.kind === "iterations" ? "usage_tab.pace.iterations" : "usage_tab.pace.evaluations",
            { count: pace.count },
          );
  const budgetRows: ConfigRow[] = [];
  if (spend && spendUsed) {
    const spent = formatCentsUsd(spendUsed.spentCents, locale);
    budgetRows.push({
      label: msg("usage_tab.summary.spent"),
      value: spendCapped
        ? formatMsg("usage_tab.pace.spent_of_limit", {
            spent,
            limit: formatBudgetUsd(String(spend.total_cents), locale),
          })
        : formatMsg("usage_tab.pace.spent_uncapped", { spent }),
      icon: <Wallet />,
    });
  }
  const estimateLabelKey = runEstimateLabelKey(tokenSource, isLocalMode());
  if (estimateLabelKey && estimateLow != null && estimateHigh != null) {
    budgetRows.push({
      label: <HelpTip text={tip("submit.estimate")}>{msg(estimateLabelKey)}</HelpTip>,
      // Isolate "low–high" as one LTR run (U+2066…U+2069) so the dash between
      // the two number groups doesn't flip them under RTL.
      value: formatMsg("submit.summary.estimate_range", {
        low: `⁦${formatCentsUsd(estimateLow, locale)}`,
        high: `${formatCentsUsd(estimateHigh, locale)}⁩`,
      }),
      icon: <Coins />,
    });
  }

  const seed = payload.seed_candidate;
  const seedValue =
    typeof seed === "string" && seed.trim() !== ""
      ? formatMsg("submit.blackbox.review.start_text", { chars: seed.length })
      : seed && typeof seed === "object" && Object.keys(seed).length > 0
        ? formatMsg("submit.blackbox.review.start_parts", { n: Object.keys(seed).length })
        : msg("submit.blackbox.review.start_none");

  budgetRows.push({
    label: (
      <HelpTip text={tip("blackbox.config.budget_runs")}>
        {msg("optimization.blackbox.config.budget_runs_label")}
      </HelpTip>
    ),
    value: budget.max_scorer_runs == null ? msg("submit.v2.optimizer.budget.no_limit") : String(budget.max_scorer_runs),
    icon: <Gauge />,
  });
  if (budget.max_iterations != null) {
    budgetRows.push({
      label: (
        <HelpTip text={tip("blackbox.config.budget_iterations")}>
          {msg("optimization.blackbox.config.budget_iterations_label")}
        </HelpTip>
      ),
      value: String(budget.max_iterations),
      icon: <Repeat />,
    });
  }
  const stopScore = runStopScore(budget, target);
  if (stopScore != null) {
    budgetRows.push({
      label: msg("optimization.blackbox.config.budget_stop_label"),
      value: String(stopScore),
      icon: <FlagCheckered />,
    });
  }
  const optimizationRows: ConfigRow[] = [
    {
      label: (
        <HelpTip text={tip("submit.blackbox.seed")}>
          {msg("submit.blackbox.start.seed_label")}
        </HelpTip>
      ),
      value: seedValue,
      icon: <Stack />,
    },
  ];
  if (proposer && (cli || !shinkaRun)) {
    if (proposerLabel) {
      optimizationRows.push({
        label: (
          <HelpTip text={tip("submit.blackbox.proposer")}>
            {msg("submit.blackbox.review.proposer")}
          </HelpTip>
        ),
        value: proposerLabel,
        icon: cli ? <CliLogo cli={cli} /> : <Robot />,
      });
    }
    if (cli) {
      optimizationRows.push({
        label: msg("submit.v2.run_cli.setup.title"),
        value: cliSetupText(proposer.cli_setup),
        icon: <Gear />,
      });
    }
    if (typeof proposer.ralph === "boolean") {
      optimizationRows.push({
        label: (
          <HelpTip text={tip("submit.blackbox.proposer_ralph")}>
            {msg("submit.blackbox.proposer.ralph")}
          </HelpTip>
        ),
        value: yesNo(proposer.ralph),
        icon: <Repeat />,
      });
    }
    const proposerInstall = command(proposer.install_command);
    if (proposerInstall) {
      optimizationRows.push({
        label: msg("optimization.config.proposer_install"),
        value: proposerInstall,
        icon: <Terminal />,
      });
    }
    const proposerRun = command(proposer.run_command);
    if (proposerRun) {
      optimizationRows.push({
        label: msg("optimization.config.proposer_run"),
        value: proposerRun,
        icon: <Terminal />,
      });
    }
  }

  const targetRows: ConfigRow[] = [];
  if (typeof target.timeout_seconds === "number") {
    targetRows.push({
      label: (
        <HelpTip text={tip("config.target_timeout")}>
          {msg("optimization.config.target_timeout")}
        </HelpTip>
      ),
      value: formatMsg("optimization.config.seconds", { seconds: target.timeout_seconds }),
      icon: <Timer />,
    });
  }
  if (typeof target.concurrency === "number") {
    targetRows.push({
      label: (
        <HelpTip text={tip("config.target_concurrency")}>
          {msg("optimization.config.target_concurrency")}
        </HelpTip>
      ),
      value: String(target.concurrency),
      icon: <Columns />,
    });
  }
  for (const [key, labelKey] of [
    ["setup_command", "optimization.config.target_setup"],
    ["install_command", "optimization.config.target_install"],
    ["run_command", "optimization.config.target_run"],
  ] as const) {
    const value = command(target[key]);
    if (value) {
      targetRows.push({
        label: msg(labelKey),
        value,
        icon: <Terminal />,
      });
    }
  }
  if (timeout) {
    targetRows.push({
      label: msg("optimization.blackbox.config.scorer_timeout_label"),
      value: timeout,
      icon: <Timer />,
    });
  }
  if (install) {
    targetRows.push({
      label: msg("optimization.blackbox.config.scorer_install_label"),
      value: install,
      icon: <DownloadSimple />,
    });
  }
  const pinned = Array.isArray(scorer.dependency_lock?.requirements)
    ? scorer.dependency_lock.requirements.filter((r): r is string => typeof r === "string")
    : [];
  if (pinned.length > 0) {
    targetRows.push({
      label: msg("optimization.config.scorer_packages"),
      value: pinned.join(", "),
      icon: <Package />,
    });
  }

  const shuffleVal = payload.shuffle != null ? Boolean(payload.shuffle) : null;
  const seedVal = (payload.seed ?? job.seed) as number | null | undefined;
  const dataRows: ConfigRow[] = [];
  if (shuffleVal != null) {
    dataRows.push({
      label: (
        <HelpTip text={tip("data.shuffle_explanation")}>
          {msg("auto.features.optimizations.components.configtab.13")}
        </HelpTip>
      ),
      value: shuffleVal
        ? msg("auto.features.optimizations.components.configtab.literal.16")
        : msg("auto.features.optimizations.components.configtab.literal.17"),
      icon: <Shuffle />,
    });
  }
  if (seedVal != null) {
    dataRows.push({
      label: (
        <HelpTip text={tip("data.seed")}>
          {msg("auto.features.optimizations.components.configtab.14")}
        </HelpTip>
      ),
      value: String(seedVal),
      icon: <DiceFive />,
    });
  }

  return (
    <>
      <ConfigCarousel
        slides={BLACKBOX_SLIDES}
        renderSlide={(activeSlide) => (
          <>
            {activeSlide === 0 && (
              <div className="flex flex-col">
                <div className="flex flex-col">
                  <SlideHeroCard
                    index={0}
                    label={
                      <>
                        {msg("auto.features.submit.components.steps.summarystep.3")}
                        {TERMS.optimization}
                      </>
                    }
                    value={name}
                    icon={<Tag />}
                  />
                  <SlideHeroCard
                    index={1}
                    label={
                      <>
                        {msg("auto.features.submit.components.steps.summarystep.4")}
                        {TERMS.optimization}
                      </>
                    }
                    value={msg("submit.recipe.anything.title")}
                    icon={<ChartLineUp />}
                  />
                </div>
                <MiniGrid rows={generalRows} />
                {description && (
                  <SlideNote label={msg("optimization.config.description")} text={description} />
                )}
              </div>
            )}

            {activeSlide === 1 && (
              <div className="flex flex-col">
                <div className="flex flex-col">
                  <SlideHeroCard
                    index={0}
                    label={
                      <HelpTip text={tip("blackbox.config.strategy")}>
                        {msg("optimization.blackbox.config.strategy")}
                      </HelpTip>
                    }
                    value={strategyValue}
                    icon={<GitMerge />}
                  />
                  <SlideHeroCard
                    index={1}
                    label={
                      <HelpTip text={tip("blackbox.config.engine")}>
                        {msg("optimization.blackbox.config.engine")}
                      </HelpTip>
                    }
                    value={engine ?? "—"}
                    icon={<Engine />}
                  />
                </div>
                <MiniGrid rows={optimizationRows} />
                {objective && (
                  <SlideNote
                    label={
                      <HelpTip text={tip("submit.blackbox.objective")}>
                        {msg("submit.blackbox.start.objective_label")}
                      </HelpTip>
                    }
                    text={objective}
                  />
                )}
                {background && (
                  <SlideNote
                    label={
                      <HelpTip text={tip("submit.blackbox.background")}>
                        {msg("submit.blackbox.start.background_label")}
                      </HelpTip>
                    }
                    text={background}
                  />
                )}
              </div>
            )}

            {activeSlide === 2 && (
              <div className="flex flex-col">
                {budgetMode.kind === "no_limit" && (
                  <SlideHeroCard
                    index={0}
                    label={msg("submit.budget.label")}
                    value={msg("submit.v2.optimizer.budget.no_limit")}
                    icon={<Coins />}
                  />
                )}
                {moneyBudget && hasCostCap && (
                  <SlideHeroCard
                    index={0}
                    label={msg("submit.budget.label")}
                    value={
                      costCap != null
                        ? formatCentsUsd(costCap, locale)
                        : msg("submit.budget.uncapped_short")
                    }
                    icon={<Coins />}
                  />
                )}
                {spendCapped && spendUsed && (
                  <div className="py-2.5">
                    <ProgressBar
                      value={spendUsed.usedCents}
                      max={spend.total_cents}
                      aria-label={msg("submit.budget.label")}
                    />
                  </div>
                )}
                <MiniGrid rows={budgetRows} />
                {paceText && (
                  <div aria-live="polite">
                    <SlideNote label={msg("usage_tab.pace.title")} text={paceText} />
                  </div>
                )}
              </div>
            )}

            {activeSlide === 3 && (
              <div>
                <MiniGrid rows={cliModelRows} />
                {reflectionCard || taskCard || scorerModelCard || target.model ? (
                  <div className="flex flex-col">
                    {reflectionCard && (
                      <ModelCard
                        label={msg("optimization.blackbox.config.reflection_model")}
                        labelTip={tip("blackbox.config.reflection_model")}
                        cfg={reflectionCard}
                      />
                    )}
                    {scorerModelCard && (
                      <ModelCard
                        label={msg("submit.blackbox.roles.scoring.label")}
                        labelTip={tip("submit.blackbox.scorer_model")}
                        cfg={scorerModelCard}
                      />
                    )}
                    {taskCard && (
                      <ModelCard
                        label={msg("submit.blackbox.roles.task.label")}
                        labelTip={tip("config.task_model")}
                        cfg={taskCard}
                      />
                    )}
                    {target.kind === "agent" && target.model && (
                      <ModelCard
                        label={msg("submit.blackbox.start.agent_model_label")}
                        labelTip={tip("blackbox.config.agent_model")}
                        cfg={{ name: target.model }}
                        params={false}
                      />
                    )}
                  </div>
                ) : cli ? null : (
                  <p className="py-12 text-center text-sm text-muted-foreground">
                    {msg("submit.blackbox.roles.scoring.deterministic_desc")}
                  </p>
                )}
              </div>
            )}

            {activeSlide === 4 && (
              <div className="flex flex-col">
                <div className="flex flex-col">
                  <SlideHeroCard
                    index={0}
                    label={
                      <HelpTip text={tip("blackbox.config.target")}>
                        {msg("optimization.blackbox.config.target")}
                      </HelpTip>
                    }
                    value={targetValue}
                    icon={<Target />}
                  />
                  <SlideHeroCard
                    index={1}
                    label={
                      <HelpTip text={tip("blackbox.config.scorer")}>
                        {msg("optimization.blackbox.config.scorer")}
                      </HelpTip>
                    }
                    value={scorerValue}
                    icon={<Gauge />}
                  />
                </div>
                <MiniGrid rows={targetRows} />
              </div>
            )}

            {activeSlide === 5 && (
              <div className="flex flex-col">
                <div className="flex flex-col">
                  <SlideHeroCard
                    index={0}
                    label={
                      <HelpTip text={tip("blackbox.config.cases")}>
                        {msg("optimization.blackbox.config.cases")}
                      </HelpTip>
                    }
                    value={
                      cases != null && cases > 0
                        ? formatMsg("optimization.blackbox.config.cases_count", { n: cases })
                        : msg("submit.blackbox.review.cases_none")
                    }
                    icon={<Database />}
                  />
                </div>
                {split &&
                  (holdout ? (
                    <div className="flex flex-col gap-1 border-b border-border/40 py-2.5">
                      <div className="flex items-center gap-2.5">
                        <span className="text-muted-foreground [&_svg]:size-3.5">
                          <Shuffle className="size-4" aria-hidden="true" />
                        </span>
                        <p className="text-xs text-muted-foreground">
                          <HelpTip text={tip("blackbox.config.split")}>
                            {msg("optimization.blackbox.config.split")}
                          </HelpTip>
                        </p>
                      </div>
                      <SplitBar fractions={split} />
                    </div>
                  ) : (
                    <MiniGrid
                      rows={[
                        {
                          label: (
                            <HelpTip text={tip("blackbox.config.split_all")}>
                              {msg("optimization.blackbox.config.split")}
                            </HelpTip>
                          ),
                          value: msg("optimization.blackbox.config.split_all"),
                          icon: <Shuffle />,
                        },
                      ]}
                    />
                  ))}
                <MiniGrid rows={dataRows} />
              </div>
            )}
          </>
        )}
      />
    </>
  );
}
