import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { AgentMessage } from "@/shared/ui/agent/types";

registerHooks({
  resolve(specifier, context, nextResolve) {
    const base = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (base && !/\.[a-z]+$/.test(base.pathname))
      return { shortCircuit: true, url: `${base.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { forkOpening, forkSlice, ownTurnsFrom } = await import("./fork.ts");

const user = (content: string, extra: Partial<AgentMessage> = {}): AgentMessage => ({
  role: "user",
  content,
  ...extra,
});
const agent = (content: string): AgentMessage => ({ role: "assistant", content });

const chat = [user("first"), agent("one"), user("second"), agent("two")];

test("a chat forks after a reply, and only a reply can fork", () => {
  assert.deepEqual(forkSlice(chat, 1), chat.slice(0, 2));
  assert.deepEqual(forkSlice(chat, 3), chat);
  for (const index of [0, 2, 4, -1]) assert.equal(forkSlice(chat, index), null);
});

test("a fork's own turns start after the user messages from its source", () => {
  assert.equal(ownTurnsFrom(chat, 0), 0);
  assert.equal(ownTurnsFrom(chat, 1), 2);
  assert.equal(ownTurnsFrom(chat, 2), 4, "no own turn yet");
  assert.equal(ownTurnsFrom([], 1), 0);
});

test("a fork copies no message ids: they name the source chat's rows", () => {
  const saved = [user("a", { id: 7 }), { ...agent("b"), id: 8 }, user("c", { id: 9 })];
  assert.deepEqual(forkSlice(saved, 1), [user("a"), agent("b")]);
});

test("a fork opens with the server's copy and its ids, or with the slice when it did not load", () => {
  const slice = [user("a"), agent("b")];
  const copy = [user("a", { id: 21 }), { ...agent("b"), id: 22 }];
  assert.equal(forkOpening(slice, copy), copy);
  assert.equal(forkOpening(slice, null), slice);
  assert.equal(forkOpening(slice, undefined), slice);
  assert.equal(forkOpening(slice, []), slice);
});

test("a fork copies no cost, but keeps the compaction summary", () => {
  const paid: AgentMessage[] = [
    {
      role: "user",
      content: "one",
      sideCents: 2,
      compaction: { summary: "s", cents: 3 } as AgentMessage["compaction"],
    },
    { role: "assistant", content: "two", stats: { cents: 4 } as AgentMessage["stats"] },
  ];
  const fork = forkSlice(paid, 1);
  assert.deepEqual(fork, [
    { role: "user", content: "one", compaction: { summary: "s", cents: null } },
    { role: "assistant", content: "two" },
  ]);
  assert.equal(paid[0]?.sideCents, 2);
});
