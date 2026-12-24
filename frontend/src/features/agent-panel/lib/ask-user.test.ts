import assert from "node:assert/strict";
import { test } from "node:test";

import type { AgentMessage, AskedQuestion } from "@/shared/ui/agent/types";

import {
  DECLINED_ANSWER,
  answerValues,
  answeredQuestion,
  answersMessage,
  arrowStep,
  askedQuestions,
  endedQuestions,
  emptyAnswers,
  moveStep,
  nextUnanswered,
  pickOption,
  unansweredCount,
  withAnswersSoFar,
} from "./ask-user.ts";
import { show } from "../../../shared/ui/agent/__fixtures__/written.ts";
import { asWritten, type Message } from "../../../shared/ui/agent/model-parts.ts";

const options = [
  { label: "Exact match", description: "Score 1 only for the same text." },
  { label: "Judge model", description: "" },
];
const asked = (status: "done" | "running" | "error", result: unknown): AgentMessage => ({
  role: "assistant",
  content: "Which measure?",
  toolCalls: [
    {
      id: "1",
      tool: "ask_user",
      reason: "",
      status,
      startedAt: 0,
      endedAt: 1,
      payload: { result },
    },
  ],
});
const measure: AskedQuestion = { question: "Which measure?", header: "Measure", options, multiSelect: false };
const files: AskedQuestion = {
  question: "Which files?",
  header: "Files",
  options: [
    { label: "train.csv", description: "" },
    { label: "test.csv", description: "" },
    { label: "notes.md", description: "" },
  ],
  multiSelect: true,
};
const both = { questions: [measure, files] };

test("askedQuestions reads the stored one-question shape from before SKY-1198", () => {
  assert.deepEqual(
    askedQuestions([{ role: "user", content: "hi" }, asked("done", { question: "Which?", options })]),
    { title: "", questions: [{ question: "Which?", header: "", options, multiSelect: false }] },
  );
});

test("askedQuestions reads the questions list with its title and previews", () => {
  const preview = { label: "B", description: "", preview: " <p>b</p> " };
  const result = {
    title: "Setup",
    questions: [measure, { ...files, options: [{ label: "A" }, preview] }, { question: "Bad?", options: [] }],
  };
  assert.deepEqual(askedQuestions([asked("done", result)]), {
    title: "Setup",
    questions: [
      measure,
      { ...files, options: [{ label: "A", description: "" }, { label: "B", description: "", preview: "<p>b</p>" }] },
    ],
  });
});

test("askedQuestions hides once the user replied or while the call runs", () => {
  assert.equal(askedQuestions([asked("done", { options }), { role: "user", content: "Exact match" }]), null);
  assert.equal(askedQuestions([asked("running", both)]), null);
  assert.equal(askedQuestions([]), null);
});

test("askedQuestions ignores a refused call and malformed options", () => {
  assert.equal(askedQuestions([asked("done", "Not shown: send 1-8 questions")]), null);
  assert.equal(askedQuestions([asked("done", { options: [{ label: "Only one" }, { label: " " }, 3] })]), null);
  assert.equal(askedQuestions([asked("done", { questions: [{ question: "A?", options: [{ label: "x" }] }] })]), null);
  assert.deepEqual(
    askedQuestions([asked("done", { options: [{ label: " A " }, { label: "B", description: 4 }] })])?.questions[0]
      ?.options,
    [
      { label: "A", description: "" },
      { label: "B", description: "" },
    ],
  );
});

test("pickOption replaces a single pick and toggles a multi pick; Other replaces a single pick", () => {
  const empty = emptyAnswers(1)[0]!;
  assert.deepEqual(pickOption(measure, { picks: ["Exact match"], other: "x" }, "Judge model"), {
    picks: ["Judge model"],
    other: "",
  });
  const one = pickOption(files, empty, "test.csv");
  const two = pickOption(files, one, "train.csv");
  assert.deepEqual(two.picks, ["test.csv", "train.csv"]);
  assert.deepEqual(pickOption(files, two, "test.csv").picks, ["train.csv"]);
  assert.deepEqual(answerValues(files, { picks: ["test.csv", "train.csv"], other: " data.json " }), [
    "train.csv",
    "test.csv",
    "data.json",
  ]);
});

const m = (text: string) => `⟦${text}⟧`;
const sent = (message: Message): AgentMessage => {
  const { text, modelParts } = asWritten(message);
  return { role: "user", content: text, modelParts };
};

test("answersMessage uses Claude Code's format and leaves out unanswered questions", () => {
  const answers = [
    { picks: ["Judge model"], other: "" },
    { picks: ["notes.md", "train.csv"], other: "" },
  ];
  assert.equal(
    show(answersMessage(both.questions, answers)),
    `User has answered your questions: "${m("Which measure?")}"="${m("Judge model")}", "${m("Which files?")}"="${m("train.csv")}, ${m("notes.md")}". ` +
      "You can now continue with the user's answers in mind.",
  );
  assert.equal(
    show(answersMessage(both.questions, [emptyAnswers(1)[0]!, { picks: [], other: "all of them" }])),
    `User has answered your questions: "${m("Which files?")}"="all of them". You can now continue with the user's answers in mind.`,
  );
  assert.equal(answersMessage(both.questions, emptyAnswers(2)), DECLINED_ANSWER);
  assert.equal(unansweredCount(both.questions, [answers[0]!, emptyAnswers(1)[0]!]), 1);
});

test("nextUnanswered finds the next open question after a pick, and null once all have answers", () => {
  const picked = { picks: ["Exact match"], other: "" };
  const none = emptyAnswers(1)[0]!;
  assert.equal(nextUnanswered(both.questions, [picked, none], 0), 1);
  assert.equal(nextUnanswered(both.questions, [none, picked], 1), 0);
  assert.equal(nextUnanswered(both.questions, [picked, { picks: [], other: "typed" }], 0), null);
});

test("withAnswersSoFar puts the answers before the typed text, and sends the text alone with none", () => {
  assert.equal(withAnswersSoFar(both.questions, emptyAnswers(2), "Wait, why?"), "Wait, why?");
  const answers = [{ picks: ["Exact match"], other: "" }, emptyAnswers(1)[0]!];
  assert.equal(
    show(withAnswersSoFar(both.questions, answers, "Wait, why?")),
    `${show(answersMessage(both.questions, answers))}\n\nWait, why?`,
  );
});

test("the steps hold inside the questions, with no review step, and the arrows swap in RTL", () => {
  assert.equal(moveStep(0, -1, 3), 0);
  assert.equal(moveStep(1, 1, 3), 2);
  assert.equal(moveStep(2, 1, 3), 2);
  assert.equal(moveStep(0, 1, 1), 0);
  assert.deepEqual(
    ["ArrowRight", "ArrowLeft", "ArrowUp"].map((key) => [arrowStep(key, false), arrowStep(key, true)]),
    [
      [1, -1],
      [-1, 1],
      [0, 0],
    ],
  );
});

test("answeredQuestion pairs a picked answer with its question in the old shape", () => {
  const chat: AgentMessage[] = [
    asked("done", { question: "Which measure?", options }),
    { role: "user", content: "Judge model" },
  ];
  assert.deepEqual(answeredQuestion(chat, 1), {
    answers: [
      { question: "Which measure?", answer: "Judge model", options, picks: ["Judge model"], other: "" },
    ],
    note: "",
  });
});

test("answeredQuestion reads several answers and the typed text after them", () => {
  const answers = [{ picks: ["Exact match"], other: "" }, { picks: ["test.csv"], other: "a, b" }];
  const chat: AgentMessage[] = [
    asked("done", both),
    sent(withAnswersSoFar(both.questions, answers, "Also, hurry.")),
  ];
  assert.deepEqual(answeredQuestion(chat, 1), {
    answers: [
      { question: "Which measure?", answer: "Exact match", options, picks: ["Exact match"], other: "" },
      {
        question: "Which files?",
        answer: "test.csv, a, b",
        options: files.options,
        picks: ["test.csv"],
        other: "a, b",
      },
    ],
    note: "Also, hurry.",
  });
  const second: AgentMessage[] = [
    asked("done", both),
    sent(answersMessage(both.questions, [emptyAnswers(1)[0]!, answers[1]!])),
  ];
  assert.deepEqual(
    answeredQuestion(second, 1)?.answers.map(({ question, picks, other }) => ({ question, picks, other })),
    [{ question: "Which files?", picks: ["test.csv"], other: "a, b" }],
  );
});

test("answeredQuestion marks the whole label when one label plus a comma starts another", () => {
  const overlap = [{ label: "Yes" }, { label: "Yes, add tests too" }];
  const chat: AgentMessage[] = [
    asked("done", { question: "Ship it?", options: overlap }),
    { role: "user", content: "Yes, add tests too" },
  ];
  const [only] = answeredQuestion(chat, 1)!.answers;
  assert.deepEqual([only!.picks, only!.other], [["Yes, add tests too"], ""]);
  const multi = { question: "Which?", multiSelect: true, options: overlap };
  const typed = [{ picks: ["Yes"], other: "later" }];
  const message: AgentMessage = sent(answersMessage([multi, multi], [typed[0]!, { picks: ["Yes", "Yes, add tests too"], other: "" }]));
  const read = answeredQuestion([asked("done", { questions: [multi, multi] }), message], 1)!.answers;
  assert.deepEqual(
    read.map(({ picks, other }) => [picks, other]),
    [
      [["Yes"], "later"],
      [["Yes", "Yes, add tests too"], ""],
    ],
  );
});

test("answeredQuestion skips hidden messages, ignores a typed reply and marks a decline", () => {
  const hidden: AgentMessage = { role: "user", content: "note", hidden: true };
  const shown = asked("done", { question: "Which measure?", options });
  assert.deepEqual(
    answeredQuestion([shown, hidden, { role: "user", content: "Exact match" }], 2)?.answers.map((a) => a.picks),
    [["Exact match"]],
  );
  assert.equal(answeredQuestion([shown, { role: "user", content: "Something else" }], 1), null);
  assert.deepEqual(answeredQuestion([asked("done", both), { role: "user", content: DECLINED_ANSWER }], 1), {
    answers: [],
    note: "",
    declined: true,
  });
  // The same words with no questions before them are an ordinary message.
  assert.equal(answeredQuestion([{ role: "user", content: DECLINED_ANSWER }], 0), null);
  assert.equal(answeredQuestion([{ role: "user", content: "Exact match" }], 0), null);
});

test("answeredQuestion keeps a reply with an attachment as a normal message", () => {
  const image = { id: "m1", name: "a.png", kind: "image" as const, url: "blob:a" };
  const chat: AgentMessage[] = [
    asked("done", { question: "Which measure?", options }),
    { role: "user", content: "Judge model", media: [image] },
  ];
  assert.equal(answeredQuestion(chat, 1), null);
});

test("answeredQuestion splits an answer fast when many labels share a start", { timeout: 2000 }, () => {
  const many = Array.from({ length: 40 }, (_, i) => ({ label: Array(i + 1).fill("x").join(", "), description: "" }));
  const text = `${Array(40).fill("x").join(", ")}, y`;
  const question: AskedQuestion = { question: "Which?", header: "", options: many, multiSelect: true };
  const chat: AgentMessage[] = [
    asked("done", { questions: [question] }),
    sent(answersMessage([question], [{ picks: [], other: text }])),
  ];
  const [item] = answeredQuestion(chat, 1)?.answers ?? [];
  assert.equal(item?.other, "y");
  assert.equal(item?.picks.join(", "), Array(40).fill("x").join(", "));
});

test("endedQuestions reads the answers in each host's shape and never invents one", () => {
  const args = {
    questions: [
      { id: "db", question: "Which database?", options: [{ label: "Postgres" }, { label: "SQLite" }] },
      { id: "name", question: "Which name?", options: ["core", "base"] },
    ],
  };
  const answers = (result: unknown) => endedQuestions(args, result)?.items.map((item) => item.answer);
  assert.deepEqual(
    answers('User has answered your questions: "Which database?"="SQLite", "Which name?"="a, b". You can now continue.'),
    ["SQLite", "a, b"],
  );
  assert.deepEqual(answers({ answers: { db: { answers: ["Postgres"] }, name: { answers: ["core"] } } }), ["Postgres", "core"]);
  assert.deepEqual(answers({ answers: { "Which database?": "Postgres" } }), ["Postgres", ""]);
  assert.deepEqual(answers(undefined), ["", ""]);
  const lost = endedQuestions(args, "The dialog closed.");
  assert.deepEqual(lost?.items.map((item) => item.answer), ["", ""]);
  assert.equal(lost?.note, "The dialog closed.");
  assert.equal(endedQuestions(args, DECLINED_ANSWER)?.declined, true);
  assert.equal(endedQuestions({ path: "a" }, "x"), null);
});

test("endedQuestions takes a result with no answer as no answer, and a typed answer with the same words as an answer", () => {
  // The words of Claude Code 2.1.353.
  const none = "The user did not answer the questions.";
  const db = { question: "Which database?", options: [{ label: "Postgres" }, { label: "SQLite" }] };
  const files = { question: "Which files?", options: [{ label: "a.py" }, { label: "b.py" }], multiSelect: true };
  const read = (questions: unknown[], result: unknown) => {
    const ended = endedQuestions({ questions }, result);
    return [ended?.items.map((item) => item.answer), ended?.note];
  };
  assert.deepEqual(read([db], none), [[""], ""]);
  assert.deepEqual(read([db, files], none), [["", ""], ""]);
  // An empty record needs no words.
  assert.deepEqual(read([db], { answers: {} }), [[""], ""]);
  assert.deepEqual(read([db], { answers: { "Which database?": { answers: [] } } }), [[""], ""]);
  // Any other message to a list of questions is a note, not the user's words.
  assert.deepEqual(read([db], "The dialog closed."), [[""], "The dialog closed."]);
  const tail = ". You can now continue with these answers in mind.";
  // Claude Code writes "(no option selected)" only before the user's notes, so the text must stay.
  const notes = 'The user answered: "Which files?"=(no option selected) notes: the two in src. Read the answers carefully.';
  assert.deepEqual(read([files], notes), [[""], notes]);
  assert.deepEqual(
    read([db, files], `Your questions have been answered: "Which database?"="SQLite", "Which files?"=(no option selected) notes: both${tail}`),
    [["SQLite", ""], ""],
  );
  assert.deepEqual(read([db], `Your questions have been answered: "Which database?"="${none}"${tail}`), [[none], ""]);
  assert.deepEqual(read([db], { answers: { "Which database?": none } }), [[none], ""]);
  // A tool that takes one question gives the answer as its plain result.
  assert.equal(endedQuestions({ question: "Go on?", options: ["Yes", "No"] }, "Yes")?.items[0]?.answer, "Yes");
});
