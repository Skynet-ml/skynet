import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    const url = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (url && !/\.[a-z]+$/.test(url.pathname))
      return { shortCircuit: true, url: `${url.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { startDrafts } = await import("./composer-drafts.ts");
const { hasNewChatDraft, saveLinkedDraft } = await import("./linked-draft.ts");

function memory() {
  const saved = new Map<string, string>();
  return {
    getItem: (key: string) => saved.get(key) ?? null,
    setItem: (key: string, value: string) => void saved.set(key, value),
    removeItem: (key: string) => void saved.delete(key),
    key: (at: number) => [...saved.keys()][at] ?? null,
    get length() {
      return saved.size;
    },
  };
}

test("the new chat opens with the linked text, and no part of it counts as the user's", () => {
  const storage = memory();
  assert.equal(hasNewChatDraft("local", storage), false);
  saveLinkedDraft("local", "/clear all", storage);
  assert.equal(hasNewChatDraft("local", storage), true);
  assert.equal(hasNewChatDraft("other", storage), false);
  const view = { owner: "local", conversationId: null, sessionKey: "k", blank: true, setup: false };
  const state = startDrafts(view, storage);
  assert.deepEqual(state.drafts[state.shown], {
    text: "/clear all",
    modelTags: [],
    modelParts: [[0, 10]],
  });
});
