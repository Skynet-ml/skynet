import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

const unifiedRunUrl = new URL("../../../shared/types/unified-run.ts", import.meta.url).href;
const chatModeUrl = new URL("../../../shared/lib/chat-mode.ts", import.meta.url).href;
const messagesStub = `data:text/javascript,${encodeURIComponent("export const msg = (k) => k;")}`;

// prefs.ts imports unified-run and chat-mode through the "@/" alias, which node cannot resolve alone.
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/shared/types/unified-run") return { shortCircuit: true, url: unifiedRunUrl };
    if (specifier === "@/shared/lib/chat-mode") return { shortCircuit: true, url: chatModeUrl };
    if (specifier === "@/shared/lib/messages") return { shortCircuit: true, url: messagesStub };
    return nextResolve(specifier, context);
  },
});

const {
  DEFAULT_PREFS,
  PREF_KEYS,
  composerSeed,
  parseAgentPreferencePatch,
  readPref,
  rememberComposerPick,
} = await import("./prefs.ts");

test("parseAgentPreferencePatch accepts the validated agent response envelope", () => {
  assert.deepEqual(
    parseAgentPreferencePatch({
      updates: {
        wizard_split_mode: "manual",
        agent_trust_mode: "yolo",
      },
    }),
    {
      wizardSplitMode: "manual",
    },
  );
});

test("parseAgentPreferencePatch handles nested JSON and ignores invalid fields", () => {
  assert.deepEqual(
    parseAgentPreferencePatch(
      JSON.stringify({
        result: {
          updates: {
            wizard_split_mode: "manual",
            wizard_code_assist: "unknown",
            unsupported: true,
          },
        },
      }),
    ),
    { wizardSplitMode: "manual" },
  );
});

test("the retired expand-advanced pref is gone: no key, no default, agent patches drop it", () => {
  assert.equal("expandAdvanced" in PREF_KEYS, false);
  assert.equal("expandAdvanced" in DEFAULT_PREFS, false);
  assert.equal(Object.values(PREF_KEYS).includes("skynet.prefs.expand-advanced"), false);
  assert.deepEqual(parseAgentPreferencePatch({ updates: { expand_advanced: true } }), {});
});

test("readPref falls back to the default outside the browser", () => {
  assert.equal(readPref("agentTrustMode"), "supervised");
});

test("a saved trust mode from before SKY-1293 reads as its new permission mode", () => {
  const store = new Map<string, string>();
  const g = globalThis as { window?: unknown };
  g.window = { localStorage: { getItem: (k: string) => store.get(k) ?? null } };
  try {
    for (const [saved, mode] of [
      ["ask", "supervised"],
      ["auto_safe", "auto"],
      ["yolo", "full_access"],
      ["auto_accept_edits", "auto_accept_edits"],
    ] as const) {
      store.set(PREF_KEYS.agentTrustMode, JSON.stringify(saved));
      assert.equal(readPref("agentTrustMode"), mode, saved);
    }
  } finally {
    delete g.window;
  }
});

test("code mode and the command sandbox are off until the user turns them on, and a damaged value reads as off", () => {
  const store = new Map<string, string>();
  const g = globalThis as { window?: unknown };
  g.window = { localStorage: { getItem: (k: string) => store.get(k) ?? null } };
  try {
    for (const key of ["agentCodeMode", "agentCommandSandbox"] as const) {
      assert.equal(readPref(key), false);
      for (const [saved, on] of [
        ["true", true],
        ["false", false],
        ['"yes"', false],
        ["{", false],
      ] as const) {
        store.set(PREF_KEYS[key], saved);
        assert.equal(readPref(key), on, saved);
      }
    }
  } finally {
    delete g.window;
  }
});

test("new optimizations default to Auto, and the catalog's models", () => {
  assert.equal(readPref("optimizerEngine"), "auto");
  assert.deepEqual(readPref("optimizerTaskModel"), { name: "" });
  assert.deepEqual(readPref("optimizerReflectionModel"), { name: "" });
});

test("a saved DSPy default engine reads as Auto; a repository engine stays", () => {
  const store = new Map<string, string>();
  const g = globalThis as { window?: unknown };
  g.window = {
    localStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
    },
  };
  try {
    store.set(PREF_KEYS.optimizerEngine, JSON.stringify("dspy_gepa"));
    assert.equal(readPref("optimizerEngine"), "auto");
    store.set(PREF_KEYS.optimizerEngine, JSON.stringify("shinka_evolve"));
    assert.equal(readPref("optimizerEngine"), "shinka_evolve");
    store.set(PREF_KEYS.optimizerEngine, JSON.stringify("unknown_engine"));
    assert.equal(readPref("optimizerEngine"), "auto");
  } finally {
    delete g.window;
  }
});

test("only the Mac app starts a conversation on the last sent composer pick", () => {
  const store = new Map<string, string>();
  const g = globalThis as { window?: unknown };
  g.window = {
    localStorage: {
      getItem: (k: string) => store.get(k) ?? null,
      setItem: (k: string, v: string) => store.set(k, v),
    },
  };
  try {
    assert.deepEqual(composerSeed(true), { model: null, effort: null });
    rememberComposerPick(false, "openai/gpt-web", "high");
    assert.equal(store.size, 0);
    rememberComposerPick(true, "openrouter/anthropic/claude-opus-4.7", "high");
    assert.deepEqual(composerSeed(true), {
      model: "openrouter/anthropic/claude-opus-4.7",
      effort: "high",
    });
    assert.deepEqual(composerSeed(false), { model: null, effort: null });
  } finally {
    delete g.window;
  }
});
