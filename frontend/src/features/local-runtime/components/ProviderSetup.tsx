"use client";

/*
 * The Mac app's provider setup, shared by the composer's "Add provider" item
 * and the setup tour's agents stop. The wizard and the list are ported from
 * T3 Code (MIT, T3 Tools Inc.): AddProviderInstanceDialog and
 * WelcomeAgentSetup, in Skynet's components. Nothing here installs a CLI or
 * reads a credential: the user installs and signs in from links and commands.
 */

import * as React from "react";
import { toast } from "react-toastify";
import { msg } from "@/shared/lib/messages";
import { modelProviderSlug } from "@/shared/lib/model-provider";
import { radioNavigationIndex } from "@/shared/lib/radio-navigation";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { CopyButton } from "@/shared/ui/copy-button";
import { ArrowLeft, ArrowRight, ArrowSquareOut, Check, Plus, X } from "@/shared/ui/icons";
import { ProviderLogo } from "@/shared/ui/provider-logo";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Switch } from "@/shared/ui/primitives/switch";
import { WizardStepper } from "@/shared/ui/wizard-stepper";
import { searchRegistryAgents, useHostCliProviders } from "../hooks/use-host-cli-providers";
import {
  PROVIDERS_CHANGED_EVENT,
  IDENTITY_STEP,
  PROVIDER_STATE_LABELS,
  REGISTRY_SEARCH_DEBOUNCE_MS,
  WIZARD_STEP_LABELS,
  agentProvider,
  groupProviders,
  labelError,
  providerName,
  providerOptions,
  providerState,
  resolveWizardNavigation,
  wizardSteps,
  type HostCliProvider,
  type RegistryAgent,
  type WizardNavigation,
} from "../lib/add-provider";

type SaveChoice = (id: string, choice: { enabled: boolean; label: string | null }) => Promise<void>;

function announceChange() {
  window.dispatchEvent(new Event(PROVIDERS_CHANGED_EVENT));
}

function Mark({ provider, size = 20 }: { provider: HostCliProvider; size?: number }) {
  return <ProviderLogo slug={modelProviderSlug(`${provider.id}/model`)} size={size} />;
}

function ExternalLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex items-center gap-1 text-xs text-primary underline-offset-4 hover:underline"
    >
      {children}
      <ArrowSquareOut aria-hidden className="size-3" />
    </a>
  );
}

/**
 * The "Add provider" wizard body: Provider, Identity, then Config (a CLI) or
 * Sign in (a registry agent). With `initial` it edits that provider and
 * starts on Identity. The caller frames it: a dialog, or the tour's card.
 */
export function AddProviderWizard({
  providers,
  initial,
  save,
  onDone,
  onCancel,
}: {
  providers: readonly HostCliProvider[];
  initial?: HostCliProvider;
  save: SaveChoice;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [selected, setSelected] = React.useState<HostCliProvider | null>(initial ?? null);
  const [step, setStep] = React.useState(initial ? IDENTITY_STEP : 0);
  // The stepper opens only the steps already visited; Next moves forward.
  const [furthest, setFurthest] = React.useState(step);
  const goTo = (next: number) => {
    setStep(next);
    setFurthest((f) => Math.max(f, next));
  };
  const rtl = getActiveDir() === "rtl";
  const BackArrow = rtl ? ArrowRight : ArrowLeft;
  const NextArrow = rtl ? ArrowLeft : ArrowRight;
  const [label, setLabel] = React.useState(initial?.label ?? "");
  const [attempted, setAttempted] = React.useState(false);
  const [error, setError] = React.useState<WizardNavigation | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [added, setAdded] = React.useState(false);
  const editing = initial !== undefined;
  const steps = wizardSteps(selected?.kind ?? "cli");
  const options = providerOptions(providers);
  const currentLabelError = labelError(label);
  const isAcp = selected?.kind === "acp";
  const lastStep = steps.length - 1;
  // A registry agent saves at Identity and then shows how it signs in, as in T3.
  const saveStep = isAcp ? IDENTITY_STEP : lastStep;

  const navigate = (requested: number) => {
    const result = resolveWizardNavigation(step, requested, steps.length, {
      labelError: currentLabelError,
      prerequisite: { step: 0, error: selected ? null : "local_providers.wizard.pick_provider" },
    });
    if (result.kind === "blocked") {
      setAttempted(true);
      setError(result);
    } else {
      setError(null);
    }
    goTo(result.step);
  };

  const choose = (provider: HostCliProvider) => {
    setSelected(provider);
    setLabel(provider.label ?? "");
    setAttempted(false);
    setError(null);
  };

  const submit = async () => {
    setAttempted(true);
    if (!selected || currentLabelError || saving) return;
    setSaving(true);
    try {
      await save(selected.id, {
        enabled: editing ? selected.enabled : true,
        label: label.trim() || null,
      });
      announceChange();
    } catch {
      setSaving(false);
      toast.error(msg("local_providers.wizard.save_failed"));
      return;
    }
    setSaving(false);
    if (isAcp && !editing) {
      setAdded(true);
      goTo(lastStep);
      return;
    }
    toast.success(
      msg(editing ? "local_providers.wizard.saved" : "local_providers.wizard.added", {
        name: label.trim() || selected.name,
      }),
    );
    onDone();
  };

  const onLabelKey = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Enter" || event.repeat || event.nativeEvent.isComposing) return;
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    if (step >= saveStep) void submit();
    else navigate(step + 1);
  };

  // One radio takes Tab (the chosen one, else the first); the arrows move
  // the choice, as in a native radio group.
  const focusIndex = Math.max(
    0,
    options.findIndex((p) => p.id === selected?.id),
  );
  const onRadioKey = (index: number, event: React.KeyboardEvent<HTMLButtonElement>) => {
    const next = radioNavigationIndex(event.key, index, options.length, rtl);
    const provider = next === null ? undefined : options[next];
    if (next === null || !provider) return;
    event.preventDefault();
    choose(provider);
    event.currentTarget.parentElement
      ?.querySelectorAll<HTMLButtonElement>('[role="radio"]')
      [next]?.focus();
  };

  const radio = (provider: HostCliProvider, index: number) => {
    const on = selected?.id === provider.id;
    return (
      <button
        key={provider.id}
        type="button"
        role="radio"
        aria-checked={on}
        tabIndex={index === focusIndex ? 0 : -1}
        onKeyDown={(event) => onRadioKey(index, event)}
        onClick={() => choose(provider)}
        className={cn(
          "flex min-h-11 items-center gap-2.5 rounded-lg border px-3 py-2 text-start text-sm transition-colors",
          "focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/40",
          on ? "border-primary bg-primary-fill/10" : "border-border hover:bg-accent/60",
        )}
      >
        <Mark provider={provider} />
        <span className="min-w-0 flex-1 truncate font-medium" dir="ltr">
          {provider.name}
        </span>
        {!provider.installed && (
          <span className="shrink-0 text-xs text-muted-foreground">
            {msg("local_providers.state.install")}
          </span>
        )}
      </button>
    );
  };

  const stepError =
    attempted && error?.kind === "blocked" && error.step === step ? error.error : null;

  return (
    <div className="flex flex-col gap-4">
      <WizardStepper
        steps={steps.map((id) => ({ id, label: msg(WIZARD_STEP_LABELS[id]) }))}
        step={step}
        maxReachableStep={added ? step : furthest}
        validateStep={(i) =>
          i === 0 ? selected !== null : i === IDENTITY_STEP ? !currentLabelError : true
        }
        // An edit keeps its provider, so its Provider step stays closed.
        onSelect={(i) => (editing && i === 0 ? undefined : navigate(i))}
        locked={saving || added}
      />

      {step === 0 && (
        <div className="flex flex-col gap-2">
          <div id="add-provider-pick" className="text-sm font-medium">
            {msg("local_providers.wizard.step.provider")}
          </div>
          <div
            role="radiogroup"
            aria-labelledby="add-provider-pick"
            className="grid grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] gap-2"
          >
            {options.map(radio)}
          </div>
          <div className="flex items-center gap-3 text-xs text-muted-foreground">
            <div aria-hidden className="flex-1 border-t border-border/70" />
            <span>{msg("local_providers.wizard.registry_divider")}</span>
            <div aria-hidden className="flex-1 border-t border-border/70" />
          </div>
          <RegistrySearch
            selectedId={selected?.id ?? null}
            onAdd={(agent) => {
              // A listed agent's own row keeps the label the user saved.
              choose(providers.find((p) => p.id === agent.id) ?? agentProvider(agent));
              goTo(IDENTITY_STEP);
            }}
          />
          {stepError && (
            <p role="alert" className="text-xs text-destructive">
              {msg(stepError)}
            </p>
          )}
        </div>
      )}

      {step === IDENTITY_STEP && selected && (
        <div className="flex flex-col gap-3">
          <div className="flex items-center gap-2.5">
            <Mark provider={selected} />
            <span className="min-w-0 truncate text-sm font-medium" dir="ltr">
              {selected.name}
            </span>
            {selected.install_url && (
              <span className="ms-auto shrink-0">
                <ExternalLink href={selected.install_url}>
                  {msg("local_providers.wizard.docs")}
                </ExternalLink>
              </span>
            )}
          </div>
          <div className="flex flex-col gap-1.5">
            <label htmlFor="add-provider-label" className="text-sm font-medium">
              {msg("local_providers.wizard.label")}
            </label>
            <Input
              id="add-provider-label"
              dir="auto"
              autoFocus
              aria-describedby="add-provider-label-hint"
              aria-invalid={attempted && currentLabelError !== null}
              placeholder={msg("local_providers.wizard.label_placeholder")}
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              onKeyDown={onLabelKey}
            />
            <p id="add-provider-label-hint" className="text-xs text-muted-foreground">
              {msg("local_providers.wizard.label_hint")}
            </p>
            {attempted && currentLabelError && (
              <p role="alert" className="text-xs text-destructive">
                {msg(currentLabelError)}
              </p>
            )}
          </div>
        </div>
      )}

      {step === 2 && selected && !isAcp && <ConfigStep provider={selected} />}

      {step === 2 && selected && isAcp && (
        <p className="text-sm leading-relaxed text-muted-foreground">
          {selected.installed
            ? msg("local_providers.wizard.found", { name: label.trim() || selected.name })
            : msg("local_providers.wizard.acp_sign_in", { name: label.trim() || selected.name })}
        </p>
      )}

      <div className="flex items-center gap-2 border-t border-border/60 pt-3">
        {added ? (
          <Button size="sm" className="ms-auto" onClick={onDone}>
            {msg("local_providers.wizard.done")}
          </Button>
        ) : (
          <>
            {step === 0 || (editing && step === IDENTITY_STEP) ? (
              <Button
                variant="plain"
                size="icon"
                className="-ms-2"
                aria-label={msg("local_providers.wizard.cancel")}
                disabled={saving}
                onClick={onCancel}
              >
                <X className="size-4 group-hover/btn:rotate-90" aria-hidden />
              </Button>
            ) : (
              <Button
                variant="plain"
                size="icon"
                aria-label={msg("local_providers.wizard.back")}
                disabled={saving}
                onClick={() => navigate(step - 1)}
              >
                <BackArrow
                  className="size-4 group-hover/btn:-translate-x-0.5 rtl:group-hover/btn:translate-x-0.5"
                  aria-hidden
                />
              </Button>
            )}
            {step >= saveStep ? (
              <Button
                size="icon"
                className="ms-auto"
                aria-label={msg(
                  saving
                    ? "local_providers.wizard.adding"
                    : editing
                      ? "local_providers.wizard.save"
                      : "local_providers.wizard.add",
                )}
                disabled={saving}
                onClick={() => void submit()}
              >
                {editing ? (
                  <Check className="size-4" aria-hidden />
                ) : (
                  <Plus className="size-4" aria-hidden />
                )}
              </Button>
            ) : (
              <Button
                size="icon"
                className="ms-auto"
                aria-label={msg("local_providers.wizard.next")}
                onClick={() => navigate(step + 1)}
              >
                <NextArrow className="size-4" aria-hidden />
              </Button>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/** The Config step of a CLI: where it stands on this Mac, and how to install or sign in. */
function ConfigStep({ provider }: { provider: HostCliProvider }) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      {provider.installed ? (
        <p className="text-muted-foreground">
          {msg("local_providers.wizard.found", { name: provider.binary ?? provider.name })}
        </p>
      ) : (
        <div className="flex flex-col gap-1.5">
          <p className="text-muted-foreground">
            {msg("local_providers.wizard.not_found", { name: provider.binary ?? provider.name })}
          </p>
          {provider.install_url && (
            <ExternalLink href={provider.install_url}>
              {msg("local_providers.wizard.install")}
            </ExternalLink>
          )}
        </div>
      )}
      {provider.login_command ? (
        <div className="flex flex-col gap-1.5">
          <p className="text-muted-foreground">{msg("local_providers.wizard.sign_in_command")}</p>
          <div className="flex items-center gap-2 rounded-lg bg-muted px-3 py-2">
            <code dir="ltr" className="min-w-0 flex-1 truncate font-mono text-xs">
              {provider.login_command}
            </code>
            <CopyButton
              text={provider.login_command}
              ariaLabel={msg("local_providers.wizard.copy_command")}
            />
          </div>
        </div>
      ) : (
        <p className="text-muted-foreground">{msg("local_providers.wizard.no_config")}</p>
      )}
    </div>
  );
}

/** T3's registry search: debounced, with its loading, empty and error states. */
function RegistrySearch({
  selectedId,
  onAdd,
}: {
  selectedId: string | null;
  onAdd: (agent: RegistryAgent) => void;
}) {
  const [query, setQuery] = React.useState("");
  const [agents, setAgents] = React.useState<RegistryAgent[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [tries, setTries] = React.useState(0);
  React.useEffect(() => {
    let active = true;
    setAgents(null);
    setFailed(false);
    const timer = setTimeout(() => {
      searchRegistryAgents(query.trim())
        .then((rows) => {
          if (active) setAgents(rows);
        })
        .catch(() => {
          if (active) setFailed(true);
        });
    }, REGISTRY_SEARCH_DEBOUNCE_MS);
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [query, tries]);
  return (
    <div className="flex flex-col gap-2">
      <Input
        type="search"
        dir="auto"
        aria-label={msg("local_providers.registry.search")}
        placeholder={msg("local_providers.registry.search")}
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />
      {/* A fixed height: the box keeps its size while it searches, so the dialog does not jump. */}
      <div className="flex h-56 flex-col">
        {failed ? (
          <div role="alert" className="m-auto flex items-center gap-2 text-xs text-destructive">
            {msg("local_providers.registry.failed")}
            <Button variant="ghost" size="xs" onClick={() => setTries((n) => n + 1)}>
              {msg("local_providers.retry")}
            </Button>
          </div>
        ) : agents === null ? (
          <p role="status" className="m-auto text-xs text-muted-foreground">
            {msg("local_providers.registry.searching")}
          </p>
        ) : agents.length === 0 ? (
          <div role="status" className="m-auto text-center text-sm">
            <p>{msg("local_providers.registry.empty")}</p>
            <p className="mt-1 text-xs text-muted-foreground">
              {msg("local_providers.registry.empty_hint")}
            </p>
          </div>
        ) : (
          <ul className="flex min-h-0 flex-1 flex-col divide-y divide-border/60 overflow-y-auto">
            {agents.map((agent) => (
              <li key={agent.id} className="flex items-center gap-2.5 py-2">
                <Mark provider={agentProvider(agent)} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium" dir="ltr">
                    {agent.name}
                  </p>
                  {agent.description && (
                    <p className="truncate text-xs text-muted-foreground" dir="auto">
                      {agent.description}
                    </p>
                  )}
                </div>
                <Button
                  variant="plain"
                  size="icon-sm"
                  className="shrink-0"
                  disabled={agent.added || selectedId === agent.id}
                  aria-label={
                    agent.added
                      ? msg("local_providers.registry.added")
                      : msg("local_providers.registry.add_named", { name: agent.name })
                  }
                  onClick={() => onAdd(agent)}
                >
                  {agent.added ? (
                    <Check className="size-4" aria-hidden />
                  ) : (
                    <Plus className="size-4 group-hover/btn:rotate-90" aria-hidden />
                  )}
                </Button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

/**
 * The composer's "Add provider" dialog (Mac app only). It opens at once and
 * shows the loading line while the list loads. The content mounts on each
 * open, so each open loads the list once and the wizard starts fresh.
 */
export function AddProviderDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-[min(36rem,92vw)]" aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle className="sr-only">{msg("local_providers.wizard.title")}</DialogTitle>
        </DialogHeader>
        <AddProviderContent onClose={() => onOpenChange(false)} />
      </DialogContent>
    </Dialog>
  );
}

/** The dialog's body; it loads the list when it mounts, not with the composer. */
function AddProviderContent({ onClose }: { onClose: () => void }) {
  const { providers, error, reload, save } = useHostCliProviders();
  return (
    <ProviderBody providers={providers} error={error} reload={reload}>
      {(rows) => (
        <AddProviderWizard providers={rows} save={save} onDone={onClose} onCancel={onClose} />
      )}
    </ProviderBody>
  );
}

/** The list's loading and error states; the children render once it loads. */
function ProviderBody({
  providers,
  error,
  reload,
  children,
}: {
  providers: HostCliProvider[] | null;
  error: boolean;
  reload: () => void;
  children: (providers: HostCliProvider[]) => React.ReactNode;
}) {
  if (error) {
    return (
      <div role="alert" className="flex items-center gap-2 text-sm text-destructive">
        {msg("local_providers.load_failed")}
        <Button variant="ghost" size="xs" onClick={reload}>
          {msg("local_providers.retry")}
        </Button>
      </div>
    );
  }
  if (!providers) {
    return (
      <p role="status" className="text-sm text-muted-foreground">
        {msg("local_providers.loading")}
      </p>
    );
  }
  return <>{children(providers)}</>;
}

/**
 * The setup tour's agents list, T3's welcome agent setup: Claude Code, Codex
 * and Antigravity first, then the other CLIs on this Mac and the added
 * agents. Each row turns the provider on or off for the composer, or opens
 * the wizard to configure it; "Add provider" opens it to add one.
 */
export function ProviderSetupList() {
  const { providers, error, reload, save, remove } = useHostCliProviders();
  const [wizard, setWizard] = React.useState<{ initial?: HostCliProvider } | null>(null);
  // One row saves at a time: the wizard copies its row, so an open save would make that copy stale.
  const [busy, setBusy] = React.useState(false);

  const toggle = async (provider: HostCliProvider, enabled: boolean) => {
    setBusy(true);
    try {
      await save(provider.id, { enabled, label: provider.label });
      announceChange();
    } catch {
      toast.error(msg("local_providers.wizard.save_failed"));
    } finally {
      setBusy(false);
    }
  };

  const drop = async (provider: HostCliProvider) => {
    setBusy(true);
    try {
      await remove(provider.id);
      announceChange();
    } catch {
      toast.error(msg("local_providers.wizard.save_failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <ProviderBody providers={providers} error={error} reload={reload}>
      {(rows) => {
        if (wizard) {
          return (
            <AddProviderWizard
              providers={rows}
              initial={wizard.initial}
              save={save}
              onDone={() => setWizard(null)}
              onCancel={() => setWizard(null)}
            />
          );
        }
        const groups = groupProviders(rows);
        const shown = [...groups.firstClass, ...groups.found];
        return (
          <div className="flex flex-col gap-2">
            <ul className="flex flex-col divide-y divide-border/60">
              {shown.map((provider) => {
                const state = providerState(provider);
                return (
                  <li key={provider.id} className="flex items-center gap-2.5 py-2">
                    <Mark provider={provider} />
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-sm font-medium" dir="auto">
                        {providerName(provider)}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {state === "install" && provider.install_url ? (
                          <ExternalLink href={provider.install_url}>
                            {msg(PROVIDER_STATE_LABELS[state])}
                          </ExternalLink>
                        ) : (
                          msg(PROVIDER_STATE_LABELS[state])
                        )}
                      </p>
                    </div>
                    <Button
                      variant="ghost"
                      size="xs"
                      disabled={busy}
                      aria-label={msg("local_providers.configure_named", {
                        name: providerName(provider),
                      })}
                      onClick={() => setWizard({ initial: provider })}
                    >
                      {msg("local_providers.configure")}
                    </Button>
                    {provider.kind === "acp" && (
                      <Button
                        variant="ghost"
                        size="xs"
                        disabled={busy}
                        aria-label={msg("local_providers.remove_named", {
                          name: providerName(provider),
                        })}
                        onClick={() => void drop(provider)}
                      >
                        {msg("local_providers.remove")}
                      </Button>
                    )}
                    {state !== "install" && (
                      <Switch
                        checked={provider.enabled}
                        disabled={busy}
                        aria-label={msg("local_providers.use_named", {
                          name: providerName(provider),
                        })}
                        onCheckedChange={(on) => void toggle(provider, on)}
                      />
                    )}
                  </li>
                );
              })}
            </ul>
            <Button variant="outline" size="sm" className="w-fit" onClick={() => setWizard({})}>
              <Plus aria-hidden />
              {msg("local_providers.add")}
            </Button>
          </div>
        );
      }}
    </ProviderBody>
  );
}
