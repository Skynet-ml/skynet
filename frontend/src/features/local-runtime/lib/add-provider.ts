/*
 * The Mac app's provider setup: the "Add provider" wizard and the welcome
 * list the setup tour shows. Ported from T3 Code (MIT, T3 Tools Inc.):
 * AddProviderInstanceDialog.logic.ts (steps and navigation) and
 * welcomePage.logic.ts (groups and their order). Skynet has one provider per
 * CLI and asks for no label, so there is no Identity step. Pure data, so
 * node tests can check it without a browser.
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
  /** Whether the composer lists it: false only for an agent the user removed. */
  enabled: boolean;
  /** Whether the user saved a choice for it. */
  added: boolean;
  /** The terminal command that signs the CLI in, where it has one. */
  login_command: string | null;
  /** The vendor's own install command, where it has one; a registry agent installs through Skynet. */
  install_command: string | null;
  install_url: string | null;
  description: string | null;
  /** Whether it sells its own plan or model use; the setup screens leave out the others. */
  own_plan: boolean;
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

export type WizardStepId = "provider" | "signIn";

/** The wizard's steps: pick a provider, then sign in to it. Skynet asks for no label. */
export function wizardSteps(): readonly WizardStepId[] {
  return ["provider", "signIn"];
}

export const WIZARD_STEP_LABELS: Record<WizardStepId, MessageKey> = {
  provider: "local_providers.wizard.step.provider",
  signIn: "local_providers.wizard.step.sign_in",
};

/** The Sign in step's index. */
export const SIGN_IN_STEP = 1;

export type WizardNavigation =
  | { readonly kind: "navigate"; readonly step: number }
  | { readonly kind: "blocked"; readonly step: number; readonly error: MessageKey };

/**
 * Where a step request lands: a missing provider holds the user on the
 * Provider step. Going back is never blocked. T3's resolveWizardNavigation,
 * without its identity check.
 */
export function resolveWizardNavigation(
  currentStep: number,
  requestedStep: number,
  stepCount: number,
  prerequisite?: { readonly step: number; readonly error: MessageKey | null },
): WizardNavigation {
  const lastStep = Math.max(0, stepCount - 1);
  const targetStep = Math.max(0, Math.min(lastStep, requestedStep));
  if (prerequisite?.error && currentStep <= prerequisite.step && targetStep > prerequisite.step) {
    return {
      kind: "blocked",
      step: Math.min(prerequisite.step, lastStep),
      error: prerequisite.error,
    };
  }
  return { kind: "navigate", step: targetStep };
}

/** The CLIs T3 always shows first, in its order: Claude, Codex, Antigravity. */
export const FIRST_CLASS_PROVIDERS = ["claude-code", "codex-cli", "antigravity"] as const;

export type ProviderState = "install" | "ready";

/**
 * A provider's setup state, as T3's getOnboardingProviderState reads it:
 * a missing CLI needs an install, and the rest are ready. Skynet reads no
 * sign-in state, so there is no signIn state.
 */
export function providerState(provider: HostCliProvider): ProviderState {
  return !provider.installed && provider.kind === "cli" ? "install" : "ready";
}

export const PROVIDER_STATE_LABELS: Record<ProviderState, MessageKey> = {
  install: "local_providers.state.install",
  ready: "local_providers.state.ready",
};

const STATE_ORDER: Record<ProviderState, number> = { ready: 0, install: 1 };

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
    // An agent the user added stays, so the user can still remove it.
    (p) =>
      !(FIRST_CLASS_PROVIDERS as readonly string[]).includes(p.id) &&
      (p.own_plan || p.kind === "acp"),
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

/** The CLIs the Provider step lists, in this order. Every other provider is found by search. */
export const TOP_PROVIDERS = [
  "claude-code",
  "codex-cli",
  "antigravity",
  "muse",
  "opencode",
  "copilot",
] as const;

/** The CLIs the Provider step offers: the top CLIs that the backend lists, in their order. */
export function providerOptions(providers: readonly HostCliProvider[]): HostCliProvider[] {
  return TOP_PROVIDERS.flatMap((id) => providers.filter((p) => p.id === id && p.kind === "cli"));
}

/**
 * The CLIs the registry search adds before its own agents: every CLI that is
 * not a top CLI and whose name or id holds the query, by name.
 */
export function searchOnlyProviders(
  providers: readonly HostCliProvider[],
  query: string,
): HostCliProvider[] {
  const needle = query.trim().toLowerCase();
  return providers
    .filter(
      (p) =>
        p.kind === "cli" &&
        p.own_plan &&
        !(TOP_PROVIDERS as readonly string[]).includes(p.id) &&
        (!needle || p.name.toLowerCase().includes(needle) || p.id.includes(needle)),
    )
    .sort((a, b) => a.name.localeCompare(b.name));
}

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
export { PROVIDERS_CHANGED_EVENT } from "../../../shared/lib/providers-changed.ts";

/** T3 waits this long after the last key before it searches the registry. */
export const REGISTRY_SEARCH_DEBOUNCE_MS = 300;

// The registry has this agent twice. Skynet runs the other entry, which its own list names "Grok Build".
const SAME_AGENT: Readonly<Record<string, string>> = { "grok-build": "cursor" };

/**
 * The rows of Skynet's own list that the engine's search found, in the engine's order.
 * An agent that Skynet's list leaves out stays hidden.
 */
export function registryMatches(
  listed: readonly RegistryAgent[],
  found: ReadonlyArray<{ readonly id: string }>,
): RegistryAgent[] {
  const ids = new Set(found.map(({ id }) => `acp:${SAME_AGENT[id] ?? id}`));
  return [...ids].flatMap((id) => listed.filter((agent) => agent.id === id));
}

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
    install_command: null,
    install_url: agent.install_url,
    description: agent.description,
    // The registry search returns only agents with their own plan.
    own_plan: true,
  };
}
