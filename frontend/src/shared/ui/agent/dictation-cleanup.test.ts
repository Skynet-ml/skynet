import assert from "node:assert/strict";
import { test } from "node:test";

import {
  applyWordList,
  cleanDictation,
  removeHesitation,
  setDictationWords,
  wordProblem,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "./dictation-cleanup.ts";

const LIST = [
  { term: "Supabase", aliases: ["super bass"] },
  { term: "kubectl", aliases: ["cube control", "cube cuddle"] },
  { term: "C#", aliases: ["see sharp"] },
  { term: "סקיינט", aliases: ["סקי נט"] },
];

test("hesitation sounds go, with their commas", () => {
  const clean = (text: string) => removeHesitation(text, "en");
  assert.equal(clean("Um, open the file."), "Open the file.");
  assert.equal(clean("I uh think so"), "I think so");
  assert.equal(clean("So um, yes"), "So yes");
  assert.equal(clean("I, um, think"), "I, think");
  assert.equal(clean("It works, uh."), "It works.");
  assert.equal(clean("Done. Uh, um, next"), "Done. Next");
  assert.equal(clean("Uh."), "");
  assert.equal(clean("First\nuh second"), "First\nsecond");
});

test("a real word that looks like a sound stays", () => {
  assert.equal(removeHesitation("uh-huh, the umbrella and hmm.ai", "en"), "uh-huh, the umbrella and hmm.ai");
  assert.equal(removeHesitation("Es geht um Geld", "de"), "Es geht um Geld");
  assert.equal(removeHesitation("אם אתה רוצה, אממ, תבדוק", "he"), "אם אתה רוצה, תבדוק");
  assert.equal(removeHesitation("אה, תפתח את הקובץ", "he"), "תפתח את הקובץ");
});

test("the word list writes the user's spelling", () => {
  const fix = (text: string) => applyWordList(text, LIST);
  assert.equal(fix("open super bass now"), "open Supabase now");
  assert.equal(fix("SUPABASE's tables"), "Supabase's tables");
  assert.equal(fix("a suppabase project"), "a Supabase project");
  assert.equal(fix("run cube control get pods"), "run kubectl get pods");
  assert.equal(fix("Cube control works"), "Kubectl works");
  assert.equal(fix("write see sharp, not c"), "write C#, not c");
  assert.equal(fix("תפתח את סקי נט עכשיו"), "תפתח את סקיינט עכשיו");
});

test("other words and separate sentences stay", () => {
  const text = "The super. Bass is loud, and the control is a cube.";
  assert.equal(applyWordList(text, LIST), text);
  assert.equal(applyWordList("a react app", [{ term: "React", aliases: [] }]), "a React app");
  assert.equal(applyWordList("read it", []), "read it");
});

test("an entry has one spelling once, in the limits of the engine", () => {
  const problem = (term: string, aliases: string[] = []) => wordProblem({ term, aliases }, LIST);
  assert.equal(problem("Vercel", ["ver cell"]), null);
  assert.equal(problem(" "), "empty");
  assert.equal(problem("supabase"), "twice");
  assert.equal(problem("Vercel", ["vercel"]), "twice");
  assert.equal(problem("x".repeat(51)), "long");
  assert.equal(problem("Vercel", [..."abcdefghi"]), "many");
  const full = Array.from({ length: 100 }, (_, index) => ({ term: `word${index}`, aliases: [] }));
  assert.equal(wordProblem({ term: "Vercel", aliases: [] }, full), "full");
});

test("both steps run together, and the sounds can stay", () => {
  setDictationWords(LIST);
  assert.equal(cleanDictation("Um, open super bass", "en", true), "Open Supabase");
  assert.equal(cleanDictation("Um, open super bass", "en", false), "Um, open Supabase");
  setDictationWords([]);
});

test("a word said twice stays once, but a meant repeat stays", () => {
  const clean = (text: string) => cleanDictation(text, "en", false, true);
  assert.equal(clean("open the the plan"), "open the plan");
  assert.equal(clean("I I I think so"), "I think so");
  assert.equal(clean("The the plan"), "The plan");
  assert.equal(clean("no, no"), "no, no");
  assert.equal(clean("call 5 5 5"), "call 5 5 5");
  assert.equal(clean("the then"), "the then");
  assert.equal(clean("is island"), "is island");
  assert.equal(cleanDictation("אני אני חושב", "he", false, true), "אני חושב");
  assert.equal(cleanDictation("the um the plan", "en", true, true), "the plan");
  assert.equal(cleanDictation("the the plan", "en", false), "the the plan");
});
