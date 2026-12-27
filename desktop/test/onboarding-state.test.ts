import fs from "node:fs";
import path from "node:path";
import { transformSync } from "esbuild";
import { describe, expect, it } from "vitest";
import type { RuntimeStatus } from "../src/main/container-runtime";
import { STARTUP_STEPS } from "../src/main/step-timing";
import { computeOnboardingState, type Inputs } from "../src/main/supervisor";
import en from "../src/renderer/locales/en.json";

const RUNTIME_OK: RuntimeStatus = { macos: "26.1.0", macosOk: true, path: "/Applications/Skynet.app/Contents/Resources/container/bin/container", running: true, error: null };

function state(over: Partial<Inputs>) {
  return computeOnboardingState({
    runtime: RUNTIME_OK,
    ...over,
  });
}

describe("computeOnboardingState", () => {
  it("checks the container runtime first", () => {
    expect(state({ runtime: { ...RUNTIME_OK, macos: "14.6.1", macosOk: false, path: null, running: false } }).kind).toBe("macos_too_old");
    expect(state({ runtime: { ...RUNTIME_OK, path: null, running: false } }).kind).toBe("runtime_stopped");
    expect(state({ runtime: { ...RUNTIME_OK, running: false, error: "kernel download failed" } }).kind).toBe("runtime_stopped");
  });

  it("starts when the container runtime runs", () => {
    expect(state({}).kind).toBe("starting");
  });

  it("starts on Windows, which has no container runtime", () => {
    expect(state({ runtime: null }).kind).toBe("starting");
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

describe("system name in the setup text", () => {
  const renderer = path.join(__dirname, "..", "src", "renderer");
  const source = fs.readFileSync(path.join(renderer, "onboarding.ts"), "utf8");
  const body = /\nfunction systemWords\([\s\S]*?\n}\n/.exec(source)?.[0] ?? "";
  const systemWords = new Function(`${transformSync(body, { loader: "ts" }).code}; return systemWords;`)() as (platform: string) => Record<string, string>;
  const text = (key: keyof typeof en, platform: string) => en[key].replace(/\{(\w+)\}/g, (_, name: string) => systemWords(platform)[name]);

  it("names the Mac on macOS", () => {
    expect(text("welcome.for_system", "MacIntel")).toBe("for Mac");
    expect(text("checking.title", "MacIntel")).toBe("Checking this Mac");
    expect(text("offline.body", "MacIntel")).toMatch(/^This Mac cannot reach skynetml\.com\./);
  });

  it("names Windows and the PC on Windows", () => {
    expect(text("welcome.for_system", "Win32")).toBe("for Windows");
    expect(text("checking.title", "Win32")).toBe("Checking this PC");
    expect(text("offline.body", "Win32")).toMatch(/^This PC cannot reach skynetml\.com\./);
  });

  it("has a sandbox step on the Mac and not on Windows", () => {
    const steps = /\nfunction startupSteps\([\s\S]*?\n}\n/.exec(source)?.[0] ?? "";
    const startupSteps = new Function("STARTUP_STEPS", `${transformSync(steps, { loader: "ts" }).code}; return startupSteps;`)(STARTUP_STEPS) as (platform: string) => string[];
    expect(startupSteps("MacIntel")).toEqual([...STARTUP_STEPS]);
    expect(startupSteps("Win32")).toEqual(STARTUP_STEPS.filter((name) => name !== "sandbox"));
  });

  it("gives the welcome title a label with the system name", () => {
    const line = /^\(document\.getElementById\("welcome-title"\).*$/m.exec(source)?.[0] ?? "";
    const labels: string[][] = [];
    const page = { getElementById: () => ({ setAttribute: (...label: string[]) => labels.push(label) }) };
    new Function("document", "t", transformSync(line, { loader: "ts" }).code)(page, (key: keyof typeof en) => text(key, "Win32"));
    expect(labels).toEqual([["aria-label", "Skynet for Windows"]]);
  });

  it("has no fixed system name in the page", () => {
    expect(fs.readFileSync(path.join(renderer, "index.html"), "utf8")).not.toMatch(/for Mac/);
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

  it("shows the no-connection page in place of sign-in when hosted does not answer", () => {
    const showsOffline = (state: S, emailOffline = false) =>
      (new Function("emailOffline", `${transformSync(fn("showsOffline"), { loader: "ts" }).code}; return showsOffline;`)(emailOffline) as (s: S) => boolean)(state);
    expect(showsOffline({ kind: "sign_in", signIn: "unreachable" })).toBe(true);
    expect(showsOffline(welcome)).toBe(false);
    expect(showsOffline(waiting)).toBe(false);
    expect(showsOffline({ kind: "sign_in", signIn: "failed" })).toBe(false);
    expect(showsOffline({ kind: "ready" })).toBe(false);
    expect(showsOffline(welcome, true)).toBe(true);
    expect(showsOffline({ kind: "ready" }, true)).toBe(false);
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

describe("a sign-in call that throws", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "src", "main", "index.ts"), "utf8");
  const functions = ["signIn", "handleAppLink"].map((name) => new RegExp(`\\nasync function ${name}\\([\\s\\S]*?\\n}\\n`).exec(source)?.[0] ?? "").join("");
  const waiting = { kind: "sign_in", signIn: "waiting" };

  it.each([
    ["signIn", undefined],
    ["handleAppLink", { kind: "callback", code: "c", state: "s" }],
  ])("shows the normal message, and the system error only in the log (%s)", async (name, argument) => {
    const states: object[] = [];
    const logged: string[] = [];
    const down = () => Promise.reject(new Error("connect ECONNREFUSED 127.0.0.1"));
    const run = new Function(
      "state", "hostedLink", "log", "setState", "stopReconnect",
      `let linkEpoch = 0, finishingSignIn = false, signInUrl = "https://skynetml.com/link?state=s";
      ${transformSync(functions, { loader: "ts" }).code}; return ${name};`,
    )(waiting, { start: down, finish: down }, (line: string) => logged.push(line), (next: object) => states.push(next), () => {}) as (argument: unknown) => Promise<void>;
    await run(argument);
    expect(states).toEqual([{ kind: "sign_in", signIn: "failed", error: undefined }]);
    expect(logged.join()).toContain("ECONNREFUSED");
  });
});

describe("a browser that does not open", () => {
  const source = fs.readFileSync(path.join(__dirname, "..", "src", "main", "index.ts"), "utf8");
  const body = /\nasync function openSignInPage\([\s\S]*?\n}\n/.exec(source)?.[0] ?? "";

  it("shows the normal sign-in message, and the system error only in the log", async () => {
    const states: { signIn?: string; error?: string }[] = [];
    const logged: string[] = [];
    const open = new Function(
      "signInUrl", "shell", "log", "state", "setState",
      `${transformSync(body, { loader: "ts" }).code}; return openSignInPage;`,
    )(
      "https://skynetml.com/link",
      { openExternal: () => Promise.reject(new Error("Failed to open: 0x483")) },
      (line: string) => logged.push(line),
      { kind: "sign_in", signIn: "waiting" },
      (next: object) => states.push(next),
    ) as () => Promise<void>;
    await open();
    expect(states).toEqual([{ kind: "sign_in", signIn: "failed", error: undefined }]);
    expect(logged.join()).toContain("0x483");
  });
});
