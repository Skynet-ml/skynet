import fs from "node:fs";
import path from "node:path";
import { transformSync } from "esbuild";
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
    ...over,
  };
}

const MISSING = { path: null, version: null, versionOk: false };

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

  it("does not gate on the CLI version", () => {
    expect(state({ clis: [cli("codex", { version: "0.157.0", versionOk: false })] }).kind).toBe("starting");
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

// The renderer touches the DOM when it loads, so the test takes the pure
// trigger functions out of its source and runs them alone.
describe("setup to welcome transition trigger", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "src", "renderer", "onboarding.ts"), "utf8");
  const fn = (name: string) => {
    const match = new RegExp(`\\nfunction ${name}\\([\\s\\S]*?\\n}\\n`).exec(source);
    if (!match) throw new Error(`onboarding.ts has no function ${name}`);
    return match[0];
  };
  const code = transformSync(["showsWelcome", "holdsTimeline", "movesToWelcome"].map(fn).join(""), { loader: "ts" }).code;
  type S = { kind: string; signIn?: string; timeline?: object };
  const load = (welcomeDone: boolean) =>
    new Function("welcomeDone", `${code}; return { holdsTimeline, movesToWelcome };`)(welcomeDone) as {
      holdsTimeline: (prev: S | null, next: S) => boolean;
      movesToWelcome: (prev: S | null, next: S, wasOnSignInScreen: boolean) => boolean;
    };
  const { holdsTimeline, movesToWelcome } = load(false);
  const starting: S = { kind: "starting", timeline: {} };
  const waiting: S = { kind: "sign_in", signIn: "waiting" };
  const welcome: S = { kind: "sign_in", signIn: "signed_out" };

  it("animates the move from the setup view to the welcome step", () => {
    expect(movesToWelcome(starting, welcome, false)).toBe(true);
    expect(movesToWelcome(waiting, welcome, false)).toBe(true);
  });

  it("keeps the timeline up through the first hosted check", () => {
    expect(holdsTimeline(starting, waiting)).toBe(true);
    expect(holdsTimeline({ kind: "starting" }, waiting)).toBe(false);
    expect(holdsTimeline(starting, { kind: "ready" })).toBe(false);
    expect(holdsTimeline(starting, { kind: "error" })).toBe(false);
    expect(holdsTimeline(waiting, waiting)).toBe(false);
  });

  it("keeps every other state change as it was", () => {
    expect(movesToWelcome(null, welcome, false)).toBe(false);
    expect(movesToWelcome(starting, { kind: "error" }, false)).toBe(false);
    expect(movesToWelcome(waiting, { kind: "ready" }, false)).toBe(false);
    expect(movesToWelcome(waiting, { kind: "sign_in", signIn: "unreachable" }, false)).toBe(false);
    expect(movesToWelcome(welcome, welcome, true)).toBe(false);
    expect(load(true).movesToWelcome(starting, welcome, false)).toBe(false);
  });
});
