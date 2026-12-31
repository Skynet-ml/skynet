import assert from "node:assert/strict";
import { test } from "node:test";
import { makeAppLink, makePromptLink, PROMPT_LINK_MAX, readPromptLink } from "./prompt-link.ts";

const read = (prompt: string, more = {}) =>
  readPromptLink(String(new URLSearchParams({ prompt, ...more })));

test("a made link reads back with its context", () => {
  const context = { repo: "acme/shop", cli: "Codex", model: "GPT-5.5" };
  const link = makePromptLink("https://example.test", " Fix & test\nit ", context);
  assert.ok(link);
  assert.equal(new URL(link).search, "", "a server would see the text");
  assert.deepEqual(readPromptLink(new URL(link).hash), {
    ok: true,
    prompt: { text: "Fix & test\nit", hidden: 0, ...context },
  });
});

test("the link for the desktop app holds the cleaned prompt, in the scheme of its site", () => {
  const prompt = { text: 'Fix & "test"\nit', hidden: 1, repo: "acme/shop", cli: "Codex" };
  assert.equal(
    makeAppLink("example.test", prompt),
    "skynet://new?prompt=Fix+%26+%22test%22%0Ait&repo=acme%2Fshop&cli=Codex",
  );
  assert.ok(makeAppLink("staging.example.test", prompt).startsWith("skynet-staging://new?prompt="));
});

test("no text and too much text give no link", () => {
  assert.equal(makePromptLink("https://example.test", "  "), null);
  assert.equal(makePromptLink("https://example.test", "a".repeat(PROMPT_LINK_MAX + 1)), null);
});

test("hidden characters go away and are counted, and emoji stay whole", () => {
  const family = "\u{1F468}\u200D\u{1F469}";
  const found = read(`Fix\u200B it\u202E ${family}\u{E0041}`);
  assert.ok(found.ok);
  assert.equal(found.prompt.text, `Fix it ${family}`);
  assert.equal(found.prompt.hidden, 3);
});

test("a joiner outside an emoji is hidden", () => {
  const found = read("a\u200Db");
  assert.ok(found.ok);
  assert.deepEqual([found.prompt.text, found.prompt.hidden], ["ab", 1]);
});

test("a bad link says why", () => {
  assert.deepEqual(read("a".repeat(PROMPT_LINK_MAX + 1)), { ok: false, error: "too_long" });
  assert.deepEqual(read("\u200B\u200B"), { ok: false, error: "only_hidden" });
  assert.deepEqual(readPromptLink(""), { ok: false, error: "no_text" });
  assert.deepEqual(read("hi", { repo: "../.." }), { ok: false, error: "bad_repo" });
});
