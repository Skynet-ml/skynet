import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

import type { DraftStorage } from "../../../shared/lib/composer-draft-storage.ts";
import type { ModelTag } from "@/shared/ui/agent/types";
import type { DraftView, DraftsState } from "./composer-drafts.ts";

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

const {
  adoptChat,
  clearOtherOwners,
  dropSlot,
  followView,
  patchDraft,
  saveDrafts,
  startDrafts,
  withText,
} = await import("./composer-drafts.ts");
const { clearStoredDrafts } = await import("../../../shared/lib/composer-draft-storage.ts");
const { attachedFile, joinPastes, splitPastes } =
  await import("../../../shared/ui/agent/pasted-text.ts");
const { putDatasetChip } = await import("./dataset-chip.ts");

function memoryStorage(): DraftStorage & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return {
    map,
    get length() {
      return map.size;
    },
    key: (i) => [...map.keys()][i] ?? null,
    getItem: (key) => map.get(key) ?? null,
    setItem: (key, value) => void map.set(key, value),
    removeItem: (key) => void map.delete(key),
  };
}

const NEW: DraftView = {
  owner: "ann",
  conversationId: null,
  sessionKey: "1",
  blank: true,
  setup: false,
};
const saved = (id: string, sessionKey = id): DraftView => ({
  ...NEW,
  conversationId: id,
  sessionKey,
  blank: false,
});

/** A page: it shows chats, takes text, and saves after each change as the hook does. */
function page(view: DraftView, storage: DraftStorage | null = memoryStorage()) {
  let before: DraftsState | null = null;
  let state = startDrafts(view, storage);
  const save = () => {
    saveDrafts(before, state, storage);
    before = state;
  };
  save();
  return {
    show(next: DraftView) {
      state = followView(state, next, storage);
      save();
    },
    type(text: string, id = state.shown) {
      state = patchDraft(state, id, () => ({ text }));
      save();
    },
    patch(draft: Parameters<Parameters<typeof patchDraft>[2]>[0]) {
      state = patchDraft(state, state.shown, () => draft);
      save();
    },
    drop(slot: string) {
      state = dropSlot(state, slot);
      save();
    },
    adopt(sessionKey: string, id: string) {
      state = adoptChat(state, sessionKey, id);
      save();
    },
    id: () => state.shown,
    draft: () => state.drafts[state.shown]!,
    text: () => state.drafts[state.shown]!.text,
  };
}

test("each chat shows its own draft, and a return shows the first draft as it was", () => {
  const p = page(saved("a"));
  p.type("for a");
  p.show(saved("b"));
  assert.equal(p.text(), "");
  p.type("for b");
  p.show(NEW);
  assert.equal(p.text(), "");
  p.type("for the new chat");
  p.show(saved("a", "9"));
  assert.equal(p.text(), "for a");
  p.show(saved("b", "10"));
  assert.equal(p.text(), "for b");
  p.show({ ...NEW, sessionKey: "11" });
  assert.equal(p.text(), "for the new chat");
});

test("a new chat keeps its draft id when it becomes a saved chat, and the next new chat is empty", () => {
  const p = page(NEW);
  const id = p.id();
  p.type("");
  p.show({ ...NEW, blank: false });
  p.type("typed during the reply");
  p.adopt("1", "a");
  p.show({ ...saved("a"), sessionKey: "1" });
  assert.equal(p.id(), id);
  assert.equal(p.text(), "typed during the reply");
  p.show({ ...NEW, sessionKey: "2" });
  assert.equal(p.text(), "");
});

test("a chat that gets its id while another chat shows still has its draft", () => {
  const p = page(NEW);
  p.show({ ...NEW, blank: false });
  p.type("waits");
  p.show(saved("b"));
  p.adopt("1", "a");
  assert.equal(p.text(), "");
  // The agent can drop the chat's local session before the user returns.
  p.show(saved("a", "9"));
  assert.equal(p.text(), "waits");
});

test("work that ends after a chat change writes to its own chat, and to none once that is deleted", () => {
  const p = page(saved("a"));
  const a = p.id();
  p.show(saved("b"));
  p.type("late words", a);
  assert.equal(p.text(), "");
  p.show(saved("a"));
  assert.equal(p.text(), "late words");
  p.show(saved("b"));
  p.drop("c:a");
  p.type("too late", a);
  p.show(saved("a"));
  assert.equal(p.text(), "");
});

test("the setup chat's draft is not the new chat's draft", () => {
  const p = page(NEW);
  p.type("new chat");
  p.show({ ...NEW, setup: true });
  assert.equal(p.text(), "");
  p.type("setup");
  p.show(NEW);
  assert.equal(p.text(), "new chat");
  p.show({ ...NEW, setup: true, sessionKey: "7" });
  assert.equal(p.text(), "setup");
});

test("a reload brings back the drafts of saved chats and of the new chat, with every tag field", () => {
  const storage = memoryStorage();
  const before = page(saved("a"), storage);
  const tag: ModelTag = { value: "m/one", label: "One · Host", effort: "high", at: [[4, 13]] };
  before.patch({ text: "for @One\u00a0High a", modelTags: [tag], modelParts: [[0, 3]] });
  before.show(NEW);
  before.type("new");
  const after = page(saved("a"), storage);
  assert.deepEqual(after.draft(), { text: "for @One\u00a0High a", modelTags: [tag], modelParts: [[0, 3]] });
  after.show(NEW);
  assert.equal(after.text(), "new");
  after.type("");
  assert.equal(page(NEW, storage).text(), "", "a sent draft does not return");
});

test("an older stored draft with no tag places loads as plain text", () => {
  const { at: _at, ...noPlace } = TAG;
  for (const modelTags of [
    [noPlace],
    [{ ...noPlace, at: [] }],
    [{ ...noPlace, at: "0-10" }],
    [{ ...noPlace, at: [[0], [-1, 3], ["0", "10"], null] }],
    [null, 3, { at: [[0, 10]] }],
    "none",
    undefined,
  ]) {
    const storage = memoryStorage();
    page(saved("a"), storage).type("x");
    const [key] = storage.map.keys();
    storage.map.set(key!, JSON.stringify({ text: "@Model One go", modelTags }));
    assert.deepEqual(page(saved("a"), storage).draft(), { text: "@Model One go", modelTags: [], modelParts: [] });
  }
});

test("text added after the typed text keeps the tags, and any other new text drops them", () => {
  const draft = { text: "@Model One ", modelTags: [TAG], modelParts: [] };
  const card = attachedFile("notes.txt", "BODY");
  const withCard = joinPastes({ ...splitPastes(draft.text), files: [card] });
  for (const next of [`${draft.text}more`, "@Model One\n\nmore", withCard])
    assert.deepEqual(withText(draft, next), { text: next, modelTags: [TAG], modelParts: [] });
  assert.deepEqual(withText({ ...draft, text: withCard }, draft.text).modelTags, [TAG]);
  for (const next of ["", "see @Model One", "@Model"])
    assert.deepEqual(withText(draft, next), { text: next, modelTags: [], modelParts: [] });
});

const TAG: ModelTag = { value: "openai/one", label: "Model One", at: [[0, 10]] };
const NAME = "@Model One";
const FILE = attachedFile("notes.txt", `about ${NAME}`);
const DATASET = attachedFile("rows.csv", "a,b\n1,2");
const OTHER = attachedFile("more.csv", "c\n3");
const inTyped = (text: string, change: (typed: string) => string) => {
  const parts = splitPastes(text);
  return joinPastes({ ...parts, text: change(parts.text) });
};
// How each change writes the new text of a draft that has tags.
const CHANGES: Record<string, (text: string) => string> = {
  "a dataset card joins": (text) => putDatasetChip(text, DATASET, null),
  "another dataset takes its place": (text) => putDatasetChip(text, OTHER, DATASET),
  "late words join": (text) => inTyped(text, (typed) => `${typed.trimEnd()} spoken`),
  "a queued message joins": (text) => inTyped(text, (typed) => `${typed.trimEnd()}\nsee ${NAME}!`),
  "the cards leave": (text) => splitPastes(text).text,
};
const CARDS = {
  "no card": { files: [], pastes: [] },
  "a file card": { files: [FILE], pastes: [] },
  "a dataset card": { files: [DATASET], pastes: [] },
  "a pasted text": { files: [], pastes: [`pasted ${NAME}`] },
  "a file and a pasted text": { files: [FILE], pastes: ["pasted"] },
};
const SPACES = { "no space": "", "a space": " ", "empty lines": "\n\n  " };
// The typed text, and which "@Model One" in it is the tag; any other one is plain text.
const PLACES: Record<string, [text: string, nth: number]> = {
  "at the start": [`${NAME} go`, 0],
  "in the middle": [`ask ${NAME} now`, 0],
  "at the end": [`ask ${NAME} `, 0],
  "after the same plain name": [`${NAME} or ${NAME} go`, 1],
};
const placeOf = (text: string, nth: number) => {
  let at = text.indexOf(NAME);
  for (let i = 0; i < nth; i++) at = text.indexOf(NAME, at + 1);
  return [[at, at + NAME.length]] as const;
};

for (const [space, before] of Object.entries(SPACES))
  for (const [card, cards] of Object.entries(CARDS))
    for (const [place, [typed, nth]] of Object.entries(PLACES)) {
      const text = joinPastes({ text: `${before}${typed}`, ...cards });
      const at = placeOf(text, nth);
      const draft = { text, modelTags: [{ ...TAG, at }], modelParts: at };
      const row = `${space} | ${card} | tag ${place}`;
      for (const [name, change] of Object.entries(CHANGES))
        test(`the tag and the model's place stay: ${name} | ${row}`, () => {
          const next = change(text);
          assert.deepEqual(withText(draft, next), {
            text: next,
            modelTags: [{ ...TAG, at: placeOf(next, nth) }],
            modelParts: placeOf(next, nth),
          });
        });
      test(`the tag and the model's place stay: a reload | ${row}`, () => {
        const storage = memoryStorage();
        page(saved("a"), storage).patch(draft);
        const after = page(saved("a"), storage).draft();
        assert.deepEqual(splitPastes(after.text).files, []);
        assert.deepEqual(splitPastes(after.text).pastes, cards.pastes);
        assert.deepEqual(after.modelTags, [{ ...TAG, at: placeOf(after.text, nth) }]);
        assert.deepEqual(after.modelParts, placeOf(after.text, nth));
      });
    }

test("a deleted chat leaves no draft in the storage", () => {
  const storage = memoryStorage();
  const p = page(saved("a"), storage);
  p.type("secret plan");
  assert.equal(storage.map.size, 1);
  p.drop("c:a");
  assert.equal(storage.map.size, 0);
  assert.equal(p.text(), "");
});

test("another user sees no draft, and a sign-out deletes them all", () => {
  const storage = memoryStorage();
  const p = page(NEW, storage);
  p.type("ann's text");
  assert.ok(
    ![...storage.map.keys()].some((key) => key.includes("ann")),
    "the key names no account",
  );
  p.show({ ...NEW, owner: "bob" });
  assert.equal(p.text(), "");
  assert.equal(page({ ...NEW, owner: "bob" }, storage).text(), "");
  storage.setItem("another-key", "stays");
  clearOtherOwners("bob", storage);
  assert.deepEqual([...storage.map.keys()], ["another-key"]);
  p.type("bob's text");
  clearStoredDrafts(() => true, storage);
  assert.deepEqual([...storage.map.keys()], ["another-key"]);
});

test("text typed before the session loads stays, and an untouched draft loads then", () => {
  const storage = memoryStorage();
  page(NEW, storage).type("from last time");
  const loading = { ...NEW, owner: null };
  const quiet = page(loading, storage);
  assert.equal(quiet.text(), "");
  quiet.show(NEW);
  assert.equal(quiet.text(), "from last time");
  const typed = page(loading, storage);
  typed.type("typed early");
  typed.show(NEW);
  assert.equal(typed.text(), "typed early");
});

for (const [name, own, empty] of [
  ["nothing", {}, true],
  ["only spaces", { text: "  " }, true],
  ["text", { text: "own" }, false],
  ["a model tag", { text: "@Model One", modelTags: [TAG] }, false],
  ["the record of a deleted tag", { modelTags: [TAG] }, true],
] as const) {
  test(`a draft with ${name} is ${empty ? "empty" : "not empty"} for the save and for a late session`, () => {
    const storage = memoryStorage();
    const p = page(NEW, storage);
    p.type("x");
    p.patch({ text: "", modelTags: [], ...own });
    assert.equal(storage.map.size, empty ? 0 : 1, "the save");

    const stored = memoryStorage();
    page(NEW, stored).type("from last time");
    const late = page({ ...NEW, owner: null }, stored);
    // The user typed and deleted a letter before the session loaded.
    late.type("x");
    late.patch({ text: "", modelTags: [], ...own });
    late.show(NEW);
    assert.equal(late.text(), empty ? "from last time" : ("text" in own ? own.text : ""));
    assert.equal(stored.map.size, 1);
  });
}

test("full or blocked storage keeps the drafts in memory and leaves no older text", () => {
  const storage = memoryStorage();
  page(saved("a"), storage).type("old");
  storage.setItem = () => {
    throw new Error("QuotaExceededError");
  };
  const p = page(saved("a"), storage);
  p.type("new text");
  p.show(saved("b"));
  p.show(saved("a"));
  assert.equal(p.text(), "new text");
  assert.equal(storage.map.size, 0, "a reload does not bring the older text back");
  const none = page(saved("a"), null);
  none.type("x");
  none.show(saved("b"));
  none.show(saved("a"));
  assert.equal(none.text(), "x");
});

test("the storage gets no file text and no very long draft", () => {
  const storage = memoryStorage();
  const p = page(saved("a"), storage);
  const text = joinPastes({
    ...splitPastes("look at this"),
    files: [attachedFile("notes.txt", "FILE BODY")],
  });
  p.type(text);
  const record = [...storage.map.values()].join();
  assert.match(record, /look at this/);
  assert.doesNotMatch(record, /FILE BODY/);
  assert.equal(p.text(), text, "the open page keeps the card");
  p.type("x".repeat(100_001));
  assert.equal(storage.map.size, 0);
});
