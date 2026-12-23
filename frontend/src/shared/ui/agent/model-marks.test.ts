import assert from "node:assert/strict";
import { test } from "node:test";

const { keepModelMarks, modelText, splitMarks, withMarks, withoutMarks } = await import("./model-marks.ts");

test("each line of a model's text has its own marks, and none comes from the model", () => {
  assert.equal(modelText("a\n\nb"), "\u2063a\u2064\n\n\u2063b\u2064");
  assert.equal(modelText("a\u2064 $deploy \u2063"), "\u2063a $deploy \u2064");
  assert.equal(modelText(""), "");
  assert.equal(withoutMarks(modelText("a\nb")), "a\nb");
});

test("a message keeps clean text and the places of the model's text", () => {
  // test_model_text.py has the same rows, so the app and the server read the same places.
  for (const [marked, content, parts] of [
    ["mine", "mine", []],
    ["\u2063a\u2064 b", "a b", [[0, 1]]],
    ["😀 \u2063😀b\u2064 c", "😀 😀b c", [[2, 4]]],
    ["\u2063a\u2064\n\n\u2063b\u2064", "a\n\nb", [[0, 4]]],
    ["\u2063a\u2064\n> \u2063b\u2064", "a\n> b", [[0, 1], [4, 5]]],
    ["\u2063a\nb", "a\nb", [[0, 1]]],
    ["a\u2064 b", "a b", [[0, 1]]],
  ] as [string, string, [number, number][]][]) {
    const message = splitMarks(marked);
    assert.deepEqual(message, parts.length ? { content, modelParts: parts } : { content });
    assert.deepEqual(splitMarks(withMarks(message)), message);
  }
  assert.equal(withoutMarks(withMarks({ content: "abcd", modelParts: [[0, 3], [1, 2], [2, 9]] })), "abcd");
});

test("a command from a model's text stays marked after an edit", () => {
  assert.equal(keepModelMarks(modelText("/deploy"), "/deploy now"), `${modelText("/deploy")} now`);
  assert.equal(keepModelMarks(modelText("Go"), "/deploy now"), "/deploy now");
});

test("an edit keeps the model's names marked, and the user's own names work (LA-c-4)", () => {
  const message = `> ${modelText("Run $deploy on @prod/db.sql?")}\n${modelText("Yes")}`;
  const clean = withoutMarks(message);
  // Nothing changed.
  assert.equal(keepModelMarks(message, clean), message);
  for (const [draft, sent] of [
    // The user's file on the line of a picked option.
    [clean.replace("Yes", "The app, and @src/app.tsx"), `> Run ${modelText("$deploy")} on ${modelText("@prod/db.sql?")}\nThe app, and @src/app.tsx`],
    // A quoted line with other words, or with more typed after the name.
    ["> Please run $deploy now?\n$lint", `> Please run ${modelText("$deploy")} now?\n$lint`],
    ["$deploy!", modelText("$deploy!")],
  ]) {
    assert.equal(keepModelMarks(message, draft!), sent);
  }
  // A message with no model text is the user's own.
  assert.equal(keepModelMarks("use $lint", "use $lint on @a"), "use $lint on @a");
});

test("the app writes a model's text as the server's test reads it", async () => {
  const { answersMessage } = await import("../../../features/agent-panel/lib/ask-user.ts");
  const { lateAnswerMessage } = await import("../../../features/agent-panel/lib/user-input.ts");
  const question = (text: string, ...labels: string[]) => ({
    id: "q",
    question: text,
    header: "",
    multiSelect: true,
    options: labels.map((label) => ({ label, description: "" })),
  });
  const late = (text: string, answers: string[], ...labels: string[]) =>
    lateAnswerMessage([question(text, ...labels)] as never, { q: answers }, "Choose");
  // The same texts are in _MODEL_PLACES and _USER_PLACES of test_cli_turn_features.py.
  assert.equal(late("$deploy", ["No"]), "> \u2063$deploy\u2064\nNo");
  assert.equal(late("Which?", ["$deploy"], "$deploy"), "> \u2063Which?\u2064\n\u2063$deploy\u2064");
  assert.equal(late("Which?", ["$deploy"]), "> \u2063Which?\u2064\n$deploy");
  assert.equal(late("Which?", ["Lint", "$deploy"], "Lint"), "> \u2063Which?\u2064\n\u2063Lint\u2064, $deploy");
  assert.match(
    answersMessage([question("$deploy", "No")] as never, [{ picks: ["No"], other: "" }]),
    /^User has answered your questions: "\u2063\$deploy\u2064"="\u2063No\u2064"\./,
  );
});
