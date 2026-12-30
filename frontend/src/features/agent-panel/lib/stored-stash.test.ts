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

const { MAX_STASHED, parseStash, removeStashed, stashDraft } = await import("./stored-stash.ts");

function memory(setItem?: () => void) {
  const map = new Map<string, string>();
  return {
    get length() {
      return map.size;
    },
    key: (i: number) => [...map.keys()][i] ?? null,
    getItem: (key: string) => map.get(key) ?? null,
    setItem: setItem ?? ((key: string, value: string) => void map.set(key, value)),
    removeItem: (key: string) => void map.delete(key),
  };
}
const draft = (text: string) => ({ text, tags: [], parts: [] });

test("drafts come back newest first with their tags, and a removed one is gone", () => {
  const storage = memory();
  const tags = [{ value: "m", label: "opus", at: [[0, 5]] as Array<[number, number]> }];
  assert.equal(stashDraft(storage, "k", { ...draft("@opus hi"), tags }), "saved");
  assert.equal(stashDraft(storage, "k", draft("two")), "saved");
  const [two, one] = parseStash(storage.getItem("k"));
  assert.equal(two!.text, "two");
  assert.equal(one!.text, "@opus hi");
  assert.deepEqual(one!.tags, tags);
  removeStashed(storage, "k", two!.id);
  assert.deepEqual(parseStash(storage.getItem("k")).map((e) => e.text), ["@opus hi"]);
  removeStashed(storage, "k", one!.id);
  assert.equal(storage.getItem("k"), null);
});

test("a full stash or storage takes no draft and drops none", () => {
  const storage = memory();
  for (let i = 0; i < MAX_STASHED; i += 1) stashDraft(storage, "k", draft(`${i}`));
  assert.equal(stashDraft(storage, "k", draft("more")), "full");
  assert.equal(parseStash(storage.getItem("k")).length, MAX_STASHED);
  const broken = memory(() => {
    throw new Error("quota");
  });
  assert.equal(stashDraft(broken, "k", draft("x")), "failed");
  assert.equal(stashDraft(null, "k", draft("x")), "failed");
});

test("broken records are left out", () => {
  assert.deepEqual(parseStash("{"), []);
  assert.deepEqual(parseStash('[null,{"id":1,"text":"a"},{"id":"a"}]'), []);
});
