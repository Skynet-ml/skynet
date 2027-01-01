"use client";

import type { ReactNode } from "react";
import {
  Brain,
  Coins,
  Cpu,
  FolderOpen,
  GitBranch,
  Globe,
  Key,
  Lightbulb,
  Lock,
  Tag,
  TextAlignLeft,
  User,
  Wallet,
  Warning,
  Engine,
  Hash,
  Repeat,
} from "@/shared/ui/icons";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import {
  SummaryTabs,
  SummaryRow as Row,
  SummaryTextRow as TextRow,
  SummaryModel as ReadOnlyModel,
} from "@/shared/ui/run-summary";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { runCliId } from "@/shared/lib/cli-providers";
import { CliModelName } from "@/shared/ui/cli-model-name";
import { effortLabel } from "@/shared/lib/model-efforts";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { tip } from "@/shared/lib/tooltips";
import type { ModelConfig } from "@/shared/types/api";
import { HARDENING_SURVIVED, hardeningSurvived, type HardeningJob } from "@/shared/types/hardening";
import { useWizardV2ShellOptional } from "../../hooks/use-unified-wizard";
import { economyEligible } from "../../lib/model-config";
import { cliReflects, runOptimizer } from "../../lib/run-cli";
import { isLocalRepo, type WizardV2State } from "../../lib/wizard-v2";
import { v2Msg } from "./ArtifactConfirmCard";
import { optimizerLabel } from "./OptimizerPicker";

const DASH = "—";
const ICON = "size-3.5 shrink-0";

const TAB_ICONS: Record<OverviewTab, ReactNode> = {
  general: <User className={ICON} aria-hidden />,
  models: <Cpu className={ICON} aria-hidden />,
  budget: <Coins className={ICON} aria-hidden />,
};

type OverviewTab = "general" | "models" | "budget";

/**
 * The wizard's last screen: what the run will optimize, on what, with which
 * optimizer, and how far hardening got. Run lives here, below
 * it, so it never sits over the code editors. The details sit in tabs so the
 * whole setup reads at a glance without a long scroll.
 */
export function RunOverview({
  state,
  guided,
  hardening = null,
  localRun,
}: {
  state: WizardV2State;
  guided: boolean;
  /** The run runs on This Mac, so its limit is a usage limit at API value; the wizard's when absent. */
  localRun?: boolean;
  /** The setup's hardening job; a job that ended well adds its line under the title. */
  hardening?: HardeningJob | null;
}) {
  const t = (key: string, params?: Record<string, string | number>) => v2Msg(key, guided, params);
  const locale = getActiveIntlLocale();
  const fmt = (n: number) => new Intl.NumberFormat(locale).format(n);
  const { task, workspace, meta } = state;
  const shell = useWizardV2ShellOptional();
  const usageLimit = localRun ?? shell?.localRun ?? false;
  const noApiModels = shell?.noApiModels ?? false;
  // The user's CLIs are on this Mac, so a hosted run uses none.
  const onCli =
    shell?.runSource !== "hosted" &&
    cliReflects(state.optimizer.proposer, state.optimizer.choice);
  const { subscription_cli: cli, subscription_model: cliModel, subscription_effort: cliEffort } =
    state.optimizer.proposer;
  const optimizer = onCli ? runOptimizer(state.optimizer) : state.optimizer;
  // A repository run reads its own files, so it has no data tab.
  const tabs: readonly OverviewTab[] = ["general", "models", "budget"];
  const reflectionModels = [optimizer.reflectionModel, ...optimizer.extraReflectionModels].filter(
    (m): m is NonNullable<typeof m> => m != null,
  );
  const byok = meta.tokenSource === "byok";
  const economyRoles = [
    [t("submit.v2.optimizer.models.task.label"), optimizer.taskModel],
    [t("submit.v2.optimizer.models.reflection.label"), optimizer.reflectionModel],
  ] as const;
  const economyNames = economyRoles
    .filter(([, config]) => config?.economy_mode && economyEligible(config))
    .map(([role]) => role);
  const limit = optimizer.budgetUncapped
    ? msg("submit.budget.uncapped_short" as MessageKey)
    : optimizer.maxCostCents != null
      ? // The billing barrel pulls in CSS, so the cap formats here; it is whole cents.
        new Intl.NumberFormat(locale, { style: "currency", currency: "USD" }).format(
          optimizer.maxCostCents / 100,
        )
      : DASH;

  return (
    <div className="flex max-h-full min-h-0 flex-col overflow-hidden rounded-2xl border border-border/50 bg-card/80 backdrop-blur-xl">
      {/* A div: the phone rule for `header` in globals.css would move the title off the line of StepFrame's. */}
      <div className="shrink-0 space-y-3 border-b border-border/40 px-4 py-3 sm:px-6">
        <div className="space-y-1">
          <h3 className="text-lg font-semibold tracking-tight text-foreground">
            {t("submit.v2.overview.title")}
          </h3>
          <p className="text-sm text-balance text-muted-foreground">{t("submit.v2.overview.desc")}</p>
        </div>
        {hardening && HARDENING_SURVIVED.has(hardening.status) && (
          <p className="text-sm text-muted-foreground">
            {hardeningSurvived(hardening) > 0
              ? t("submit.v2.overview.hardening_survived", { n: fmt(hardeningSurvived(hardening)) })
              : hardening.status === "budget_stop"
                ? t("submit.v2.harden.budget", { k: hardening.round, m: hardening.fixed_count })
                : t("submit.v2.harden.clean", { k: hardening.round })}
          </p>
        )}
        {hardening?.noise && HARDENING_SURVIVED.has(hardening.status) && (
          <p className="text-sm text-muted-foreground">
            {hardening.noise.skipped ? (
              <>
                {t("submit.v2.harden.noise.skipped")} <bdi dir="auto">{hardening.noise.reason}</bdi>
              </>
            ) : (
              t("submit.v2.harden.noise.scores", {
                scores: hardening.noise.scores.map(fmt).join(", "),
                spread: hardening.noise.spread === null ? "–" : fmt(hardening.noise.spread),
              })
            )}
          </p>
        )}
        <HostedBlockNotice />
      </div>
      <SummaryTabs
        tabs={tabs.map((id) => ({
          id,
          label: t(`submit.v2.overview.tab.${id}`),
          icon: TAB_ICONS[id],
        }))}
        label={t("submit.v2.overview.tabs_label")}
      >
        {(current) => (
          <>
            {current === "general" && (
              <>
                <TextRow
                  icon={<Lightbulb className={ICON} aria-hidden />}
                  label={t("submit.v2.task.objective_label")}
                >
                  {task.objective}
                </TextRow>
                {task.background.trim() && (
                  <TextRow
                    icon={<TextAlignLeft className={ICON} aria-hidden />}
                    label={t("submit.v2.task.background_label")}
                  >
                    {task.background}
                  </TextRow>
                )}
                {meta.name.trim() && (
                  <Row
                    icon={<Tag className={ICON} aria-hidden />}
                    label={t("submit.v2.overview.row.name")}
                    help={tip("submit.name")}
                  >
                    <span dir="auto">{meta.name}</span>
                  </Row>
                )}
                {isLocalRepo(task.repo) ? (
                  <Row
                    icon={<FolderOpen className={ICON} aria-hidden />}
                    label={t("submit.v2.repo.folder.label")}
                  >
                    <span className="wrap-anywhere font-mono" dir="ltr">
                      {task.repo.localPath?.trim()}
                    </span>
                  </Row>
                ) : (
                  <Row
                    icon={<GitBranch className={ICON} aria-hidden />}
                    label={t("submit.v2.repo.repository_label")}
                  >
                    <span className="wrap-anywhere font-mono" dir="ltr">
                      {task.repo.repository}
                      {/* The no-break space keeps the "@" with what it points at. */}
                      {task.repo.commit.trim()
                        ? ` @\u00a0${task.repo.commit.trim().slice(0, 7)}`
                        : task.repo.branch.trim()
                          ? ` @\u00a0${task.repo.branch.trim()}`
                          : ""}
                    </span>
                  </Row>
                )}
                <Row
                  icon={<Engine className={ICON} aria-hidden />}
                  label={msg("submit.v2.stage.optimizer" as MessageKey)}
                  help={tip("optimizer.choice")}
                >
                  <bdi>{optimizerLabel(optimizer.choice, guided)}</bdi>
                </Row>
                <Row
                  icon={
                    meta.isPrivate ? (
                      <Lock className={ICON} aria-hidden />
                    ) : (
                      <Globe className={ICON} aria-hidden />
                    )
                  }
                  label={msg("submit.basics.privacy.label")}
                  help={tip("submit.privacy")}
                >
                  {msg(
                    meta.isPrivate
                      ? "submit.basics.privacy.private"
                      : "submit.basics.privacy.public",
                  )}
                </Row>
                {!noApiModels && (
                  <Row
                    icon={
                      byok ? (
                        <Key className={ICON} aria-hidden />
                      ) : (
                        <Coins className={ICON} aria-hidden />
                      )
                    }
                    label={msg("submit.budget.billing_source")}
                    help={msg(byok ? "billing.mode.byok_hint" : "billing.mode.managed_hint")}
                  >
                    {msg(byok ? "billing.mode.byok" : "billing.mode.managed")}
                  </Row>
                )}
              </>
            )}
            {current === "models" && (
              <div className="space-y-3">
                {onCli && cli && (
                  <>
                    <Row
                      icon={<Cpu className={ICON} aria-hidden />}
                      label={msg("subscription.proposer.model_label")}
                    >
                      <CliModelName
                        cli={cli}
                        model={cliModel && `${runCliId(cli)}/${cliModel}`}
                        name={cliModel ?? msg("subscription.proposer.model_default")}
                      />
                    </Row>
                    {cliEffort && (
                      <Row
                        icon={<Brain className={ICON} aria-hidden />}
                        label={msg("agent.model_menu.effort_label")}
                      >
                        {effortLabel(cliEffort)}
                      </Row>
                    )}
                  </>
                )}
                {!onCli && (
                  <ReadOnlyModel
                    role={t("submit.v2.optimizer.models.task.label")}
                    config={optimizer.taskModel}
                  />
                )}
                {reflectionModels.length ? (
                  reflectionModels.map((m, i) => (
                    <ReadOnlyModel
                      key={`${m.name}-${i}`}
                      role={t("submit.v2.optimizer.models.reflection.label")}
                      config={m}
                    />
                  ))
                ) : onCli ? (
                  <Row
                    icon={<Cpu className={ICON} aria-hidden />}
                    label={t("submit.v2.optimizer.models.reflection.label")}
                  >
                    {msg("submit.v2.run_cli.metric.same")}
                  </Row>
                ) : (
                  <ReadOnlyModel
                    role={t("submit.v2.optimizer.models.reflection.label")}
                    config={null}
                  />
                )}
              </div>
            )}
            {current === "budget" && (
              <>
                {!noApiModels && (
                  <Row
                    icon={<Wallet className={ICON} aria-hidden />}
                    label={msg(usageLimit ? "submit.budget.local_label" : "submit.budget.label")}
                    help={usageLimit ? undefined : tip("submit.cost_ceiling")}
                  >
                    <bdi className="tabular-nums">{limit}</bdi>
                  </Row>
                )}
                <Row
                  icon={<Hash className={ICON} aria-hidden />}
                  label={t("submit.v2.optimizer.budget.max_runs")}
                >
                  <bdi className="font-mono tabular-nums">
                    {optimizer.budget.max_scorer_runs == null
                      ? t("submit.v2.optimizer.budget.no_limit")
                      : fmt(optimizer.budget.max_scorer_runs)}
                  </bdi>
                </Row>
                {optimizer.budget.max_iterations != null && (
                  <Row
                    icon={<Repeat className={ICON} aria-hidden />}
                    label={t("submit.v2.optimizer.budget.max_iterations")}
                  >
                    <bdi className="font-mono tabular-nums">
                      {fmt(optimizer.budget.max_iterations)}
                    </bdi>
                  </Row>
                )}
                {!isLocalMode() && (
                  <Row
                    icon={<Coins className={ICON} aria-hidden />}
                    label={msg("submit.economy.summary_label")}
                    help={tip("submit.economy")}
                  >
                    {economyNames.length
                      ? `${msg("submit.economy.label")}: ${economyNames.join(", ")}`
                      : msg("submit.economy.summary_off")}
                  </Row>
                )}
              </>
            )}
          </>
        )}
      </SummaryTabs>
    </div>
  );
}

/** Why a Web run cannot start; nothing for a Mac run or a Web run that can start. */
function HostedBlockNotice() {
  const shell = useWizardV2ShellOptional();
  if (!shell || shell.runOn !== "hosted") return null;
  const { hostedBlock, retryHostedCatalog } = shell;
  if (!hostedBlock || hostedBlock === "submit.v2.run_on.blocked.catalog_loading") return null;
  return (
    <p role="alert" className="flex flex-wrap items-start gap-1.5 text-xs text-destructive">
      <Warning className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
      {msg(hostedBlock)}
      {hostedBlock === "submit.v2.run_on.blocked.catalog_failed" && (
        <button
          type="button"
          onClick={retryHostedCatalog}
          className="font-medium underline underline-offset-2 hover:text-foreground"
        >
          {msg("submit.v2.run_on.retry")}
        </button>
      )}
    </p>
  );
}
