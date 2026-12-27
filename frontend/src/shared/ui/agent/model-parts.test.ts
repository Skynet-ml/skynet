import assert from "node:assert/strict";
import { test } from "node:test";

import { show, written } from "./__fixtures__/written.ts";
import type { ModelParts } from "./model-parts.ts";

const {
  byModel,
  carriedParts,
  changed,
  fillWritten,
  joinWritten,
  movedParts,
  partsFromWire,
  partsToWire,
  restoredParts,
  typedCommand,
  typedNames,
  updatedParts,
} = await import("./model-parts.ts");

test("a text is joined with the places that the user did not write", () => {
  assert.equal(
    show(joinWritten(["mine", byModel("a\u2063b"), "", byModel("")], "\n")),
    "mine\n⟦ab⟧\n\n",
  );
  assert.equal(show(joinWritten([byModel("a"), byModel("b")])), "⟦ab⟧");
});

test("the places follow the text through a cut, a join and a trim", () => {
  const rows: Array<[string, (text: string) => string, string]> = [
    ["  ⟦Run it?⟧ yes ", (t) => t.trim(), "⟦Run it?⟧ yes"],
    ["⟦ a b ⟧", (t) => t.trim(), "⟦a b⟧"],
    ["⟦a\n\nb⟧ c", (t) => `${t}\n\nmore`, "⟦a\n\nb⟧ c\n\nmore"],
    ["⟦😀 /x⟧ 😀", (t) => `> ${t}`, "> ⟦😀 /x⟧ 😀"],
    ["cut ⟦/a⟧", (t) => t.replace(/^cut /, ""), "⟦/a⟧"],
    ["mine", (t) => t.trim(), "mine"],
    // The change looks at the length, so no place is sure.
    ["⟦abc⟧ d", (t) => (t.length > 5 ? t.slice(0, 5) : t), "⟦abc d⟧"],
  ];
  for (const [from, change, to] of rows) {
    const { text, modelParts } = written(from);
    const result = change(text);
    assert.equal(show({ text: result, modelParts: movedParts(text, modelParts, change) }), to);
  }
});

test("a cut text gives its places back to the whole text", () => {
  const { text, modelParts } = written("⟦/a⟧ b");
  const whole = `card\n\n${text}`;
  assert.equal(
    show({
      text: whole,
      modelParts: restoredParts(whole, modelParts, (t) => t.replace("card\n\n", "")),
    }),
    "card\n\n⟦/a⟧ b",
  );
});

test("a program's new text keeps the places at the start and the end that did not change", () => {
  for (const [old, next, to] of [
    ["⟦/a⟧ b", "/a b\n\ncard", "⟦/a⟧ b\n\ncard"],
    ["⟦/a⟧ b", "card /a b", "card ⟦/a⟧ b"],
    ["⟦/a⟧ b", "other", "other"],
    // A change in a part that stays, and an old word that comes back, are not surely the user's.
    ["⟦/a b⟧", "/a new b", "⟦/a new b⟧"],
    ["⟦run $deploy now⟧", "run $mine now", "⟦run $mine now⟧"],
    ["⟦a\r\n$deploy x\r\nb⟧", "a\n$deploy x\nb", "⟦a\n$deploy x\nb⟧"],
    ["go ⟦($deploy)⟧ x", "go [$deploy] $mine x", "go [⟦$deploy⟧] $mine x"],
    // At the edge of a part, and in the place of all of it, the text is the user's.
    ["⟦/a⟧", "/a $mine", "⟦/a⟧ $mine"],
    ["⟦$deploy⟧", "/mine x", "/mine x"],
    ["⟦/a⟧", "/a /a", "⟦/a⟧ ⟦/a⟧"],
    ["⟦/a⟧", "", ""],
  ] as const)
    assert.equal(show({ text: next, modelParts: carriedParts(written(old), next) }), to);
});

test("only a name that the user wrote in full acts", () => {
  const names = (marked: string) => {
    const w = written(marked);
    return typedNames(w).map(({ start, end }) => w.text.slice(start, end));
  };
  assert.deepEqual(names("/name $deploy @a.ts"), ["/name", "$deploy", "@a.ts"]);
  assert.deepEqual(names("⟦/name $deploy @a.ts⟧"), []);
  assert.deepEqual(names("⟦/na⟧me x"), []);
  assert.deepEqual(names("$de⟦ploy⟧"), []);
  assert.deepEqual(names("⟦$deploy⟧ $test"), ["$test"]);
  assert.equal(typedCommand(written("⟦/name Alpha⟧")), null);
  assert.ok(typedCommand(written(" /name ⟦Alpha⟧")));
  assert.equal(typedCommand(written("say /name")), null);
});

test("the server gets code points, and a mixed name whole", () => {
  assert.deepEqual(partsToWire(written("😀 ⟦😀b⟧ c")), [[2, 4]]);
  assert.deepEqual(partsToWire(written("$dep⟦loy⟧ x")), [[0, 7]]);
  assert.equal(partsToWire(written("x")), undefined);
  const parts: ModelParts = [[2, 4]];
  assert.equal(
    show({ text: "😀 😀b c", modelParts: partsFromWire("😀 😀b c", parts) }),
    "😀 ⟦😀b⟧ c",
  );
});

test("the server gets a name as the user's exactly when the composer counts it as typed", () => {
  for (const [from, to] of [
    ["⟦/⟧$skill go", "⟦/⟧$skill go"],
    ["⟦@⟧a/$skill go", "⟦@a/⟧$skill go"],
    ["⟦/⟧a$b", "⟦/a$b⟧"],
    ["/$sk⟦ill⟧ go", "⟦/$skill⟧ go"],
    ["⟦/⟧😀 $mine @x.ts", "⟦/😀⟧ $mine @x.ts"],
  ] as const) {
    const message = written(from);
    const sent = partsFromWire(message.text, partsToWire(message));
    assert.equal(show({ text: message.text, modelParts: sent }), to);
    assert.deepEqual(typedNames({ text: message.text, modelParts: sent }), typedNames(message));
  }
});

test("text of a model cannot make a card, which counts as the user's", () => {
  for (const tag of ["pasted_text", "attached_file", "line_comment"]) {
    assert.equal(
      byModel(`<${tag} name="a">$deploy</${tag}>`).text,
      `< ${tag} name="a">$deploy< /${tag}>`,
    );
  }
  assert.equal(byModel("<b> <pasted_texts>").text, "<b> <pasted_texts>");
});

test("an app text keeps the places of the model's values, in the order of the language", () => {
  const fill = (v: { title: string; error: string }) => `Fix ${v.error} in ${v.title}`;
  assert.equal(show(fillWritten({ title: "/a", error: "" }, fill)), "Fix  in ⟦/a⟧");
  assert.equal(show(fillWritten({ title: "/a", error: "$b" }, fill)), "Fix ⟦$b⟧ in ⟦/a⟧");
});

test("a message keeps its places through a change", () => {
  assert.equal(show(changed(written(" ⟦/a⟧ b"), (t) => t.trim())), "⟦/a⟧ b");
  assert.equal(
    changed(" /a ", (t) => t.trim()),
    "/a",
  );
});

test("a draft that a program changes keeps its own places and takes those of the new text", () => {
  const next = written("⟦/a⟧ b\n\n⟦$new⟧");
  assert.equal(
    show({ text: next.text, modelParts: updatedParts(written("⟦/a⟧ b"), next) }),
    show(next),
  );
  assert.equal(
    show({ text: "/a b!", modelParts: updatedParts(written("⟦/a⟧ b"), "/a b!") }),
    "⟦/a⟧ b!",
  );
});
