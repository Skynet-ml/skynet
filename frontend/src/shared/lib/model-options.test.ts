import assert from "node:assert/strict";
import { test } from "node:test";
import type { ModelOption } from "@/shared/types/api";
import { modelHasServiceTier, noteModelOptions, optionValue, turnModelOptions } from "./model-options.ts";

const choice = (id: string) => ({ id, label: id, description: "" });
const TIER: ModelOption = {
  id: "service_tier",
  label: "Speed",
  description: "",
  type: "select",
  choices: [choice("default"), choice("priority")],
  default: null,
};
const THINKING: ModelOption = { id: "thinking", label: "Thinking", description: "", type: "boolean", default: true };

noteModelOptions([
  { value: "codex-cli/a", options: [TIER] },
  { value: "claude-code/b", options: [THINKING] },
  { value: "claude-code/old" },
]);

test("a turn sends only the picks that its model offers", () => {
  const picks = {
    "codex-cli/a": { service_tier: "priority", thinking: false },
    "claude-code/b": { thinking: false },
    "claude-code/old": { thinking: false },
  };
  assert.deepEqual(turnModelOptions("codex-cli/a", picks), { service_tier: "priority" });
  assert.deepEqual(turnModelOptions("claude-code/b", picks), { thinking: false });
  assert.equal(turnModelOptions("claude-code/old", picks), undefined);
  assert.equal(turnModelOptions("openai/x", picks), undefined);
  assert.equal(turnModelOptions(null, picks), undefined);
});

test("a turn with no pick, or with a value that is gone, sends nothing", () => {
  assert.equal(turnModelOptions("codex-cli/a", {}), undefined);
  assert.equal(turnModelOptions("codex-cli/a", { "codex-cli/a": { service_tier: "gone" } }), undefined);
  assert.equal(turnModelOptions("claude-code/b", { "claude-code/b": { thinking: "false" } }), undefined);
});

test("an option shows its pick, else its default", () => {
  assert.equal(optionValue(TIER, { service_tier: "priority" }), "priority");
  assert.equal(optionValue(TIER, { service_tier: "gone" }), null);
  assert.equal(optionValue(THINKING, undefined), true);
  assert.equal(optionValue(THINKING, { thinking: false }), false);
});

test("only a model that lists a service tier has one", () => {
  assert.equal(modelHasServiceTier("codex-cli/a"), true);
  assert.equal(modelHasServiceTier("claude-code/b"), false);
  assert.equal(modelHasServiceTier(null), false);
});
