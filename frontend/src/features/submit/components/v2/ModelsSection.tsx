"use client";

import * as React from "react";
import type { BlackboxHarness, BlackboxProposer, ModelConfig } from "@/shared/types/api";
import type { OptimizerChoice } from "@/shared/types/unified-run";
import { resolveOptimizer } from "@/shared/types/unified-run";
import { HarnessLogo } from "@/shared/ui/harness-logo";
import { HelpTip } from "@/shared/ui/help-tip";
import { AddModelButton, ModelChip } from "@/shared/ui/model-chip";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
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
import { tip } from "@/shared/lib/tooltips";
import { cn } from "@/shared/lib/utils";
import { defaultOpen, useExperienceLevel } from "@/features/experience";
import {
  HostAgentPermissionField,
  HostCliChoice,
  hostCliChoices,
  hostCliPatch,
  hostCliValue,
  isCliProvider,
} from "@/features/local-runtime";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { msg } from "@/shared/lib/messages";

import { emptyModelConfig } from "../../constants";
import { useWizardV2Shell } from "../../hooks/use-unified-wizard";
import { useModelCatalog } from "../../hooks/use-submit-wizard-data";
import {
  DEFAULT_PROPOSER,
  HARNESS_DEFAULT_PICK,
  harnessPickerValue,
  pickHarness,
  proposerHeader,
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
import { Disclosure } from "../Disclosure";
import { ModelConfigModal } from "../ModelConfigModal";
import { ModelRoleRow } from "../blackbox/ModelRoleRow";
import { ShinkaSettingsPanel } from "../blackbox/ShinkaSettingsPanel";
import { Field, StepCard } from "../blackbox/shared";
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
};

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
 *   With no file command and no host CLI, the default item would only repeat
 *   the default harness, which the list already has, so the picker shows that
 *   harness and lists no default item.
 */
export function harnessPick(
  proposer: BlackboxProposer,
  proposerCommand: readonly string[] | null,
  choice: OptimizerChoice,
): { value: BlackboxHarness | typeof HARNESS_DEFAULT_PICK | ""; defaultItem: boolean } {
  const defaultItem =
    !showsDefaultHarness(proposer, proposerCommand) ||
    !!fileProposerCommand({}, proposerCommand, choice);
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
export function ModelsSection({ choice }: { choice: OptimizerChoice }) {
  const { state, patchOptimizer, guided, runSource, sandboxProviders, proposerCommand } =
    useWizardV2Shell();
  const t = (key: string) => v2Msg(key, guided);
  const level = useExperienceLevel();
  const catalog = useModelCatalog(runSource);
  const [editing, setEditing] = React.useState<Editing | null>(null);
  const [proposerOpen, setProposerOpen] = React.useState(() =>
    defaultOpen("wizard.optimizer_settings", level),
  );
  const [shinkaOpen, setShinkaOpen] = React.useState(() =>
    defaultOpen("wizard.shinka_settings", level),
  );

  const { taskModel, reflectionModel, extraReflectionModels, proposer, shinka, sandboxProvider } =
    state.optimizer;
  const resolved = resolveOptimizer(choice);
  const nativeProposer = usesNativeProposer(choice);
  const extraModels = takesExtraModels(choice);
  const showShinka = resolved === "shinka_evolve" || resolved === "auto";
  const taskLabel = t("submit.v2.optimizer.models.task.label");
  const reflectionLabel = t("submit.v2.optimizer.models.reflection.label");
  const updateProposer = (patch: Partial<typeof proposer>) =>
    patchOptimizer({ proposer: { ...proposer, ...patch } });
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
  const header = proposerHeader(proposer);
  // An unset harness still sends none, so the server default runs: Pi from SKY-1090 on.
  const showsDefaultAgent = showsDefaultHarness(proposer, proposerCommand);
  const defaultAgent = (logoSize: number) => (
    <>
      <HarnessLogo harness={DEFAULT_PROPOSER.harness} size={logoSize} />
      <span>{harnessLabel(DEFAULT_PROPOSER.harness)}</span>
    </>
  );
  const picker = harnessPick(proposer, proposerCommand, choice);
  const fitHarness = (config: ModelConfig) =>
    limitingHarness ? keepHarnessEffort(config, limitingHarness) : config;
  // A harness, host CLI or engine change can leave a stored effort the new
  // harness refuses; trim it here so every path that changes them is covered.
  React.useEffect(() => {
    if (!reflectionModel || !limitingHarness) return;
    const fitted = keepHarnessEffort(reflectionModel, limitingHarness);
    if (fitted !== reflectionModel) patchOptimizer({ reflectionModel: fitted });
  }, [limitingHarness, reflectionModel, patchOptimizer]);

  return (
    <StepCard
      title={t("submit.v2.optimizer.models.title")}
      description={t("submit.v2.optimizer.models.desc")}
    >
      <ModelRoleRow
        id="v2-task-model"
        role={taskLabel}
        binding={t("submit.v2.optimizer.models.task.optional")}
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
        <Disclosure
          id="v2-proposer"
          label={t("submit.v2.optimizer.proposer.title")}
          open={proposerOpen}
          onOpenChange={setProposerOpen}
          trailing={
            <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
              {fileCommand ? (
                t("submit.v2.optimizer.proposer.from_file")
              ) : "harness" in header ? (
                <>
                  <HarnessLogo harness={header.harness} size={14} />
                  {harnessLabel(header.harness)}
                </>
              ) : showsDefaultAgent ? (
                defaultAgent(14)
              ) : (
                t(header.labelKey)
              )}
            </span>
          }
          alwaysShowTrailing
        >
          <div className="grid gap-4 sm:grid-cols-2">
            <Field
              label={t("submit.v2.optimizer.proposer.harness")}
              htmlFor="v2-proposer-harness"
              tip="submit.blackbox.proposer"
            >
              <Select
                value={picker.value}
                onValueChange={(value) => {
                  patchOptimizer({
                    proposer: pickHarness(
                      proposer,
                      value as BlackboxHarness | typeof HARNESS_DEFAULT_PICK,
                    ),
                  });
                }}
              >
                <SelectTrigger id="v2-proposer-harness" className={cn("w-full", TOUCH_FIELD)}>
                  {/* The h-9 trigger shows one line; the command line stays in the open list. */}
                  <SelectValue
                    placeholder={
                      showsDefaultAgent ? (
                        <span className="flex items-center gap-2">{defaultAgent(16)}</span>
                      ) : (
                        t("submit.v2.optimizer.proposer.harness_default")
                      )
                    }
                  >
                    {fileCommand ? t("submit.v2.optimizer.proposer.from_file") : undefined}
                  </SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {/* With a [proposer] entry, the first item is the file's command (SKY-771). */}
                  {picker.defaultItem && (
                    <SelectItem value={HARNESS_DEFAULT_PICK}>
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
              <Field label={msg("host_agent.cli.label")} htmlFor="v2-proposer-host-cli">
                <Select
                  value={hostCliValue(proposer.host_cli)}
                  onValueChange={(value) =>
                    updateProposer(hostCliPatch(value, proposer.host_permission))
                  }
                >
                  <SelectTrigger id="v2-proposer-host-cli" className={cn("w-full", TOUCH_FIELD)}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {hostCliChoices().map(({ value, label }) => (
                      <SelectItem key={value} value={value}>
                        <HostCliChoice value={value} label={label} />
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            )}
            {isLocalMode() && isCliProvider(proposer.host_cli) && (
              <HostAgentPermissionField
                value={proposer.host_permission}
                onChange={(next) => updateProposer({ host_permission: next })}
              />
            )}
          </div>
        </Disclosure>
      )}

      {showShinka && (
        <ShinkaSettingsPanel
          settings={shinka ?? DEFAULT_SHINKA_SETTINGS}
          onChange={(next) => patchOptimizer({ shinka: next })}
          open={shinkaOpen}
          onOpenChange={setShinkaOpen}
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
        />
      )}
    </StepCard>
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
