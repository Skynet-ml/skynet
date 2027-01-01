import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";

import {
  agentProvider,
  groupProviders,
  providerOptions,
  providerState,
  registryMatches,
  resolveWizardNavigation,
  searchOnlyProviders,
  wizardSteps,
  PROVIDER_STATE_LABELS,
  WIZARD_STEP_LABELS,
  type HostCliProvider,
  type RegistryAgent,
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
    install_command: null,
    install_url: null,
    description: null,
    own_plan: true,
    ...over,
  };
}

test("every provider goes from Provider to Sign in, with no label step", () => {
  assert.deepEqual(wizardSteps(), ["provider", "signIn"]);
});

test("navigation holds a missing provider and never blocks going back", () => {
  const pick = "local_providers.wizard.pick_provider" as const;
  assert.deepEqual(resolveWizardNavigation(0, 1, 2), { kind: "navigate", step: 1 });
  assert.deepEqual(resolveWizardNavigation(0, 1, 2, { step: 0, error: pick }), {
    kind: "blocked",
    step: 0,
    error: pick,
  });
  assert.deepEqual(resolveWizardNavigation(1, 0, 2, { step: 0, error: pick }), {
    kind: "navigate",
    step: 0,
  });
  assert.deepEqual(resolveWizardNavigation(0, 9, 2, { step: 0, error: null }), {
    kind: "navigate",
    step: 1,
  });
});

test("the state reads install, then ready", () => {
  assert.equal(providerState(provider("kiro", { installed: false })), "install");
  assert.equal(providerState(provider("kiro", { enabled: false })), "ready");
  assert.equal(providerState(provider("kiro")), "ready");
  // Skynet installs an added agent on its first turn, so it never needs an install here.
  assert.equal(providerState(provider("acp:goose", { kind: "acp", installed: false })), "ready");
});

test("the welcome groups keep T3's first-class order and show only found providers next", () => {
  const groups = groupProviders([
    provider("opencode"),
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
    // By name: "copilot" before "Goose".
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

test("the Provider step lists the top six CLIs in their fixed order, installed or not", () => {
  const ids = providerOptions([
    provider("kiro"),
    provider("opencode"),
    provider("acp:goose", { kind: "acp" }),
    provider("pi"),
    provider("codex-cli", { installed: false }),
    provider("muse"),
    provider("fx"),
    provider("antigravity"),
    provider("copilot"),
    provider("claude-code"),
  ]).map((p) => p.id);
  assert.deepEqual(ids, ["claude-code", "codex-cli", "antigravity", "muse", "opencode", "copilot"]);
});

test("the other CLIs with their own plan are search only, matched by name or id", () => {
  const rows = [
    provider("claude-code"),
    provider("kiro", { name: "Kiro" }),
    provider("copilot", { name: "GitHub Copilot" }),
    provider("fx", { name: "fx", own_plan: false }),
    provider("acp:goose", { kind: "acp", name: "Goose" }),
  ];
  assert.deepEqual(
    searchOnlyProviders(rows, "").map((p) => p.id),
    ["kiro"],
  );
  assert.deepEqual(searchOnlyProviders(rows, " kir ").map((p) => p.id), ["kiro"]);
  assert.deepEqual(searchOnlyProviders(rows, "KIRO").map((p) => p.id), ["kiro"]);
  assert.deepEqual(searchOnlyProviders(rows, "claude"), []);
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
});

test("every step and state label is in the base and English catalogs", () => {
  const dir = join(import.meta.dirname, "../../../../../i18n/locales/ui");
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(readFileSync(join(dir, `${locale}.json`), "utf8"));
    for (const key of [
      ...Object.values(WIZARD_STEP_LABELS),
      ...Object.values(PROVIDER_STATE_LABELS),
      "local_providers.wizard.docs_named",
      "local_providers.wizard.pick_provider",
    ]) {
      assert.ok(catalog[key], `${locale}: missing ${key}`);
    }
  }
});

function agent(id: string, name: string): RegistryAgent {
  return {
    id: `acp:${id}`,
    name,
    description: null,
    install_url: null,
    installed: false,
    added: false,
  };
}

test("a registry search keeps the engine's order and leaves out what Skynet hides", () => {
  const listed = [agent("alpha", "Alpha"), agent("beta", "Beta")];
  const found = registryMatches(listed, [{ id: "beta" }, { id: "hidden" }, { id: "alpha" }]);
  assert.deepEqual(
    found.map(({ name }) => name),
    ["Beta", "Alpha"],
  );
});

test("a registry search shows one Grok Build and never Cursor", () => {
  const listed = [agent("cursor", "Grok Build")];
  const names = (...ids: string[]) =>
    registryMatches(
      listed,
      ids.map((id) => ({ id })),
    ).map(({ name }) => name);
  assert.deepEqual(names("grok-build"), ["Grok Build"]);
  assert.deepEqual(names("grok-build", "cursor"), ["Grok Build"]);
});
