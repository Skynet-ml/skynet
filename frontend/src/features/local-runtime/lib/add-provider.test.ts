import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import {
  agentProvider,
  groupProviders,
  labelError,
  providerOptions,
  providerState,
  resolveWizardNavigation,
  wizardSteps,
  PROVIDER_STATE_LABELS,
  WIZARD_STEP_LABELS,
  type HostCliProvider,
} from "./add-provider.ts";

function provider(id: string, over: Partial<HostCliProvider> = {}): HostCliProvider {
  return {
    id,
    name: id,
    label: null,
    kind: "cli",
    binary: id,
    installed: true,
    enabled: true,
    added: false,
    login_command: null,
    install_url: null,
    description: null,
    ...over,
  };
}

test("a CLI ends on Config and a registry agent on Sign in, as in T3", () => {
  assert.deepEqual(wizardSteps("cli"), ["provider", "identity", "config"]);
  assert.deepEqual(wizardSteps("acp"), ["provider", "identity", "signIn"]);
});

test("the label may be blank but not longer than 64 characters", () => {
  assert.equal(labelError(""), null);
  assert.equal(labelError("  Work  "), null);
  assert.equal(labelError("x".repeat(64)), null);
  assert.equal(labelError("x".repeat(65)), "local_providers.wizard.label_too_long");
});

test("navigation holds a missing provider and a bad label, and never blocks going back", () => {
  const bad = "local_providers.wizard.label_too_long" as const;
  const pick = "local_providers.wizard.pick_provider" as const;
  assert.deepEqual(resolveWizardNavigation(0, 2, 3, { labelError: null }), {
    kind: "navigate",
    step: 2,
  });
  assert.deepEqual(resolveWizardNavigation(1, 2, 3, { labelError: bad }), {
    kind: "blocked",
    step: 1,
    error: bad,
  });
  assert.deepEqual(resolveWizardNavigation(2, 0, 3, { labelError: bad }), {
    kind: "navigate",
    step: 0,
  });
  assert.deepEqual(
    resolveWizardNavigation(0, 1, 3, { labelError: null, prerequisite: { step: 0, error: pick } }),
    { kind: "blocked", step: 0, error: pick },
  );
  assert.deepEqual(resolveWizardNavigation(1, 9, 3, { labelError: null }), {
    kind: "navigate",
    step: 2,
  });
});

test("the state reads install, then off, then ready", () => {
  assert.equal(providerState(provider("kiro", { installed: false })), "install");
  assert.equal(providerState(provider("kiro", { enabled: false })), "disabled");
  assert.equal(providerState(provider("kiro")), "ready");
  // Skynet installs an added agent on its first turn, so it never needs an install here.
  assert.equal(providerState(provider("acp:goose", { kind: "acp", installed: false })), "ready");
});

test("the welcome groups keep T3's first-class order and show only found providers next", () => {
  const groups = groupProviders([
    provider("opencode", { enabled: false }),
    provider("kiro", { installed: false }),
    provider("codex-cli"),
    provider("antigravity", { installed: false }),
    provider("acp:goose", { kind: "acp", installed: false, added: true, name: "Goose" }),
    provider("claude-code"),
    provider("copilot"),
  ]);
  assert.deepEqual(
    groups.firstClass.map((p) => p.id),
    ["claude-code", "codex-cli", "antigravity"],
  );
  assert.deepEqual(
    groups.found.map((p) => p.id),
    // Ready ones by name ("copilot" before "Goose"), then the one turned off.
    ["copilot", "acp:goose", "opencode"],
  );
  assert.deepEqual(
    groups.available.map((p) => p.id),
    ["kiro"],
  );
});

test("a registry agent the backend lists stays found after a version bump clears installed", () => {
  const groups = groupProviders([
    provider("acp:goose", { kind: "acp", binary: null, installed: false, added: false, name: "Goose" }),
  ]);
  assert.deepEqual(groups.found.map((p) => p.id), ["acp:goose"]);
  assert.deepEqual(groups.available, []);
});

test("the Provider step lists CLIs only: first class, then installed, then the rest", () => {
  const ids = providerOptions([
    provider("kiro", { installed: false }),
    provider("opencode"),
    provider("acp:goose", { kind: "acp" }),
    provider("codex-cli", { installed: false }),
    provider("claude-code"),
  ]).map((p) => p.id);
  assert.deepEqual(ids, ["claude-code", "codex-cli", "opencode", "kiro"]);
});

test("a registry search row becomes an agent the wizard can add", () => {
  const agent = agentProvider({
    id: "acp:goose",
    name: "Goose",
    description: null,
    install_url: null,
    installed: false,
    added: false,
  });
  assert.equal(agent.kind, "acp");
  assert.equal(wizardSteps(agent.kind).at(-1), "signIn");
});

test("every step and state label is in the base and English catalogs", () => {
  const dir = join(import.meta.dirname, "../../../../../i18n/locales/ui");
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(readFileSync(join(dir, `${locale}.json`), "utf8"));
    for (const key of [
      ...Object.values(WIZARD_STEP_LABELS),
      ...Object.values(PROVIDER_STATE_LABELS),
      "local_providers.wizard.label_too_long",
      "local_providers.wizard.pick_provider",
    ]) {
      assert.ok(catalog[key], `${locale}: missing ${key}`);
    }
  }
});
