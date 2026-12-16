import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { ALPHABET, KERNING, LETTERS, VARIANT_NAMES, canMorphPhrase, layoutPhrase } from "./wordmark-alphabet.ts";

const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const catalogs = path.join(repo, "i18n/locales/ui");

/** Read one key from a UI catalog, or undefined when the catalog has no value of its own. */
function catalogText(locale: string, key: string): string | undefined {
  const catalog = JSON.parse(readFileSync(path.join(catalogs, `${locale}.json`), "utf8")) as Record<string, string>;
  return catalog[key];
}

test("every letter has all four styles, and kerning pairs only known letters", () => {
  for (const [char, letter] of Object.entries(ALPHABET)) {
    assert.ok(letter.width > 0, char);
    for (const name of VARIANT_NAMES) assert.ok(letter.variants[name], `${char} ${name}`);
  }
  for (const pair of Object.keys(KERNING)) {
    assert.equal(pair.length, 2, pair);
    assert.ok([...pair].every((c) => Object.hasOwn(ALPHABET, c)), pair);
  }
});

test("English draws the greeting question in morph letters, in both apostrophe forms", () => {
  for (const locale of ["en", "en-GB", "en-IN"]) {
    assert.ok(canMorphPhrase("What's next?", locale), locale);
    assert.ok(canMorphPhrase("What’s next?", locale), locale);
  }
  assert.equal(canMorphPhrase("", "en"), false);
  assert.equal(canMorphPhrase("   ", "en"), false);
  assert.equal(canMorphPhrase("What's next? ✨", "en"), false);
});

test("every other language shows the greeting question as plain text", () => {
  const locales = readdirSync(catalogs)
    .filter((file) => file.endsWith(".json"))
    .map((file) => file.slice(0, -".json".length));
  for (const locale of locales) {
    const question = catalogText(locale, "agent.greeting.next");
    if (question === undefined) continue;
    const english = locale === "en" || locale.startsWith("en-");
    assert.equal(canMorphPhrase(question, locale), english, `${locale}: ${question}`);
  }
  // Latin-only phrases stay plain text outside English too.
  assert.equal(canMorphPhrase("Was steht an?", "de"), false);
  assert.equal(canMorphPhrase("Sırada ne var?", "tr"), false);
});

test("the Mac app's wordmark phrases use only letters the alphabet has", () => {
  const starting = JSON.parse(
    readFileSync(path.join(repo, "desktop/src/renderer/locales/en.json"), "utf8"),
  ) as Record<string, string>;
  for (const phrase of [starting["starting.title"]!, "SIGN IN TO SKYNET"])
    assert.ok(layoutPhrase(phrase).width > 0, phrase);
});

test("the API docs logo copies the app's logo letters", () => {
  const script = readFileSync(path.join(repo, "backend/core/api/static/scalar/wordmark.js"), "utf8");
  const literal = /\n {2}var LETTERS = (\[[\s\S]*?\n {2}\]);/.exec(script)?.[1];
  assert.ok(literal, "no LETTERS in wordmark.js");
  const copy = new Function(`return ${literal};`)() as unknown;
  assert.deepEqual(copy, JSON.parse(JSON.stringify(LETTERS)));
});

test("the phrase layout reads any case and both apostrophes, and refuses a missing letter", () => {
  const straight = layoutPhrase("what's next?");
  assert.deepEqual(layoutPhrase("WHAT’S NEXT?"), straight);
  assert.equal(straight.letters.length, "WHAT'SNEXT?".length);
  assert.ok(straight.width > 0);
  assert.throws(() => layoutPhrase("NEXT ✨"));
});
