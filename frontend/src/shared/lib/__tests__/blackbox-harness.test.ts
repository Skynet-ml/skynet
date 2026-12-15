import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";

const stubs: Record<string, string> = {
  "@/shared/lib/messages": "export const msg = (key) => `msg:${key}`;",
};

registerHooks({
  resolve(specifier, context, nextResolve) {
    const source = stubs[specifier];
    if (source !== undefined) {
      return { shortCircuit: true, url: `data:text/javascript,${encodeURIComponent(source)}` };
    }
    return nextResolve(specifier, context);
  },
});

const {
  BLACKBOX_HARNESSES,
  DEFAULT_HARNESS,
  effortHarness,
  harnessEfforts,
  harnessLabel,
  keepHarnessEffort,
  showsDefaultHarness,
} = await import("../blackbox-harness.ts");

const REPO = new URL("../../../../../", import.meta.url);
const read = (path: string) => readFileSync(new URL(path, REPO), "utf8");
const HARNESS_DIR = "backend/core/service_gateway/optimization/blackbox/harnesses/";

// The quoted words of the tuple or dict a module assigns to `name`; dict keys only.
function backendLevels(source: string, name: string): string[] | null {
  const start = source.search(new RegExp(`^${name} = [({]`, "m"));
  if (start < 0) return null;
  const rest = source.slice(start);
  const block = rest.slice(0, rest.search(/[)}]/) + 1);
  const keys = [...block.matchAll(/"(\w+)":/g)].map((m) => m[1]!);
  return keys.length ? keys : [...block.matchAll(/"(\w+)"/g)].map((m) => m[1]!);
}

test("the picker offers every harness the backend accepts, in its order, minus custom and the subscription one", () => {
  const models = read("backend/core/models/blackbox.py");
  const ids = Object.fromEntries(
    [...models.matchAll(/^(BLACKBOX_HARNESS_\w+) = "(\w+)"$/gm)].map((m) => [m[1], m[2]]),
  );
  const tuple = models.slice(models.indexOf("BLACKBOX_HARNESSES = ("));
  const order = [...tuple.slice(0, tuple.indexOf(")")).matchAll(/(BLACKBOX_HARNESS_\w+)/g)].map(
    (m) => ids[m[1]!],
  );
  assert.deepEqual(
    BLACKBOX_HARNESSES,
    order.filter((id) => id !== "custom" && id !== "antigravity_cli"),
  );
});

test("Pi is the default harness: the picker offers it first, with Pi's effort levels", () => {
  assert.equal(DEFAULT_HARNESS, "pi");
  assert.equal(BLACKBOX_HARNESSES[0], DEFAULT_HARNESS);
  assert.deepEqual(harnessEfforts(DEFAULT_HARNESS), [
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
  ]);
});

// The UI shows DEFAULT_HARNESS where the server default runs, so the two must
// agree. This fails until SKY-1090 makes Pi the backend default: that keeps
// this PR from merging before it.
test("the UI default harness is the backend's BlackboxProposer default", () => {
  const models = read("backend/core/models/blackbox.py");
  const proposer = models.slice(models.indexOf("class BlackboxProposer("));
  const constant = proposer.match(/^ {4}harness: str = (BLACKBOX_HARNESS_\w+)$/m)?.[1];
  const id = models.match(new RegExp(`^${constant} = "(\\w+)"$`, "m"))?.[1];
  assert.equal(id, DEFAULT_HARNESS);
});

test("the default harness shows only when no host CLI or repository command replaces it", () => {
  const unset = { max_candidates_per_iter: 3, ralph: true };
  const command = ["bash", "propose.sh"];
  assert.equal(showsDefaultHarness(unset, null), true);
  assert.equal(showsDefaultHarness(unset, []), true);
  // A repository command hides the default label under every engine. The
  // backend accepts the command only for AutoResearch today.
  assert.equal(showsDefaultHarness(unset, command), false);
  assert.equal(showsDefaultHarness({ ...unset, host_cli: "codex" }, null), false);
});

test("every harness has a label in the base and English catalogs", () => {
  for (const locale of ["he", "en"]) {
    const catalog = JSON.parse(read(`i18n/locales/ui/${locale}.json`));
    for (const harness of [...BLACKBOX_HARNESSES, "custom", "antigravity_cli", "claude_code"]) {
      const label = catalog[`submit.blackbox.start.harness.${harness}`];
      assert.ok(typeof label === "string" && label.trim(), `${locale}: ${harness}`);
    }
  }
});

test("a stored run's retired harness shows its raw id; a known one shows its label", () => {
  assert.equal(harnessLabel("retired_agent"), "retired_agent");
  assert.equal(harnessLabel("claude_code"), "msg:submit.blackbox.start.harness.claude_code");
  assert.equal(harnessLabel("antigravity_cli"), "msg:submit.blackbox.start.harness.antigravity_cli");
  assert.equal(harnessLabel("hermes"), "msg:submit.blackbox.start.harness.hermes");
  assert.equal(harnessLabel("custom"), "msg:submit.blackbox.start.harness.custom");
});

test("each harness offers exactly the effort levels its backend module declares", () => {
  const pi = read(`${HARNESS_DIR}pi.py`);
  for (const harness of BLACKBOX_HARNESSES) {
    const source = read(`${HARNESS_DIR}${harness}.py`);
    const declared = source.match(/supported_efforts=(?:tuple\()?(\w+)/)?.[1];
    const expected = declared
      ? (backendLevels(source, declared) ?? backendLevels(pi, declared))
      : null;
    if (declared) assert.notEqual(expected, null, `${harness}: cannot read ${declared}`);
    assert.deepEqual(harnessEfforts(harness), expected, harness);
  }
});

test("a harness change drops only an effort the new harness refuses", () => {
  const max = { name: "m", extra: { reasoning_effort: "max" } };
  assert.deepEqual(keepHarnessEffort(max, "opencode_v2"), { name: "m", extra: undefined });
  assert.equal(keepHarnessEffort(max, "codex"), max);
  // OpenCode declares no levels, so the backend takes every one.
  assert.equal(keepHarnessEffort(max, "opencode"), max);
  // Claude Code takes no level, so a Claude subscription run keeps its default.
  assert.deepEqual(keepHarnessEffort(max, "claude_code"), { name: "m", extra: undefined });
  const withKey = { name: "m", extra: { reasoning_effort: "none", economy_mode: true } };
  assert.deepEqual(keepHarnessEffort(withKey, "antigravity_sdk"), {
    name: "m",
    extra: { economy_mode: true },
  });
});

test("only a native engine's harness without a host CLI limits the effort", () => {
  const v2 = { harness: "opencode_v2" as const };
  assert.equal(effortHarness(v2, true), "opencode_v2");
  assert.equal(effortHarness({ ...v2, host_cli: "codex" }, true), null);
  assert.equal(effortHarness({ ...v2, host_cli: null }, true), "opencode_v2");
  assert.equal(effortHarness(v2, false), null);
});

test("leaving a host CLI or returning to a native engine trims a refused effort", () => {
  const max = { name: "m", extra: { reasoning_effort: "max" } };
  const fit = (
    proposer: { harness: "opencode_v2"; host_cli?: "codex" | null },
    native: boolean,
  ) => {
    const harness = effortHarness(proposer, native);
    return harness ? keepHarnessEffort(max, harness) : max;
  };
  assert.equal(fit({ harness: "opencode_v2", host_cli: "codex" }, true), max);
  assert.deepEqual(fit({ harness: "opencode_v2", host_cli: null }, true), {
    name: "m",
    extra: undefined,
  });
  assert.equal(fit({ harness: "opencode_v2" }, false), max);
  assert.deepEqual(fit({ harness: "opencode_v2" }, true), { name: "m", extra: undefined });
});
