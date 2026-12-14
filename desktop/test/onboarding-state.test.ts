import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import type { CliStatus } from "../src/main/cli-detect";
import type { RuntimeStatus } from "../src/main/container-runtime";
import { STARTUP_STEPS } from "../src/main/step-timing";
import { computeOnboardingState, type Inputs } from "../src/main/supervisor";
import en from "../src/renderer/locales/en.json";

const RUNTIME_OK: RuntimeStatus = { macos: "26.1.0", macosOk: true, path: "/Applications/Skynet.app/Contents/Resources/container/bin/container", running: true, error: null };

function cli(id: CliStatus["id"], over: Partial<CliStatus> = {}): CliStatus {
  return {
    id,
    path: `/opt/homebrew/bin/${id}`,
    version: "9.9.9",
    minVersion: "0.0.0",
    versionOk: true,
    loggedIn: true,
    loginCommand: `${id} login`,
    upgradeCommand: `${id} update`,
    ...over,
  };
}

const MISSING = { path: null, version: null, versionOk: false, loggedIn: null };

function state(over: Partial<Inputs>) {
  return computeOnboardingState({
    runtime: RUNTIME_OK,
    clis: [cli("claude"), cli("codex", MISSING)],
    ...over,
  });
}

describe("computeOnboardingState", () => {
  it("checks the container runtime first", () => {
    expect(state({ runtime: { ...RUNTIME_OK, macos: "14.6.1", macosOk: false, path: null, running: false }, clis: [] }).kind).toBe("macos_too_old");
    expect(state({ runtime: { ...RUNTIME_OK, path: null, running: false }, clis: [] }).kind).toBe("runtime_stopped");
    expect(state({ runtime: { ...RUNTIME_OK, running: false, error: "kernel download failed" } }).kind).toBe("runtime_stopped");
  });

  it("starts with no host CLI", () => {
    expect(state({ clis: [cli("claude", MISSING), cli("codex", MISSING)] }).kind).toBe("starting");
    expect(state({ clis: [] }).kind).toBe("starting");
  });

  it("does not gate on CLI version, sign-in or usage limits", () => {
    expect(state({ clis: [cli("codex", { version: "0.157.0", versionOk: false, loggedIn: null })] }).kind).toBe("starting");
    expect(state({ clis: [cli("claude", { loggedIn: false }), cli("codex", { loggedIn: null })] }).kind).toBe("starting");
    expect(state({ limits: { claude: { reset_at: "2026-10-22T00:00:00Z", message: "" } } }).kind).toBe("starting");
  });
});

describe("onboarding locale keys", () => {
  const renderer = path.join(__dirname, "..", "src", "renderer");
  const source = fs.readFileSync(path.join(renderer, "onboarding.ts"), "utf8");
  const html = fs.readFileSync(path.join(renderer, "index.html"), "utf8");

  it("has every key the renderer reads", () => {
    const kinds = [...(/type Kind =([^;]+);/.exec(source)?.[1] ?? "").matchAll(/"([a-z_]+)"/g)].map((m) => m[1]);
    expect(kinds).toContain("runtime_stopped");
    const used = new Set([
      ...[...source.matchAll(/\bt\("([a-z_]+(?:\.[a-z_]+)+)"/g)].map((m) => m[1]),
      ...[...source.matchAll(/"(signin\.error\.[a-z_]+)"/g)].map((m) => m[1]),
      ...[...source.matchAll(/"(check\.[a-z_]+)"/g)].map((m) => m[1]),
      ...[...html.matchAll(/data-i18n="([^"]+)"/g)].map((m) => m[1]),
      ...kinds.map((kind) => `${kind}.title`),
      ...STARTUP_STEPS.map((step) => `step.${step}`),
    ]);
    expect([...used].filter((key) => !(key in en))).toEqual([]);
  });
});
