import assert from "node:assert/strict";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { resolvePick, withSavedPicks } from "../src/saved-picks.ts";
import type { ServerProvider } from "../src/t3.ts";
import type { ModelChoice, ThreadsApi, TurnsApi } from "../src/types.ts";

const select = (id: string, ...choices: string[]) => ({ id, label: id, type: "select", options: choices.map((choice) => ({ id: choice, label: choice })) });
const model = (slug: string, ...optionDescriptors: object[]) => ({ slug, name: slug, capabilities: { optionDescriptors } });
const models = [
  model("opus", select("effort", "low", "xhigh", "ultrathink"), select("contextWindow", "200k", "1m"), { id: "ultracode", label: "Ultracode", type: "boolean" }),
  model("always-long"),
  model("kept[1m]"),
  model("old", select("effort", "low", "ultracode")),
] as unknown as ServerProvider["models"];
const pick = (name: string, options?: ModelChoice["options"]): ModelChoice => ({ account: "claude", model: name, ...(options ? { options } : {}) });

test("[1m] becomes the model with T3's long context option", () => {
  assert.deepEqual(resolvePick(models, pick("opus[1m]", { effort: "low" })), pick("opus", { effort: "low", contextWindow: "1m" }));
  assert.deepEqual(resolvePick(models, pick("always-long[1m]")), pick("always-long"));
  for (const same of ["opus", "kept[1m]", "unknown[1m]", "unknown"]) assert.deepEqual(resolvePick(models, pick(same)), pick(same));
});

test("ultracode becomes T3's switch, and stays where it is an effort", () => {
  assert.deepEqual(resolvePick(models, pick("opus", { effort: "ultracode" })), pick("opus", { effort: "xhigh", ultracode: true }));
  assert.deepEqual(resolvePick(models, pick("old", { effort: "ultracode" })), pick("old", { effort: "ultracode" }));
  assert.deepEqual(resolvePick(models, pick("opus", { effort: "ultrathink" })), pick("opus", { effort: "ultrathink" }));
});

test("a new chat and a model change both get the resolved pick; a plain pick asks nothing", async () => {
  let reads = 0;
  const seen: ModelChoice[] = [];
  const connection = { call: async () => (reads++, { providers: [{ instanceId: "claude", models }] }) };
  const api = withSavedPicks({ connection } as unknown as Context, {
    threads: { create: async (input: { model: ModelChoice }) => void seen.push(input.model) } as unknown as ThreadsApi,
    turns: { setModel: async (_chat: string, choice: ModelChoice) => void seen.push(choice) } as unknown as TurnsApi,
  });
  await api.threads.create({ id: "c", folder: "/", title: "t", permissionMode: "auto", model: pick("opus[1m]") });
  await api.turns.setModel("c", pick("opus", { effort: "ultracode" }));
  await api.turns.setModel("c", pick("opus"));
  assert.deepEqual(seen, [pick("opus", { contextWindow: "1m" }), pick("opus", { effort: "xhigh", ultracode: true }), pick("opus")]);
  assert.equal(reads, 2);
});
