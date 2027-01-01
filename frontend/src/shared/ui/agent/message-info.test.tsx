/*
 * node --test cannot load .tsx, so this runs through jiti (message-info.render.test.ts
 * spawns it inside `npm run test:unit`). To run it by hand from frontend/:
 * JITI_JSX=1 JITI_ALIAS="{\"@/\":\"$PWD/src/\"}" npx jiti <this file>
 */
import assert from "node:assert/strict";
import { after, it } from "node:test";
import * as React from "react";
import { JSDOM } from "jsdom";
import type { TurnAccount } from "./types";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "https://example.test/",
  pretendToBeVisual: true,
});
// The classic JSX transform the test loader applies reads a global React.
Object.assign(globalThis, {
  React,
  window: dom.window,
  document: dom.window.document,
  HTMLElement: dom.window.HTMLElement,
  Element: dom.window.Element,
  Node: dom.window.Node,
  Event: dom.window.Event,
  CustomEvent: dom.window.CustomEvent,
  getComputedStyle: dom.window.getComputedStyle.bind(dom.window),
  requestAnimationFrame: dom.window.requestAnimationFrame.bind(dom.window),
  cancelAnimationFrame: dom.window.cancelAnimationFrame.bind(dom.window),
  ResizeObserver: class {
    observe() {}
    unobserve() {}
    disconnect() {}
  },
  IS_REACT_ACT_ENVIRONMENT: true,
});
dom.window.matchMedia = (query: string) =>
  ({ matches: false, media: query, addEventListener() {}, removeEventListener() {} }) as never;
// The provider-logo styles read these from the global scope when they load.
Object.assign(globalThis, {
  matchMedia: dom.window.matchMedia,
  customElements: dom.window.customElements,
});
after(() => dom.window.close());
const { createRoot } = await import("react-dom/client");
const { MessageActions } = await import("./message-actions");
const { ChatTranscript } = await import("./chat-transcript");
const { parseTurnStats } = await import("./turn-stats");
const { msg } = await import("@/shared/lib/messages");

const usage = {
  input_tokens: 1200,
  cached_input_tokens: 800,
  output_tokens: 300,
  reasoning_tokens: 120,
  duration_ms: 12_000,
  ttft_ms: 2_000,
  cost_partial: false,
};

/** Open the info card from the keyboard and read its rows, in order. */
async function rowsOf(
  model: string | undefined,
  stats: Record<string, unknown> | undefined,
  servedModel?: string,
  cliText?: (account: TurnAccount) => string | null,
): Promise<Array<[string, string]> | null> {
  const container = document.createElement("div");
  document.body.append(container);
  const root = createRoot(container);
  const actions = (
    <MessageActions
      text="Hello"
      model={model}
      servedModel={servedModel}
      stats={parseTurnStats(stats)}
    />
  );
  await React.act(async () =>
    root.render(
      cliText ? (
        <ChatTranscript
          messages={[{ role: "assistant", content: "Hello", model, stats: parseTurnStats(stats) }]}
          streaming={false}
          editAndResend={() => {}}
          cliAccountText={cliText}
        />
      ) : (
        actions
      ),
    ),
  );
  try {
    const button = container.querySelector<HTMLElement>(
      `button[aria-label="${msg("shared.agent.info.label")}"]`,
    );
    if (!button) return null;
    await React.act(async () => button.focus());
    const card = document.querySelector("[data-radix-popper-content-wrapper]")!;
    // Radix repeats the content for screen readers, so read the first list only.
    const list = card.querySelector("dl")!;
    const values = [...list.querySelectorAll("dd")].map((dd) => dd.textContent ?? "");
    return [...list.querySelectorAll("dt")].map((dt, i) => [dt.textContent ?? "", values[i]!]);
  } finally {
    await React.act(async () => root.unmount());
    container.remove();
  }
}

const labels = (rows: Array<[string, string]> | null) => rows!.map(([label]) => label);
const value = (rows: Array<[string, string]> | null, label: string) =>
  rows!.find(([l]) => l === label)?.[1];

/** The row labels, read when a test runs. */
function names() {
  const UNKNOWN = msg("localUsage.valueUnknown");
  const MODEL = msg("shared.agent.info.model");
  const ACCOUNT = msg("localUsage.account");
  const PLAN = msg("localUsage.plan");
  const COST = msg("shared.agent.info.cost");
  const COMMON = [
    MODEL,
    ACCOUNT,
    msg("shared.agent.info.input_tokens"),
    msg("usage_tab.cache.cached"),
    msg("shared.agent.info.output_tokens"),
    msg("shared.agent.info.reasoning_tokens"),
    msg("shared.agent.info.speed"),
    msg("shared.agent.info.first_token"),
    msg("shared.agent.info.total_time"),
    COST,
  ];
  return { UNKNOWN, MODEL, ACCOUNT, PLAN, COST, COMMON };
}

void it("shows the same rows in the same order for credits, an own key and a CLI", async () => {
  const { UNKNOWN, MODEL, ACCOUNT, PLAN, COST, COMMON } = names();
  const managed = await rowsOf("openai/gpt", { ...usage, cents: 3, account: { kind: "managed" } });
  const own = await rowsOf("openai/gpt", {
    ...usage,
    cents: 0,
    own_key_usd: 0.42,
    account: { kind: "own_key", provider: "openai", label: "Work" },
  });
  const cli = await rowsOf("codex-cli/gpt", {
    ...usage,
    cents: 7,
    account: { kind: "cli", provider: "codex-cli", email: "user@example.com", plan: "pro" },
  });
  assert.deepEqual(labels(managed), COMMON);
  assert.deepEqual(labels(own), COMMON);
  // The plan is a fact of a subscription only.
  assert.deepEqual(labels(cli), [MODEL, ACCOUNT, PLAN, ...COMMON.slice(2)]);
  assert.equal(value(managed, ACCOUNT), msg("agent.model_menu.group_credits"));
  assert.equal(value(managed, COST), "$0.03");
  assert.equal(value(managed, msg("usage_tab.cache.cached")), "800");
  assert.equal(value(managed, msg("shared.agent.info.reasoning_tokens")), "120");
  assert.equal(value(own, ACCOUNT), "OpenAI · Work");
  assert.equal(value(own, COST), "$0.42");
  assert.equal(value(cli, ACCOUNT), "user@example.com");
  assert.equal(value(cli, PLAN), "pro");
  for (const rows of [managed, own, cli])
    assert.ok(
      rows!.every(([, shown]) => shown !== UNKNOWN),
      JSON.stringify(rows),
    );
});

void it("says Unknown for each value that nobody reported, and never a part of the cost", async () => {
  const { UNKNOWN, MODEL, ACCOUNT, PLAN, COMMON } = names();
  const own = await rowsOf("openai/gpt", {
    cents: 0,
    own_key_usd: 0.42,
    cost_partial: true,
    account: { kind: "own_key", provider: "openrouter" },
  });
  assert.deepEqual(labels(own), COMMON);
  assert.equal(value(own, ACCOUNT), "OpenRouter");
  assert.ok(
    own!.slice(2).every(([, shown]) => shown === UNKNOWN),
    JSON.stringify(own),
  );

  const cli = await rowsOf("codex-cli/gpt", {
    cost_partial: true,
    account: { kind: "cli", provider: "codex-cli" },
  });
  assert.deepEqual(labels(cli), [MODEL, ACCOUNT, PLAN, ...COMMON.slice(2)]);
  assert.ok(
    cli!.slice(1).every(([, shown]) => shown === UNKNOWN),
    JSON.stringify(cli),
  );
});

void it("keeps every row of a message from before these facts were stored", async () => {
  const { UNKNOWN, ACCOUNT, PLAN, COST, COMMON } = names();
  const old = await rowsOf("openai/gpt", { input_tokens: 10, output_tokens: 5, cents: 2 });
  assert.deepEqual(labels(old), COMMON);
  assert.equal(value(old, ACCOUNT), UNKNOWN);
  assert.equal(value(old, COST), "$0.02");
  // Its model names the CLI, so the row for the plan stays.
  assert.ok(labels(await rowsOf("claude-code/opus", undefined)).includes(PLAN));
  assert.equal(await rowsOf(undefined, undefined), null);
});

void it("shows a reader who does not pay no account, plan or cost row", async () => {
  const { ACCOUNT, COST, COMMON } = names();
  const shared = labels(await rowsOf("codex-cli/gpt", { ...usage, private: true }));
  assert.deepEqual(
    shared,
    COMMON.filter((label) => label !== ACCOUNT && label !== COST),
  );
});

void it("names the model that Auto picked, or says it is unknown", async () => {
  const { UNKNOWN } = names();
  const routed = msg("shared.agent.info.routed_to");
  const stats = { ...usage, cents: 3, account: { kind: "managed" } };
  const auto = "openrouter/openrouter/auto";
  assert.equal(value(await rowsOf(auto, stats, "openai/gpt"), routed), "openai/gpt");
  assert.equal(value(await rowsOf(auto, stats), routed), UNKNOWN);
});

void it("asks this computer for the account that a stored turn names by its id", async () => {
  const { ACCOUNT, UNKNOWN } = names();
  const account = { kind: "cli", provider: "codex-cli", id: "a1", plan: "pro" };
  const shown = await rowsOf("codex-cli/gpt", { ...usage, account }, undefined, (used) =>
    used.provider === "codex-cli" && used.id === "a1" ? "now@example.com" : null,
  );
  assert.equal(value(shown, ACCOUNT), "now@example.com");
  // Where the accounts are not known, the id itself never shows.
  assert.equal(value(await rowsOf("codex-cli/gpt", { ...usage, account }), ACCOUNT), UNKNOWN);
});

void it("a CLI message names the CLI and the model, never the raw agent id", async () => {
  const { MODEL } = names();
  const codex = await rowsOf("codex-cli/gpt", usage);
  assert.match(value(codex, MODEL) ?? "", /Codex · .*gpt$/);
  const droid = value(await rowsOf("acp:factory-droid/glm", usage), MODEL) ?? "";
  assert.match(droid, /Factory Droid · .*glm$/);
  assert.doesNotMatch(droid, /acp:/);
});
