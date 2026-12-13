import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import type { CliStatus } from "../src/main/cli-detect";
import type { RuntimeStatus } from "../src/main/container-runtime";
import { STARTUP_STEPS } from "../src/main/step-timing";
import { computeOnboardingState, type Inputs } from "../src/main/supervisor";
import en from "../src/renderer/locales/en.json";
import he from "../src/renderer/locales/he.json";

const NOW = new Date("2026-10-21T12:00:00Z");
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
    limits: {},
    now: NOW,
    acceptedRateCap: false,
    ...over,
  });
}

describe("computeOnboardingState", () => {
  it("checks the container runtime first", () => {
    expect(state({ runtime: { ...RUNTIME_OK, macos: "14.6.1", macosOk: false, path: null, running: false }, clis: [] }).kind).toBe("macos_too_old");
    expect(state({ runtime: { ...RUNTIME_OK, path: null, running: false }, clis: [] }).kind).toBe("runtime_stopped");
    expect(state({ runtime: { ...RUNTIME_OK, running: false, error: "kernel download failed" } }).kind).toBe("runtime_stopped");
  });

  it("asks for a CLI when none is installed", () => {
    expect(state({ clis: [cli("claude", MISSING), cli("codex", MISSING)] }).kind).toBe("no_cli");
  });

  it("asks for an upgrade when every installed CLI is too old", () => {
    const s = state({ clis: [cli("codex", { version: "0.157.0", versionOk: false, loggedIn: null }), cli("claude", MISSING)] });
    expect(s.kind).toBe("cli_too_old");
  });

  it("does not block on a too-old CLI when another one works", () => {
    const s = state({ clis: [cli("codex", { versionOk: false, loggedIn: null }), cli("claude")] });
    expect(s.kind).toBe("starting");
  });

  it("asks for sign-in when no current CLI is signed in", () => {
    expect(state({ clis: [cli("claude", { loggedIn: false }), cli("codex", { loggedIn: false })] }).kind).toBe("not_logged_in");
  });

  it("treats an unreadable login check as signed out", () => {
    expect(state({ clis: [cli("claude", { loggedIn: false }), cli("codex", { loggedIn: null })] }).kind).toBe("not_logged_in");
    expect(state({ clis: [cli("claude", { loggedIn: null }), cli("codex", { loggedIn: true })] }).kind).toBe("starting");
  });

  it("reports the earliest reset when every usable CLI is capped", () => {
    const s = state({
      clis: [cli("claude"), cli("codex")],
      limits: {
        claude: { reset_at: "2026-10-21T18:00:00Z", message: "Claude 5-hour limit" },
        codex: { reset_at: "2026-10-21T15:00:00Z", message: "Codex weekly limit" },
      },
    });
    expect(s).toMatchObject({ kind: "rate_capped", resetAt: "2026-10-21T15:00:00Z", limitMessage: "Codex weekly limit" });
  });

  it("ignores a cap whose reset time has passed or is invalid", () => {
    expect(state({ limits: { claude: { reset_at: "2026-10-21T11:00:00Z", message: "" } } }).kind).toBe("starting");
    expect(state({ limits: { claude: { reset_at: "soon", message: "" } } }).kind).toBe("starting");
  });

  it("starts when one CLI is capped and another is free", () => {
    const s = state({ clis: [cli("claude"), cli("codex")], limits: { claude: { reset_at: "2026-10-22T00:00:00Z", message: "" } } });
    expect(s.kind).toBe("starting");
  });

  it("starts after the user continues past the cap", () => {
    const limits = { claude: { reset_at: "2026-10-22T00:00:00Z", message: "" } };
    expect(state({ limits }).kind).toBe("rate_capped");
    expect(state({ limits, acceptedRateCap: true }).kind).toBe("starting");
  });
});

describe("onboarding locale keys", () => {
  const renderer = path.join(__dirname, "..", "src", "renderer");
  const source = fs.readFileSync(path.join(renderer, "onboarding.ts"), "utf8");
  const html = fs.readFileSync(path.join(renderer, "index.html"), "utf8");

  // The welcome and sign-in screens are English in every language.
  const englishOnly = (key: string) => /^(welcome|signin|sign_in)\./.test(key);

  it("has every key the renderer reads, in English and Hebrew", () => {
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
    expect([...used].filter((key) => !englishOnly(key) && !(key in he))).toEqual([]);
  });

  it("has the same keys in both files", () => {
    expect(Object.keys(he).sort()).toEqual(Object.keys(en).filter((key) => !englishOnly(key)).sort());
  });
});
