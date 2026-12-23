import assert from "node:assert/strict";
import { test } from "node:test";

const {
  advanceInput,
  inputComplete,
  lateAnswerMessage,
  pickInputOption,
  shownInput,
  userInputAnswers,
  withCustomAnswer,
  withLatePicks,
} = await import("./user-input.ts");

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

test("a late answer goes as a message that quotes each question", () => {
  assert.equal(
    lateAnswerMessage(questions, { lang: ["Go"], checks: ["Lint", "Tests"] }),
    "> Which language?\nGo\n\n> Which checks?\nLint, Tests",
  );
  // A multi-select question answered with nothing says so; an open one drops out.
  assert.equal(lateAnswerMessage(questions, { checks: [] }, "None of these").split("\n").at(-1), "None of these");
  assert.equal(lateAnswerMessage(questions, { lang: ["Go"], checks: [] }), "> Which language?\nGo");
  const plain = { ...questions[0]!, question: "\u05d0\u05d9\u05d6\u05d5 \u201cשפה\u201d?\nPick one" };
  assert.equal(lateAnswerMessage([plain], { lang: ["Go"] }), "> איזו \u201cשפה\u201d?\n> Pick one\nGo");
  assert.equal(lateAnswerMessage([{ ...plain, question: "", header: "" }], { lang: ["Go"] }), "Go");
});

test("text typed under late questions carries the picks so far", () => {
  const late = [{ requestId: "r", questions }];
  assert.equal(withLatePicks(late, {}, "go on"), "go on");
  assert.equal(
    withLatePicks(late, { r: { answers: [{ picks: ["Go"], other: "" }] } }, "go on"),
    "> Which language?\nGo\n\ngo on",
  );
});
