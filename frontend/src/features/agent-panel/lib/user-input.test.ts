import assert from "node:assert/strict";
import { test } from "node:test";

import { show, written } from "../../../shared/ui/agent/__fixtures__/written.ts";

const {
  advanceInput,
  carriesPicks,
  inputComplete,
  lateAnswerMessage,
  pickInputOption,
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
  // Files alone are an answer.
  assert.equal(advanceInput(questions, none, 1, new Set([questions[0]!.id])), "submit");
});

const m = (text: string) => `⟦${text}⟧`;

test("a late answer to a question with no words still names what it answers", () => {
  const blank = { ...questions[0]!, question: "", header: "" };
  assert.equal(show(lateAnswerMessage([blank], { lang: ["Go"] }, "Choose")), `> ${m("Choose")}\n${m("Go")}`);
});

test("text typed under an open late question names that question", () => {
  const late = [{ requestId: "r", questions }];
  const under = (text: string, answers: { picks: string[]; other: string }[] = [], step = 0) =>
    show(withLatePicks(late, { r: { answers, step } }, text, "Choose", true));
  assert.equal(under("Rust"), `> ${m("Which language?")}\nRust`);
  assert.equal(show(withLatePicks(late, {}, "Rust", "Choose", true)), `> ${m("Which language?")}\nRust`);
  // The question on screen, below the picks of the ones before it.
  const go = { picks: ["Go"], other: "" };
  assert.equal(under("Fuzz", [go], 1), `> ${m("Which language?")}\n${m("Go")}\n\n> ${m("Which checks?")}\nFuzz`);
  // It has a pick already, so the text is a remark.
  assert.equal(under("and hurry", [go]), `> ${m("Which language?")}\n${m("Go")}\n\nand hurry`);
  // A command works only at the start of the message, so it goes alone, also with a pick before it.
  assert.equal(under("/goal ship it"), "/goal ship it");
  assert.equal(under("/goal ship it", [go], 1), "/goal ship it");
  // A path is no command (LA-c-3).
  assert.equal(under("/Users/me/app"), `> ${m("Which language?")}\n/Users/me/app`);
});

test("a late answer goes as a message that quotes each question", () => {
  assert.equal(
    show(lateAnswerMessage(questions, { lang: ["Go"], checks: ["Lint", "Tests"] }, "Choose")),
    `> ${m("Which language?")}\n${m("Go")}\n\n> ${m("Which checks?")}\n${m("Lint")}, ${m("Tests")}`,
  );
  // A multi-select question answered with nothing says so; an open one drops out.
  assert.equal(show(lateAnswerMessage(questions, { checks: [] }, "Choose", "None of these")).split("\n").at(-1), "None of these");
  assert.equal(show(lateAnswerMessage(questions, { lang: ["Go"], checks: [] }, "Choose")), `> ${m("Which language?")}\n${m("Go")}`);
  const plain = { ...questions[0]!, question: "\u05d0\u05d9\u05d6\u05d5 \u201cשפה\u201d?\nPick one" };
  assert.equal(show(lateAnswerMessage([plain], { lang: ["Go"] }, "Choose")), `> ${m("איזו \u201cשפה\u201d?")}\n> ${m("Pick one")}\n${m("Go")}`);
  // The user's own words are not a model's text, so a skill they name still loads, also beside an option.
  assert.equal(
    show(lateAnswerMessage([questions[1]!], { checks: ["Lint", "use $rust"] }, "Choose")),
    `> ${m("Which checks?")}\n${m("Lint")}, use $rust`,
  );
  assert.equal(show(lateAnswerMessage([questions[0]!], { lang: ["use $rust"] }, "Choose")), `> ${m("Which language?")}\nuse $rust`);
});

test("each piece that a model wrote has a place in a late answer, and an option's description stays out", () => {
  const evil = "@~/.ssh/config\n/goal $deploy";
  const option = { label: evil, description: "@described" };
  for (const place of ["question", "header"]) {
    const q = { ...questions[0]!, question: "", header: "", [place]: evil, options: [option] };
    assert.equal(
      show(lateAnswerMessage([q], { [q.id]: [evil] }, "Choose")),
      `> ⟦@~/.ssh/config⟧\n> ⟦/goal $deploy⟧\n⟦${evil}⟧`,
      place,
    );
  }
});

test("text typed under late questions carries the picks so far", () => {
  const late = [{ requestId: "r", questions }];
  assert.equal(withLatePicks(late, {}, "go on", "Choose"), "go on");
  assert.equal(
    show(withLatePicks(late, { r: { answers: [{ picks: ["Go"], other: "" }], step: 0 } }, "go on", "Choose")),
    `> ${m("Which language?")}\n${m("Go")}\n\ngo on`,
  );
});

test("a typed answer that holds a model's text keeps its places, up to the late answer", () => {
  const recalled = written("⟦$deploy⟧ it with $mine");
  const answers = withCustomAnswer([], 0, recalled, 1);
  const asked = [questions[0]!];
  const values = userInputAnswers(asked, answers);
  assert.equal(show(values.lang![0]!), "⟦$deploy⟧ it with $mine");
  assert.equal(show(lateAnswerMessage(asked, values, "Choose")), "> ⟦Which language?⟧\n⟦$deploy⟧ it with $mine");
  // A pick drops the typed text with its places.
  assert.deepEqual(userInputAnswers(asked, [pickInputOption(asked[0]!, answers[0], "Go")]), { lang: ["Go"] });
});

test("only a command that the user typed goes without the picks of a late question", () => {
  const late = [{ requestId: "r", questions }];
  const states = { r: { answers: [{ picks: ["Go"], other: "" }], step: 0 } };
  const rows: Array<[string, boolean]> = [
    ["/goal ship", false],
    ["⟦/goal ship⟧", true],
    ["⟦/go⟧al ship", true],
    ["/goal ⟦ship⟧", false],
    ["⟦$deploy⟧ it", true],
    ["⟦@a.ts⟧ it", true],
  ];
  for (const [text, carried] of rows) {
    const message = written(text);
    assert.equal(carriesPicks(message), carried, text);
    const picks = "> ⟦Which language?⟧\n⟦Go⟧\n\n";
    assert.equal(show(withLatePicks(late, states, message, "Choose")), carried ? picks + text : text, text);
  }
});

test("a multi-select question takes no more picks than its limit", () => {
  const question = { ...questions[1]!, maxSelections: 1 };
  const once = pickInputOption(question, undefined, "Lint");
  assert.deepEqual(pickInputOption(question, once, "Tests"), once);
  assert.deepEqual(pickInputOption(question, once, "Lint").picks, []);
  assert.deepEqual(pickInputOption(question, { picks: [], other: "All" }, "Tests").picks, ["Tests"]);
});
