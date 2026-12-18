import assert from "node:assert/strict";
import { test } from "node:test";

const { advanceInput, inputComplete, pickInputOption, shownInput, userInputAnswers, withCustomAnswer } =
  await import("./user-input.ts");

const questions = [
  {
    id: "lang",
    question: "Which language?",
    header: "Language",
    options: [
      { label: "Python", description: "" },
      { label: "Go", description: "" },
    ],
    multiSelect: false,
  },
  {
    id: "checks",
    question: "Which checks?",
    header: "Checks",
    options: [
      { label: "Lint", description: "" },
      { label: "Tests", description: "" },
    ],
    multiSelect: true,
  },
];

test("each question sends its picks in the options' order, keyed by its id", () => {
  assert.deepEqual(
    userInputAnswers(questions, [
      { picks: ["Go"], other: "" },
      { picks: ["Tests", "Lint"], other: "" },
    ]),
    { lang: ["Go"], checks: ["Lint", "Tests"] },
  );
  assert.deepEqual(userInputAnswers(questions, []), { lang: [], checks: [] });
});

test("typed text answers only the active question and replaces its picks", () => {
  const picked = [
    { picks: ["Python"], other: "" },
    { picks: ["Lint"], other: "" },
  ];
  const answers = withCustomAnswer(picked, 1, "  Only tests  ", questions.length);
  assert.deepEqual(userInputAnswers(questions, answers), {
    lang: ["Python"],
    checks: ["Only tests"],
  });
  assert.deepEqual(withCustomAnswer([], 0, "Rust", 2), [
    { picks: [], other: "Rust" },
    { picks: [], other: "" },
  ]);
});

test("a pick drops the typed answer; multi-select toggles", () => {
  assert.deepEqual(pickInputOption(questions[0]!, { picks: [], other: "Rust" }, "Go"), {
    picks: ["Go"],
    other: "",
  });
  const once = pickInputOption(questions[1]!, undefined, "Lint");
  assert.deepEqual(once.picks, ["Lint"]);
  assert.deepEqual(pickInputOption(questions[1]!, once, "Lint").picks, []);
});

test("advance goes to the next question, then submits once every question has an answer", () => {
  const none = [
    { picks: [], other: "" },
    { picks: [], other: "" },
  ];
  assert.equal(advanceInput(questions, none, 0), 1);
  // The single-select question is open, so the last step goes back to it.
  assert.equal(advanceInput(questions, none, 1), 0);
  // An empty multi-select answers "none of these", as in T3 Code.
  assert.equal(inputComplete(questions, [{ picks: ["Go"], other: "" }]), true);
  assert.equal(advanceInput(questions, [{ picks: ["Go"], other: "" }, none[1]!], 1), "submit");
});

test("the composer answers a CLI question only while its card shows", () => {
  const request = { requestId: "q1", questions };
  assert.equal(shownInput([request], false), request);
  // An open edit of an earlier message hides the card, so the composer text is a normal message.
  assert.equal(shownInput([request], true), null);
  assert.equal(shownInput([], false), null);
});
