import assert from "node:assert/strict";
import { test } from "node:test";
import { choicesOf, parseCondition, textOfChoices, unknownNames } from "./condition.ts";

const name = (text: string) => ({ type: "identifier", name: text }) as const;

test("a condition reads as the engine reads it", () => {
  assert.equal(parseCondition("  "), undefined);
  assert.deepEqual(parseCondition("!!a"), { type: "not", node: { type: "not", node: name("a") } });
  assert.deepEqual(parseCondition("a || b && !c"), {
    type: "or",
    left: name("a"),
    right: { type: "and", left: name("b"), right: { type: "not", node: name("c") } },
  });
  assert.deepEqual(parseCondition("(a||b)&&c-d.e"), {
    type: "and",
    left: { type: "or", left: name("a"), right: name("b") },
    right: name("c-d.e"),
  });
});

test("a wrong text is no condition", () => {
  for (const text of ["a &&", "&& a", "a b", "(a", "a)", "!", "a & b", "1a", "a = b", "()", "a".repeat(257)])
    assert.equal(parseCondition(text), null, text);
  assert.equal(parseCondition("(".repeat(65) + "a" + ")".repeat(65)), null);
});

test("names that Skynet does not know are listed one time", () => {
  assert.deepEqual(unknownNames(parseCondition("modelPickerOpen && (isMac || !modelPickerOpen) && true")), [
    "modelPickerOpen",
  ]);
});

test("choices write a condition and read it back; another condition has no choices", () => {
  const choices = { terminalFocus: false, isDesktop: true };
  assert.equal(textOfChoices(choices), "!terminalFocus && isDesktop");
  assert.deepEqual(choicesOf(parseCondition(textOfChoices(choices))), choices);
  assert.deepEqual(choicesOf(undefined), {});
  for (const text of ["a", "isMac || isDesktop", "!(isMac && isDesktop)", "isMac && !isMac", "!!isMac"])
    assert.equal(choicesOf(parseCondition(text)), null, text);
});

test("what the composer tells about itself is known in a text, and has no switch", () => {
  const node = parseCondition("composerFocus && !composerEmpty && turnRunning && draftThreadRoute && rightPanelOpen");
  assert.deepEqual(unknownNames(node), []);
  assert.equal(choicesOf(node), null);
});
