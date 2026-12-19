/*
 * The Mac app's provider setup: the "Add provider" wizard and the welcome
 * list the setup tour shows. Ported from T3 Code (MIT, T3 Tools Inc.):
 * AddProviderInstanceDialog.logic.ts (steps and navigation) and
 * welcomePage.logic.ts (groups and their order). Skynet has one provider per
 * CLI, so the Identity step keeps only the label: no instance id or accent
 * color. Pure data, so node tests can check it without a browser.
 */

import type { MessageKey } from "@/shared/lib/messages";

/** One row of `GET /local/host-cli/providers`. */
export interface HostCliProvider {
  id: string;
  name: string;
  /** The user's name for it; null shows `name`. */
  label: string | null;
  /** `cli` is a CLI Skynet drives itself; `acp` an ACP registry agent. */
  kind: "cli" | "acp";
  /** The CLI's command; null for a registry agent. */
  binary: string | null;
  /** Whether the CLI is on this Mac (an agent: whether Skynet installed it). */
  installed: boolean;
  /** Whether the composer lists it. */
  enabled: boolean;
  /** Whether the user saved a choice for it. */
  added: boolean;
  /** The terminal command that signs the CLI in, where it has one. */
  login_command: string | null;
  install_url: string | null;
  description: string | null;
}

/** One row of `GET /local/host-cli/providers/registry`. */
export interface RegistryAgent {
  id: string;
  name: string;
  description: string | null;
  install_url: string | null;
  installed: boolean;
  added: boolean;
}

export type WizardStepId = "provider" | "identity" | "config" | "signIn";

/** The wizard's steps: a CLI ends on Config, a registry agent on Sign in (T3's ACP steps). */
export function wizardSteps(kind: HostCliProvider["kind"]): readonly WizardStepId[] {
  return kind === "acp" ? ["provider", "identity", "signIn"] : ["provider", "identity", "config"];
}

export const WIZARD_STEP_LABELS: Record<WizardStepId, MessageKey> = {
  provider: "local_providers.wizard.step.provider",
  identity: "local_providers.wizard.step.identity",
  config: "local_providers.wizard.step.config",
  signIn: "local_providers.wizard.step.sign_in",
};

/** The Identity step's index, as in T3. */
export const IDENTITY_STEP = 1;

/** The backend refuses a longer label (provider_choices.LABEL_MAX_LENGTH). */
export const LABEL_MAX_LENGTH = 64;

/** The label's error, or null; a blank label is fine and shows the provider's name. */
export function labelError(label: string): MessageKey | null {
  return label.trim().length > LABEL_MAX_LENGTH ? "local_providers.wizard.label_too_long" : null;
}

export type WizardNavigation =
  | { readonly kind: "navigate"; readonly step: number }
  | { readonly kind: "blocked"; readonly step: number; readonly error: MessageKey };

/**
 * Where a step request lands: a missing provider holds the user on the
 * Provider step, and a bad label holds them on Identity. Going back is never
 * blocked. T3's resolveWizardNavigation, with the label in place of the id.
 */
export function resolveWizardNavigation(
  currentStep: number,
  requestedStep: number,
  stepCount: number,
  validation: {
    readonly labelError: MessageKey | null;
    readonly identityStep?: number;
    readonly prerequisite?: { readonly step: number; readonly error: MessageKey | null };
  },
): WizardNavigation {
  const lastStep = Math.max(0, stepCount - 1);
  const targetStep = Math.max(0, Math.min(lastStep, requestedStep));
  const identityStep = validation.identityStep ?? IDENTITY_STEP;
  const prerequisite = validation.prerequisite;
  if (prerequisite?.error && currentStep <= prerequisite.step && targetStep > prerequisite.step) {
    return {
      kind: "blocked",
      step: Math.min(prerequisite.step, lastStep),
      error: prerequisite.error,
    };
  }
  if (currentStep <= identityStep && targetStep > identityStep && validation.labelError !== null) {
    return {
      kind: "blocked",
      step: Math.min(identityStep, lastStep),
      error: validation.labelError,
    };
  }
  return { kind: "navigate", step: targetStep };
}

/** The CLIs T3 always shows first, in its order: Claude, Codex, Antigravity. */
export const FIRST_CLASS_PROVIDERS = ["claude-code", "codex-cli", "antigravity"] as const;

export type ProviderState = "install" | "disabled" | "ready";

/**
 * A provider's setup state, as T3's getOnboardingProviderState reads it:
 * a missing CLI needs an install, one the user turned off is off, and the
 * rest are ready. Skynet reads no sign-in state, so there is no signIn state.
 */
export function providerState(provider: HostCliProvider): ProviderState {
  if (!provider.installed && provider.kind === "cli") return "install";
  return provider.enabled ? "ready" : "disabled";
}

export const PROVIDER_STATE_LABELS: Record<ProviderState, MessageKey> = {
  install: "local_providers.state.install",
  disabled: "local_providers.state.disabled",
  ready: "local_providers.state.ready",
};

const STATE_ORDER: Record<ProviderState, number> = { ready: 0, disabled: 1, install: 2 };

/** The name the list shows: the user's label, else the provider's own name. */
export function providerName(provider: HostCliProvider): string {
  return provider.label || provider.name;
}

/**
 * The welcome list's groups, as T3's groupWelcomeAgents makes them. The
 * first-class CLIs always show, in their order. `found` holds the other CLIs
 * on this Mac and the agents the user added, ready first, then by name.
 * `available` holds the CLIs that are not on this Mac, for the Add step.
 */
export function groupProviders(providers: readonly HostCliProvider[]): {
  firstClass: HostCliProvider[];
  found: HostCliProvider[];
  available: HostCliProvider[];
} {
  const firstClass = FIRST_CLASS_PROVIDERS.flatMap((id) => providers.filter((p) => p.id === id));
  const rest = providers.filter(
    (p) => !(FIRST_CLASS_PROVIDERS as readonly string[]).includes(p.id),
  );
  // The backend lists a registry agent only when the user added it or Skynet
  // installed it in some version, so every one it returns counts as found.
  const isFound = (p: HostCliProvider) => p.installed || p.added || p.kind === "acp";
  const found = rest
    .filter(isFound)
    .sort(
      (a, b) =>
        STATE_ORDER[providerState(a)] - STATE_ORDER[providerState(b)] ||
        providerName(a).localeCompare(providerName(b)),
    );
  return { firstClass, found, available: rest.filter((p) => !isFound(p)) };
}

/**
 * The CLIs the Provider step offers: the first-class ones, then the ones on
 * this Mac, then the rest, each by name. Registry agents come from the search.
 */
export function providerOptions(providers: readonly HostCliProvider[]): HostCliProvider[] {
  const rank = (p: HostCliProvider) => {
    const first = (FIRST_CLASS_PROVIDERS as readonly string[]).indexOf(p.id);
    return first >= 0 ? first : p.installed ? 10 : 20;
  };
  return providers
    .filter((p) => p.kind === "cli")
    .sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
}

/** Tells the composer's model list to load again after a provider change. */
export const PROVIDERS_CHANGED_EVENT = "skynet:host-cli-providers-changed";

/** T3 waits this long after the last key before it searches the registry. */
export const REGISTRY_SEARCH_DEBOUNCE_MS = 300;

/** A registry search row, as a provider the wizard can add. */
export function agentProvider(agent: RegistryAgent): HostCliProvider {
  return {
    id: agent.id,
    name: agent.name,
    label: null,
    kind: "acp",
    binary: null,
    installed: agent.installed,
    enabled: true,
    added: agent.added,
    login_command: null,
    install_url: agent.install_url,
    description: agent.description,
  };
}
