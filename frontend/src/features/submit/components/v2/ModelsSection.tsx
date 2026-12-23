"use client";

import * as React from "react";
import type { BlackboxHarness, BlackboxProposer, ModelConfig } from "@/shared/types/api";
import type { OptimizerChoice } from "@/shared/types/unified-run";
import { resolveOptimizer } from "@/shared/types/unified-run";
import { CliLogo } from "@/shared/ui/cli-logo";
import { HarnessLogo } from "@/shared/ui/harness-logo";
import { HelpTip } from "@/shared/ui/help-tip";
import { Cpu, Power } from "@/shared/ui/icons";
import { AddModelButton, ModelChip } from "@/shared/ui/model-chip";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import {
  BLACKBOX_HARNESSES,
  effortHarness,
  harnessEfforts,
  harnessLabel,
  keepHarnessEffort,
  showsDefaultHarness,
} from "@/shared/lib/blackbox-harness";
import {
  SandboxProviderIcon,
  sandboxProviderLabel,
  shownSandboxProvider,
  showsSandboxPicker,
  type SandboxProviders,
} from "@/shared/lib/sandbox-provider";
import { modelLogoSlug } from "@/shared/lib/model-provider";
import { tip } from "@/shared/lib/tooltips";
import { cn } from "@/shared/lib/utils";
import { defaultOpen, useExperienceLevel } from "@/features/experience";
import {
  CLI_MODEL_DEFAULT,
  type CliModel,
  cliModelOptions,
  cliModelProposer,
  SUBSCRIPTION_CLIS,
  SUBSCRIPTION_OFF,
  type SubscriptionCli,
  subscriptionFromPick,
  subscriptionModels,
  subscriptionPick,
  subscriptionProposer,
} from "@/features/local-runtime";
import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv, isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";

import { emptyModelConfig } from "../../constants";
import { useWizardV2Shell } from "../../hooks/use-unified-wizard";
import { useModelCatalog } from "../../hooks/use-submit-wizard-data";
import {
  DEFAULT_PROPOSER,
  HARNESS_DEFAULT_PICK,
  harnessPickerValue,
  pickHarness,
  usesNativeProposer,
} from "../../lib/engine-contract";
import { keepEconomy } from "../../lib/model-config";
import { metricCommandText } from "../../lib/repo-run";
import {
  DEFAULT_SHINKA_SETTINGS,
  MAX_EXTRA_OPTIMIZATION_MODELS,
  takesExtraModels,
} from "../../lib/shinka-settings";
import { fileProposerCommand } from "../../lib/wizard-v2";
import { ModelConfigModal } from "../ModelConfigModal";
import { ModelRoleRow } from "../blackbox/ModelRoleRow";
import { ShinkaSettingsPanel } from "../blackbox/ShinkaSettingsPanel";
import { Field } from "../blackbox/shared";
import { v2Msg } from "./ArtifactConfirmCard";
import { EconomySwitch } from "./EconomySwitch";

const MOBILE_MODEL_CHIP_CLASS =
  "min-h-[44px] max-lg:[&_button]:min-h-[44px] max-lg:[&_button]:min-w-[44px] max-lg:[&_button]:opacity-100";

type Editing = {
  config: ModelConfig;
  onSave: (config: ModelConfig) => void;
  label: string;
  modelDefaultsOnly?: boolean;
  harnessEfforts?: readonly string[] | null;
  noneLabel?: string;
};

/**
 * The CLI subscriptions signed in to their Mac login folders (SKY-1215). Only
 * the Mac app has login folders, so the web reads none. A failed read lists
 * none; the server still refuses a run whose CLI is not signed in.
 */
function useSignedInSubscriptions(): SubscriptionCli[] {
  const [signedIn, setSignedIn] = React.useState<SubscriptionCli[]>([]);
  React.useEffect(() => {
    if (!isLocalMode()) return;
    let cancelled = false;
    Promise.all(
      SUBSCRIPTION_CLIS.map(async (cli) => {
        const res = await fetchWithAuthRetry(
          `${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/login-folder`,
          { method: "GET" },
        );
        const body = res.ok ? ((await res.json()) as { status?: string }) : null;
        return body?.status === "signed_in" ? cli : null;
      }),
    )
      .then((clis) => {
        if (!cancelled) setSignedIn(clis.filter((cli): cli is SubscriptionCli => cli !== null));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);
  return signedIn;
}

/**
 * The model names that a subscription CLI offers, in its own picker order
 * (SKY-1190). The Mac backend reads them in the login-folder helper VM, or
 * from its static list. A failed read lists none; the default item still runs.
 */
function useCliModels(cli: SubscriptionCli | null | undefined): CliModel[] {
  const [models, setModels] = React.useState<CliModel[]>([]);
  React.useEffect(() => {
    setModels([]);
    if (!cli || !isLocalMode()) return;
    let cancelled = false;
    fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/cli-usage/${cli}/models`, {
      method: "GET",
    })
      .then(async (res) => (res.ok ? ((await res.json()) as { models?: CliModel[] }) : null))
      .then((body) => {
        if (!cancelled) setModels(body?.models ?? []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [cli]);
  return models;
}

/**
 * The proposer harness picker's value, and whether it lists the default item.
 *
 * Args:
 *   proposer: The wizard's proposer settings.
 *   proposerCommand: The `[proposer] entry` command from the contract check.
 *   choice: The run's optimizer choice.
 *
 * Returns:
 *   The file's command pick while the engine runs it, else the picked harness.
 *   With no file command, the default item would only repeat
 *   the default harness, which the list already has, so the picker shows that
 *   harness and lists no default item.
 */
export function harnessPick(
  proposer: BlackboxProposer,
  proposerCommand: readonly string[] | null,
  choice: OptimizerChoice,
): { value: BlackboxHarness | typeof HARNESS_DEFAULT_PICK | ""; defaultItem: boolean } {
  const defaultItem = !showsDefaultHarness(proposerCommand);
  if (fileProposerCommand(proposer, proposerCommand, choice)) {
    return { value: HARNESS_DEFAULT_PICK, defaultItem };
  }
  return {
    value: harnessPickerValue(proposer) || (defaultItem ? "" : DEFAULT_PROPOSER.harness),
    defaultItem,
  };
}

/**
 * The models step 3 asks for: the task model the run code calls, the
 * reflection model the optimizer thinks with, ShinkaEvolve's extra models,
 * and the proposer settings of the engines that drive a coding agent. The
 * metric model lives with the metric in step 4.
 */
export function ModelsSection({
  choice,
  titled = false,
}: {
  choice: OptimizerChoice;
  // On a screen whose title asks another question, the section asks its own.
  titled?: boolean;
}) {
  const { state, patchOptimizer, guided, runSource, sandboxProviders, proposerCommand } =
    useWizardV2Shell();
  const t = (key: string) => v2Msg(key, guided);
  const level = useExperienceLevel();
  const catalog = useModelCatalog(runSource);
  const [editing, setEditing] = React.useState<Editing | null>(null);
  const signedIn = useSignedInSubscriptions();
  // A hosted run from the Mac runs on the web, which has no login folder.
  const subscriptions = runSource === "hosted" ? [] : signedIn;
  // A saved pick stays listed after a sign-out, so its menu still shows it;
  // the server refuses the run until the CLI signs in again.
  const withSaved = (saved: SubscriptionCli | null | undefined) =>
    saved && !subscriptions.includes(saved) ? [...subscriptions, saved] : subscriptions;
  const [shinkaOpen, setShinkaOpen] = React.useState(() =>
    defaultOpen("wizard.shinka_settings", level),
  );

  const { taskModel, reflectionModel, extraReflectionModels, proposer, shinka, sandboxProvider } =
    state.optimizer;
  const cliModels = useCliModels(runSource === "hosted" ? null : proposer.subscription_cli);
  const resolved = resolveOptimizer(choice);
  const nativeProposer = usesNativeProposer(choice);
  // With `titled`, the section's own title is the h4, so this heading nests one level below it.
  const ProposerHeading = titled ? "h5" : "h4";
  const extraModels = takesExtraModels(choice);
  const showShinka = resolved === "shinka_evolve" || resolved === "auto";
  const taskLabel = t("submit.v2.optimizer.models.task.label");
  const reflectionLabel = t("submit.v2.optimizer.models.reflection.label");
  // Until the user picks a harness, the request sends none: the contract
  // file's [proposer] entry runs if it names one, else the server default, Pi
  // (SKY-753, SKY-1090). The effort limit assumes the default harness, but a file's
  // command is no built-in agent, so no limit applies to it (SKY-771).
  const fileCommand = fileProposerCommand(proposer, proposerCommand, choice);
  // The first picker item shows the file's command whenever the engine runs it.
  const offeredCommand = fileProposerCommand({}, proposerCommand, choice);
  const limitingHarness = fileCommand
    ? null
    : effortHarness(
        { ...proposer, harness: proposer.harness ?? DEFAULT_PROPOSER.harness },
        nativeProposer,
      );
  const picker = harnessPick(proposer, proposerCommand, choice);
  const fitHarness = (config: ModelConfig) =>
    limitingHarness ? keepHarnessEffort(config, limitingHarness) : config;
  // A harness or engine change can leave a stored effort the new
  // harness refuses; trim it here so every path that changes them is covered.
  React.useEffect(() => {
    if (!reflectionModel || !limitingHarness) return;
    const fitted = keepHarnessEffort(reflectionModel, limitingHarness);
    if (fitted !== reflectionModel) patchOptimizer({ reflectionModel: fitted });
  }, [limitingHarness, reflectionModel, patchOptimizer]);

  return (
    <div className="relative space-y-5">
      {titled && (
        <h4 className="text-base font-semibold tracking-tight text-foreground">
          {t("submit.v2.optimizer.models.title")}
        </h4>
      )}
      <ModelRoleRow
        id="v2-task-model"
        role={taskLabel}
        description={t("submit.v2.optimizer.models.task.desc")}
      >
        <ModelChip
          config={taskModel ?? emptyModelConfig()}
          className={MOBILE_MODEL_CHIP_CLASS}
          roleLabel={taskLabel}
          catalogModels={catalog?.models}
          onClick={() =>
            setEditing({
              config: taskModel ?? emptyModelConfig(),
              onSave: (next) =>
                patchOptimizer({
                  taskModel: next.name.trim() ? keepEconomy(next, taskModel) : null,
                }),
              label: taskLabel,
              // Run code may call no model, so the task model may be none.
              noneLabel: t("submit.v2.optimizer.models.task.none"),
            })
          }
          onRemove={taskModel?.name ? () => patchOptimizer({ taskModel: null }) : undefined}
        />
        <EconomySwitch
          id="v2-task-economy"
          config={taskModel}
          onChange={(economy) =>
            taskModel && patchOptimizer({ taskModel: { ...taskModel, economy_mode: economy } })
          }
        />
      </ModelRoleRow>

      <ModelRoleRow
        id="v2-reflection-model"
        role={reflectionLabel}
        description={[
          t("submit.v2.optimizer.models.reflection.desc"),
          nativeProposer ? t("submit.v2.optimizer.models.reflection.agent_hint") : null,
        ]
          .filter(Boolean)
          .join(" ")}
        tip={tip("blackbox.config.reflection_model")}
      >
        <ModelChip
          config={reflectionModel ?? emptyModelConfig()}
          modelDefaultsOnly={nativeProposer}
          className={MOBILE_MODEL_CHIP_CLASS}
          roleLabel={reflectionLabel}
          required
          catalogModels={catalog?.models}
          onClick={() =>
            setEditing({
              config: reflectionModel ?? emptyModelConfig(),
              onSave: (next) =>
                patchOptimizer({
                  reflectionModel: next.name.trim()
                    ? fitHarness(keepEconomy(next, reflectionModel))
                    : null,
                }),
              label: reflectionLabel,
              modelDefaultsOnly: nativeProposer,
              harnessEfforts: limitingHarness ? harnessEfforts(limitingHarness) : null,
            })
          }
          onRemove={
            reflectionModel?.name ? () => patchOptimizer({ reflectionModel: null }) : undefined
          }
        />
        {extraModels &&
          extraReflectionModels.map((model, index) => (
            <ModelChip
              key={index}
              config={model}
              className={MOBILE_MODEL_CHIP_CLASS}
              roleLabel={reflectionLabel}
              catalogModels={catalog?.models}
              onClick={() =>
                setEditing({
                  config: model,
                  onSave: (next) =>
                    patchOptimizer({
                      extraReflectionModels: extraReflectionModels.map((m, i) =>
                        i === index ? keepEconomy(next, m) : m,
                      ),
                    }),
                  label: reflectionLabel,
                })
              }
              onRemove={() =>
                patchOptimizer({
                  extraReflectionModels: extraReflectionModels.filter((_, i) => i !== index),
                })
              }
            />
          ))}
        {extraModels && extraReflectionModels.length < MAX_EXTRA_OPTIMIZATION_MODELS && (
          <HelpTip text={tip("submit.blackbox.shinka.extra_models")}>
            <AddModelButton
              label={t("submit.v2.optimizer.models.add_extra")}
              onClick={() =>
                setEditing({
                  config: emptyModelConfig(),
                  onSave: (next) => {
                    if (next.name.trim())
                      patchOptimizer({
                        extraReflectionModels: [
                          ...extraReflectionModels,
                          keepEconomy(next, reflectionModel),
                        ],
                      });
                  },
                  label: reflectionLabel,
                })
              }
            />
          </HelpTip>
        )}
        {!reflectionModel?.name.trim() && (
          <p role="alert" className="text-xs text-destructive">
            {t("submit.v2.optimizer.models.reflection.required")}
          </p>
        )}
        <EconomySwitch
          id="v2-reflection-economy"
          config={reflectionModel}
          note={nativeProposer ? msg("submit.blackbox.economy.native_hint") : undefined}
          onChange={(economy) =>
            reflectionModel &&
            patchOptimizer({
              reflectionModel: { ...reflectionModel, economy_mode: economy },
              // ShinkaEvolve's extra models share the reflection role, so they share its choice.
              extraReflectionModels: extraReflectionModels.map((m) => ({
                ...m,
                economy_mode: economy,
              })),
            })
          }
        />
      </ModelRoleRow>

      {showsSandboxPicker(sandboxProviders) && (
        <SandboxProviderField
          sandboxProvider={sandboxProvider}
          sandboxProviders={sandboxProviders}
          onChange={(value) => patchOptimizer({ sandboxProvider: value })}
          t={t}
        />
      )}

      {nativeProposer && (
        <section aria-labelledby="v2-proposer-title" className="space-y-2">
          <ProposerHeading id="v2-proposer-title" className="text-sm font-medium">
            {t("submit.v2.optimizer.proposer.title")}
          </ProposerHeading>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label={t("submit.v2.optimizer.proposer.harness")}
              htmlFor="v2-proposer-harness"
              tip="submit.blackbox.proposer"
            >
              <Select
                value={picker.value}
                onValueChange={(value) => {
                  // A harness pick ends a subscription proposer; the server
                  // refuses a subscription with any other harness.
                  const picked = pickHarness(
                    { ...proposer, subscription_cli: undefined, subscription_model: undefined },
                    value as BlackboxHarness | typeof HARNESS_DEFAULT_PICK,
                  );
                  patchOptimizer({ proposer: picked });
                }}
              >
                <SelectTrigger id="v2-proposer-harness" className={cn("w-full", TOUCH_FIELD)}>
                  {/* The h-9 trigger shows one line; the command line stays in the open list. */}
                  <SelectValue placeholder={t("submit.v2.optimizer.proposer.harness_default")}>
                    {fileCommand ? (
                      <span className="flex items-center gap-2">
                        <Cpu className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                        {t("submit.v2.optimizer.proposer.from_file")}
                      </span>
                    ) : undefined}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {/* With a [proposer] entry, the first item is the file's command (SKY-771). */}
                  {picker.defaultItem && (
                    <SelectItem value={HARNESS_DEFAULT_PICK}>
                      <span className="flex min-w-0 items-center gap-2">
                        <Cpu className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                        {offeredCommand ? (
                          <span className="flex min-w-0 flex-col items-start">
                            <span>{t("submit.v2.optimizer.proposer.from_file")}</span>
                            <bdi
                              dir="ltr"
                              className="max-w-full truncate font-mono text-xs text-muted-foreground"
                            >
                              {metricCommandText(offeredCommand)}
                            </bdi>
                          </span>
                        ) : (
                          t("submit.v2.optimizer.proposer.harness_default")
                        )}
                      </span>
                    </SelectItem>
                  )}
                  {BLACKBOX_HARNESSES.map((h) => (
                    <SelectItem key={h} value={h}>
                      <span className="flex items-center gap-2">
                        <HarnessLogo harness={h} size={16} />
                        <span>{harnessLabel(h)}</span>
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            {isLocalMode() && (
              <Field label={msg("subscription.proposer.label")} htmlFor="v2-proposer-subscription">
                <Select
                  value={
                    proposer.subscription_cli
                      ? subscriptionPick(proposer.subscription_cli)
                      : SUBSCRIPTION_OFF
                  }
                  onValueChange={(value) =>
                    patchOptimizer({ proposer: subscriptionProposer(proposer, value) })
                  }
                >
                  <SelectTrigger
                    id="v2-proposer-subscription"
                    className={cn("w-full", TOUCH_FIELD)}
                  >
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={SUBSCRIPTION_OFF}>
                      <span className="flex items-center gap-2">
                        <Power className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                        {msg("subscription.proposer.off")}
                      </span>
                    </SelectItem>
                    {subscriptionModels(withSaved(proposer.subscription_cli)).map((model) => {
                      const cli = subscriptionFromPick(model.value);
                      return (
                        <SelectItem key={model.value} value={model.value}>
                          <span className="flex items-center gap-2">
                            {cli && <CliLogo cli={cli} size={16} />}
                            <span>{model.label}</span>
                            <span className="text-xs text-muted-foreground">
                              {msg("agent.model_menu.group_subscriptions")}
                            </span>
                          </span>
                        </SelectItem>
                      );
                    })}
                  </SelectContent>
                </Select>
              </Field>
            )}
            {isLocalMode() && proposer.subscription_cli && (
              <Field
                label={msg("subscription.proposer.model_label")}
                htmlFor="v2-proposer-cli-model"
              >
                <Select
                  value={proposer.subscription_model ?? CLI_MODEL_DEFAULT}
                  onValueChange={(value) =>
                    patchOptimizer({ proposer: cliModelProposer(proposer, value) })
                  }
                >
                  <SelectTrigger id="v2-proposer-cli-model" className={cn("w-full", TOUCH_FIELD)}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={CLI_MODEL_DEFAULT}>
                      <span className="flex items-center gap-2">
                        <Cpu className="size-4 shrink-0 text-muted-foreground" aria-hidden />
                        {msg("subscription.proposer.model_default")}
                      </span>
                    </SelectItem>
                    {cliModelOptions(cliModels, proposer.subscription_model).map((model) => (
                      <SelectItem key={model.id} value={model.id}>
                        <span className="flex items-center gap-2">
                          <ProviderLogo slug={modelLogoSlug(model.id)} size={16} />
                          <bdi dir="ltr">{model.label}</bdi>
                        </span>
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            )}
          </div>
        </section>
      )}

      {showShinka && (
        <ShinkaSettingsPanel
          settings={shinka ?? DEFAULT_SHINKA_SETTINGS}
          onChange={(next) => patchOptimizer({ shinka: next })}
          open={shinkaOpen}
          onOpenChange={setShinkaOpen}
          subscriptionCli={proposer.subscription_cli}
          label={t(
            resolved === "auto"
              ? "submit.v2.optimizer.shinka.title_auto"
              : "submit.v2.optimizer.shinka.title",
          )}
        />
      )}

      {editing && (
        <ModelConfigModal
          open
          onOpenChange={(open) => {
            if (!open) setEditing(null);
          }}
          config={editing.config}
          onSave={(config) => {
            editing.onSave(config);
            setEditing(null);
          }}
          roleLabel={editing.label}
          catalogModels={catalog?.models}
          modelDefaultsOnly={editing.modelDefaultsOnly}
          remote={runSource === "hosted"}
          harnessEfforts={editing.harnessEfforts}
          noneLabel={editing.noneLabel}
        />
      )}
    </div>
  );
}

/**
 * The sandbox picker of a repository run. A failed provider read disables the
 * picker and says, under it, that the run uses the server default.
 */
export function SandboxProviderField({
  sandboxProvider,
  sandboxProviders,
  onChange,
  t,
}: {
  sandboxProvider: string | null | undefined;
  sandboxProviders: SandboxProviders;
  onChange: (value: string) => void;
  t: (key: string) => string;
}) {
  const { catalog } = sandboxProviders;
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field
        label={t("submit.v2.optimizer.sandbox.label")}
        htmlFor="v2-sandbox-provider"
        hint={catalog ? t("submit.v2.optimizer.sandbox.hint") : undefined}
      >
        <Select
          value={catalog ? shownSandboxProvider(sandboxProvider, catalog) : undefined}
          onValueChange={onChange}
          disabled={!catalog}
        >
          <SelectTrigger id="v2-sandbox-provider" className={cn("w-full", TOUCH_FIELD)}>
            <SelectValue placeholder={t("submit.v2.optimizer.sandbox.server_default")} />
          </SelectTrigger>
          <SelectContent>
            {catalog?.providers.map((provider) => (
              <SelectItem key={provider.id} value={provider.id}>
                <span className="flex items-center gap-2">
                  <SandboxProviderIcon id={provider.id} size={16} aria-hidden />
                  <span>{sandboxProviderLabel(provider.id, provider.label)}</span>
                </span>
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {!catalog && (
          <p className="text-xs text-muted-foreground">
            {t("submit.v2.optimizer.sandbox.load_failed")}
          </p>
        )}
      </Field>
    </div>
  );
}
