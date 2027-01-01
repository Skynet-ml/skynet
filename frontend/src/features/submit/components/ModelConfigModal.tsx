"use client";

import * as React from "react";
import { Key } from "@/shared/ui/icons";
import { useByokKeys, litellmProviderForByok, runKeysByProvider } from "@/features/billing";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { useSettingsActions } from "@/features/settings";
import {
  getByokModelCatalog,
  cachedByokCatalog,
  getHostedByokModelCatalog,
  getHostedModelCatalog,
  cachedHostedByokCatalog,
} from "@/shared/lib/model-catalog";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Label } from "@/shared/ui/primitives/label";
import { Switch } from "@/shared/ui/primitives/switch";
import { Separator } from "@/shared/ui/primitives/separator";
import { ModelPicker, modelSupportsThinking } from "./ModelPicker";
import { effortsFor, unpickedEffort } from "@/shared/lib/model-efforts";
import { NumberInput } from "@/shared/ui/number-input";
import { Disclosure } from "@/shared/ui/disclosure";
import { cnGrid } from "./blackbox/shared";
import { ReasoningEffortControl } from "./ReasoningEffortControl";
import { startingParams, temperatureMax } from "../lib/model-config";
import { cn } from "@/shared/lib/utils";
import type { ModelConfig, CatalogModel, ModelCatalogResponse } from "@/shared/types/api";
import { HelpTip } from "@/shared/ui/help-tip";
import { tip } from "@/shared/lib/tooltips";
import { msg } from "@/shared/lib/messages";
import { defaultOpen, useExperienceLevel } from "@/features/experience";

interface ModelConfigModalProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  config: ModelConfig;
  onSave: (config: ModelConfig) => void;
  /** Label shown in the dialog header, e.g. the primary-model or reflection-model term. */
  roleLabel?: string;
  /** Catalog models for thinking detection */
  catalogModels?: CatalogModel[];
  /**
   * Only a Skynet credits model id is chosen; the My keys group, sampling and
   * thinking are hidden and never saved. For targets that take nothing but a
   * model id.
   */
  nameOnly?: boolean;
  /** Keep both picker groups, but use the model's own sampling defaults. */
  modelDefaultsOnly?: boolean;
  /**
   * The run starts on the web from a linked Mac (SKY-340). It runs managed
   * models or the web account's own keys.
   */
  remote?: boolean;
  /**
   * The effort levels the coding-agent harness that runs this model accepts.
   * Unset when the model is not a proposer or its harness takes every level.
   */
  harnessEfforts?: readonly string[] | null;
  /**
   * A first picker row that picks no model, e.g. for a task model the run
   * code may not call. With it, Save takes an empty model.
   */
  noneLabel?: string;
}

/**
 * The draft a config opens as. The local backend runs no managed models, so
 * on this Mac a managed pick opens empty.
 */
function initialDraft(config: ModelConfig, local: boolean): ModelConfig {
  const draft = withoutInlineConnection(config);
  return local && draft.token_source !== "byok"
    ? withoutInlineConnection({ ...draft, name: "", token_source: "managed" })
    : draft;
}

function withoutInlineConnection(config: ModelConfig): ModelConfig {
  const { base_url: _baseUrl, ...rest } = config;
  const {
    api_key: _apiKey,
    api_base: _ApiBase,
    base_url: _ExtraBaseUrl,
    ...safeExtra
  } = rest.extra ?? {};
  const tokenSource = rest.token_source ?? "managed";
  return {
    ...rest,
    token_source: tokenSource,
    byok_provider: tokenSource === "byok" ? rest.byok_provider : undefined,
    extra: Object.keys(safeExtra).length > 0 ? safeExtra : undefined,
  };
}

export function ModelConfigModal({
  open,
  onOpenChange,
  config,
  onSave,
  roleLabel = msg("auto.features.submit.components.modelconfigmodal.literal.1"),
  catalogModels,
  nameOnly = false,
  modelDefaultsOnly = false,
  remote = false,
  harnessEfforts = null,
  noneLabel,
}: ModelConfigModalProps) {
  const { keys, loading: keysLoading } = useByokKeys();
  const { openTo } = useSettingsActions();
  // Two of these modals coexist (generation + reflection); the sliding-pill
  // layoutId must be unique per instance or Framer pairs them up.
  const parametersId = React.useId();
  const [parametersOpen, setParametersOpen] = React.useState(false);
  // Expert opens Parameters by default; Guided leaves them out unless the
  // config already carries a value, which then stays on screen to edit.
  const level = useExperienceLevel();
  const paramsFirstOpen = defaultOpen("wizard.model_params", level);
  const hasParams = (c: ModelConfig) =>
    c.temperature != null || c.max_tokens != null || !!c.extra?.reasoning_effort;
  // The local backend runs no managed models, so this Mac lists only the
  // user's own keys, with the effort and nothing else.
  const localMode = isLocalMode() && !remote;
  // Settings-only targets and the Mac app both keep the model's own sampling defaults.
  const effortOnly = modelDefaultsOnly || localMode;
  const [draft, setDraft] = React.useState<ModelConfig>(() => initialDraft(config, localMode));
  const mode = nameOnly ? "managed" : (draft.token_source ?? "managed");

  // The My keys group lists the BYOK catalog narrowed to the providers
  // the user has a *verified* key for (mapped to their LiteLLM prefix), so a
  // typo'd, revoked, or unverified key never offers models a run could only
  // fail to authenticate. A run uses only the first enabled key of a provider
  // (SKY-958), so only that key's verdict counts.
  const byokProviders = React.useMemo(
    () =>
      runKeysByProvider(keys)
        .filter((k) => k.status === "verified")
        .map((k) => litellmProviderForByok(k.provider)),
    [keys],
  );
  const byokProviderKey = [...byokProviders].sort().join("\u0000");
  // BYOK catalog models also feed reasoning-toggle detection, since a BYOK model
  // won't appear in the managed `catalogModels`.
  // Remote lists the web account's keys, which the hosted catalog already scopes.
  const [byokCatalog, setByokCatalog] = React.useState<ModelCatalogResponse | null>(
    remote ? cachedHostedByokCatalog() : cachedByokCatalog(),
  );
  const [byokFailed, setByokFailed] = React.useState(false);
  const byokModels = byokCatalog?.models ?? null;
  React.useEffect(() => {
    if (!open || nameOnly) return;
    let cancelled = false;
    setByokFailed(false);
    (remote ? getHostedByokModelCatalog() : getByokModelCatalog())
      .then((c) => {
        if (!cancelled) setByokCatalog(c);
      })
      .catch(() => {
        if (!cancelled) setByokFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open, nameOnly, remote, byokProviderKey]);
  // The parent can retry the web catalog in silence or give up on it. Ask here too, so an
  // answer or a failure of this ask ends the spinner.
  const [hostedModels, setHostedModels] = React.useState<CatalogModel[]>();
  const [hostedFailed, setHostedFailed] = React.useState(false);
  const creditCatalog = catalogModels ?? (remote ? hostedModels : undefined);
  const hostedMissing = remote && creditCatalog === undefined;
  React.useEffect(() => {
    if (!open || !hostedMissing) return;
    let cancelled = false;
    setHostedFailed(false);
    getHostedModelCatalog()
      .then((c) => {
        if (!cancelled) setHostedModels(c.models);
      })
      .catch(() => {
        if (!cancelled) setHostedFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [open, hostedMissing]);
  const byokMissing = !nameOnly && byokCatalog === null;
  const pickerLists =
    (byokMissing && byokFailed) || (hostedMissing && hostedFailed)
      ? "failed"
      : byokMissing || hostedMissing || (!remote && !nameOnly && keysLoading)
        ? "loading"
        : "ready";
  const detectionModels = mode === "byok" ? (byokModels ?? undefined) : creditCatalog;
  // The Mac lists no Skynet credits, so with no usable key its picker is empty
  // and only the Manage keys button leads on. The key list is empty until its
  // request settles, so a loading list says nothing yet.
  const localKeysEmpty =
    localMode &&
    !keysLoading &&
    byokModels !== null &&
    !byokModels.some((m) =>
      byokProviders.includes(litellmProviderForByok(m.byok_provider ?? m.provider)),
    );

  // Sync draft when config changes externally (e.g. opening with different model)
  React.useEffect(() => {
    if (open) {
      setDraft(initialDraft(config, localMode));
      setParametersOpen(paramsFirstOpen || hasParams(config));
    }
  }, [open, config, localMode]);

  // The effort ladder is model-specific (providers reject levels outside
  // their documented set). "none" is expressed by the switch itself. An
  // unset effort means "the provider's default", which is thinking for
  // default-on models (GPT-5, Claude Sonnet 5) and always for mandatory ones,
  // so switching those off must send "none" rather than drop the key.
  const ladderFor = React.useCallback(
    (model: string) =>
      effortsFor(model, detectionModels).filter(
        (level) => level !== "none" && (!harnessEfforts || harnessEfforts.includes(level)),
      ),
    [detectionModels, harnessEfforts],
  );
  const effortLadder = React.useMemo(() => ladderFor(draft.name), [ladderFor, draft.name]);
  // A harness without "none" refuses the off level a default-on model stores.
  const harnessRefusesOff = !!harnessEfforts && !harnessEfforts.includes("none");
  // Switching thinking on starts at the provider's own default when the
  // catalog knows it, else medium, else the middle of the ladder. A model
  // with no ladder takes any level as "on", and medium is OpenRouter's own.
  const defaultEffort = (model: string, ladder: readonly string[]) => {
    const hit = detectionModels?.find((m) => m.value === model);
    const unpicked = unpickedEffort(hit);
    if (unpicked && ladder.includes(unpicked)) return unpicked;
    const providerDefault = hit?.default_reasoning_effort;
    if (providerDefault && ladder.includes(providerDefault)) return providerDefault;
    return ladder.includes("medium")
      ? "medium"
      : (ladder[Math.floor(ladder.length / 2)] ?? "medium");
  };
  const thinkingInfo = (model: string) => {
    const hit = detectionModels?.find((m) => m.value === model);
    const mandatory = !!hit?.reasoning_mandatory;
    // The backend sends an opt-in thinker low effort when none is stored,
    // so it is on by default too, and turning it off stores "none".
    return {
      mandatory,
      defaultOn: mandatory || !!hit?.reasoning_default_enabled || unpickedEffort(hit) !== null,
    };
  };
  const { mandatory: thinkingMandatory, defaultOn: thinkingDefaultOn } = thinkingInfo(draft.name);
  const canThink = modelSupportsThinking(draft.name, detectionModels);
  const maxTemperature = temperatureMax(draft.name);
  const takesTemperature =
    detectionModels?.find((m) => m.value === draft.name)?.takes_temperature !== false;
  const storedEffort = draft.extra?.reasoning_effort as string | undefined;
  const thinkingEnabled =
    thinkingMandatory || (storedEffort ? storedEffort !== "none" : thinkingDefaultOn);

  const withEffort = (extra: ModelConfig["extra"], effort: string | null) => {
    const rest = { ...extra };
    if (effort) rest.reasoning_effort = effort;
    else delete rest.reasoning_effort;
    return Object.keys(rest).length ? rest : undefined;
  };

  const setThinking = (on: boolean) => {
    setDraft((p) => {
      const { defaultOn } = thinkingInfo(p.name);
      const effort = on
        ? defaultOn
          ? null
          : defaultEffort(p.name, effortLadder)
        : defaultOn
          ? "none"
          : null;
      return { ...p, extra: withEffort(p.extra, effort) };
    });
  };

  const setEffort = (level: string | null) => {
    setDraft((p) => ({ ...p, extra: withEffort(p.extra, level) }));
  };

  const handleSave = () => {
    if (nameOnly) {
      onSave({ name: draft.name });
    } else if (effortOnly) {
      onSave({
        name: draft.name,
        token_source: draft.token_source ?? "managed",
        byok_provider: draft.token_source === "byok" ? draft.byok_provider : undefined,
        extra: withEffort(undefined, storedEffort ?? null),
      });
    } else {
      onSave(
        withoutInlineConnection({
          ...draft,
          // A model that takes no temperature rejects one, so a saved value drops.
          temperature: takesTemperature ? draft.temperature : undefined,
        }),
      );
    }
    onOpenChange(false);
  };

  // The Mac app shows these alone; the web shows them inside the Parameters fold.
  const thinkingControls = (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <Label>{msg("auto.features.submit.components.modelconfigmodal.8")}</Label>
        <Switch
          checked={thinkingEnabled}
          onCheckedChange={setThinking}
          disabled={thinkingMandatory || (thinkingDefaultOn && harnessRefusesOff)}
        />
      </div>
      {!thinkingMandatory && thinkingDefaultOn && harnessRefusesOff && (
        <p className="text-xs text-muted-foreground">
          {msg("submit.model_config.thinking_harness_on")}
        </p>
      )}
      {thinkingEnabled && effortLadder.length > 0 && (
        <ReasoningEffortControl
          efforts={effortLadder}
          stored={storedEffort ?? null}
          // A model that runs without thinking by default has no
          // default stop: there, clearing the level turns thinking off.
          defaultLevel={thinkingDefaultOn ? undefined : defaultEffort(draft.name, effortLadder)}
          onChange={setEffort}
        />
      )}
    </div>
  );

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="flex max-h-[calc(100dvh-1rem)] flex-col gap-0 overflow-hidden p-0 sm:max-h-[85dvh] sm:max-w-2xl">
        <DialogTitleRow title={roleLabel} className="shrink-0 px-4 pt-6 sm:px-6" />

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain px-4 py-4 sm:px-6">
          {/* The parameters below open with their own top padding, so the
              collapsed panel adds no gap under the picker. */}
          <div className="mb-0 space-y-2">
            <Label>
              <HelpTip text={tip("model_config.model")}>
                {msg("auto.features.submit.components.modelconfigmodal.4")}
              </HelpTip>
            </Label>
            <ModelPicker
              value={draft.name}
              selectedByokProvider={draft.byok_provider}
              onChange={(next) => {
                // The first pick opens Parameters as they appear.
                if (!draft.name && next) setParametersOpen(true);
                // A new model starts at its own default thinking level. None
                // picks no model, so it keeps no billing source either.
                setDraft((p) =>
                  next === p.name
                    ? p
                    : {
                        ...p,
                        name: next,
                        extra: withEffort(p.extra, null),
                        ...(!next && {
                          token_source: "managed",
                          byok_provider: undefined,
                        }),
                      },
                );
              }}
              onSelect={(model, group) =>
                setDraft((current) => ({
                  ...current,
                  token_source: group === "byok" ? "byok" : "managed",
                  byok_provider: group === "byok" ? (model.byok_provider ?? undefined) : undefined,
                  // A new model starts at its own values: the last model's
                  // output limit may be past what this one allows.
                  ...(!effortOnly && model.value !== draft.name && startingParams(model)),
                }))
              }
              selectedSource={nameOnly ? undefined : mode}
              // Remote runs on the web account, so it lists the hosted catalogs
              // (SKY-340). The local backend runs no managed models.
              creditModels={remote ? (creditCatalog ?? []) : localMode ? [] : undefined}
              byokCatalog={nameOnly ? undefined : byokCatalog}
              // The hosted catalog already scopes to the web account's keys,
              // which this computer's key list does not hold.
              byokProviders={remote ? undefined : byokProviders}
              listStatus={pickerLists}
              noneLabel={noneLabel}
              placeholder={msg("auto.features.submit.components.modelconfigmodal.literal.3")}
            />
          </div>

          {(mode === "byok" || localKeysEmpty) && (
            <div className="flex items-center gap-2 rounded-md bg-muted/30 px-2.5 py-1.5 text-xs text-muted-foreground">
              <span className="min-w-0 flex-1">
                {msg(localKeysEmpty ? "billing.mode.byok_hint_local_empty" : "billing.mode.byok_hint")}
              </span>
              {/* The Mac app cannot manage the web account's keys. */}
              {!remote && (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <button
                      type="button"
                      onClick={() => {
                        onOpenChange(false);
                        openTo("providers");
                      }}
                      aria-label={msg("billing.mode.manage_keys")}
                      className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 size-8 inline-flex shrink-0 cursor-pointer items-center justify-center rounded-soft text-muted-foreground transition-colors duration-150 ease-out hover:bg-background hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring motion-reduce:transition-none"
                    >
                      <Key className="size-4" aria-hidden="true" />
                    </button>
                  </TooltipTrigger>
                  <TooltipContent>{msg("billing.mode.manage_keys")}</TooltipContent>
                </Tooltip>
              )}
            </div>
          )}

          {remote && mode === "byok" && byokModels?.length === 0 && (
            <p className="rounded-md bg-muted/30 px-2.5 py-1.5 text-xs text-muted-foreground">
              {msg("billing.mode.byok_hint_remote_empty")}
            </p>
          )}

          {!nameOnly && (!effortOnly || canThink) && (
            // A run's parameters depend on the model, so they appear only once
            // one is chosen. The Settings variant shows only thinking, which
            // already needs a model.
            <div
              className={cn(
                cnGrid(modelDefaultsOnly || !!draft.name),
                !(modelDefaultsOnly || draft.name) && "duration-150",
                "motion-reduce:transition-none",
              )}
              inert={!(modelDefaultsOnly || draft.name)}
            >
              <div className="min-h-0 overflow-hidden">
                <div className="space-y-4 pt-4">
                  <Separator />

                  {localMode ? (
                    // Local has the effort alone, so it needs no Parameters fold.
                    <div className="space-y-4">{canThink && thinkingControls}</div>
                  ) : (
                    <Disclosure
                      id={parametersId}
                      label={msg(
                        "auto.features.submit.components.modelconfigmodal.section.parameters",
                      )}
                      open={parametersOpen}
                      onOpenChange={setParametersOpen}
                    >
                      <div className="space-y-4">
                        {!effortOnly && (
                          <>
                            {takesTemperature && (
                              <div className="space-y-2">
                                <Label htmlFor={`${parametersId}-temperature`}>
                                  <HelpTip text={tip("model_config.temperature")}>
                                    {msg("auto.features.submit.components.modelconfigmodal.5")}
                                  </HelpTip>
                                </Label>
                                <NumberInput
                                  id={`${parametersId}-temperature`}
                                  min={0}
                                  max={maxTemperature}
                                  step={0.1}
                                  value={draft.temperature ?? ""}
                                  onChange={(value) =>
                                    setDraft((current) => ({ ...current, temperature: value }))
                                  }
                                  onClear={() =>
                                    setDraft((current) => ({ ...current, temperature: undefined }))
                                  }
                                />
                              </div>
                            )}
                            <div className="space-y-2">
                              <Label htmlFor={`${parametersId}-max-tokens`}>
                                <HelpTip text={tip("model_config.max_tokens")}>
                                  {msg("auto.features.submit.components.modelconfigmodal.7")}
                                </HelpTip>
                              </Label>
                              <NumberInput
                                id={`${parametersId}-max-tokens`}
                                min={1}
                                step={256}
                                value={draft.max_tokens ?? ""}
                                onChange={(value) =>
                                  setDraft((current) => ({ ...current, max_tokens: value }))
                                }
                                onClear={() =>
                                  setDraft((current) => ({ ...current, max_tokens: undefined }))
                                }
                              />
                            </div>
                          </>
                        )}

                        {canThink && (
                          <>
                            {!effortOnly && <Separator />}
                            {thinkingControls}
                          </>
                        )}
                      </div>
                    </Disclosure>
                  )}
                </div>
              </div>
            </div>
          )}
        </div>

        <DialogFooter className="mx-0 mt-0 mb-0 shrink-0 px-4 sm:px-6">
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {msg("auto.features.submit.components.modelconfigmodal.10")}
          </Button>
          <Button
            onClick={handleSave}
            disabled={
              (!draft.name.trim() && !noneLabel) ||
              (!nameOnly &&
                !effortOnly &&
                ((takesTemperature &&
                  draft.temperature != null &&
                  (!Number.isFinite(draft.temperature) ||
                    draft.temperature < 0 ||
                    draft.temperature > maxTemperature)) ||
                  (draft.max_tokens != null &&
                    (!Number.isInteger(draft.max_tokens) || draft.max_tokens < 1))))
            }
          >
            {msg("auto.features.submit.components.modelconfigmodal.11")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
