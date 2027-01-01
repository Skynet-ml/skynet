import type { AskAnswer } from "@/shared/ui/agent/types";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { answerValues, pickOption } from "../../../shared/ui/agent/types.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { automaticTurnBody } from "../../../shared/ui/agent/automatic-turn.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { asMessage, asWritten, byModel, changed, joinWritten, typedCommand, type Message, type Written } from "../../../shared/ui/agent/model-parts.ts";

import type { UserInputQuestion, UserInputRequestPayload } from "./types";

// A local CLI's questions answer as T3 Code's pending user input does: one
// question at a time, the composer text is the active question's own answer,
// and the last step sends every answer at once.

const NO_FILES: ReadonlySet<string> = new Set();

/**
 * The question has an answer. A multi-select question with nothing checked
 * answers "none of these", as in T3 Code. An optional one can stay empty, and
 * only the card's buttons answer a `confirm` one. Files alone are an answer:
 * `attached` holds the ids of the questions that have some.
 */
export function inputAnswered(
  question: UserInputQuestion,
  answer: AskAnswer | undefined,
  attached = NO_FILES,
): boolean {
  if (question.confirm) return false;
  return (
    question.multiSelect ||
    question.optional === true ||
    attached.has(question.id) ||
    answerValues(question, answer).length > 0
  );
}

/** The answer id of an MCP form's own buttons, as `ACTION` in the backend's `elicitation.py`. */
const ACTION_ID = "$action";

/** The answers for a press on an MCP form's own button: one entry more than the questions, with the action. */
export function inputAction(questions: readonly UserInputQuestion[], action: "accept" | "decline"): AskAnswer[] {
  return [...questions.map(() => ({ picks: [], other: "" })), { picks: [action], other: "" }];
}

/** Every question has an answer, so the request can go. */
export function inputComplete(
  questions: readonly UserInputQuestion[],
  answers: readonly AskAnswer[],
  attached = NO_FILES,
): boolean {
  return questions.every((q, i) => inputAnswered(q, answers[i], attached));
}

/** The question takes no more picks, as in T3 Code; a checked option can still be cleared. */
export function atPickLimit(question: UserInputQuestion, answer: AskAnswer | undefined): boolean {
  return (
    question.multiSelect &&
    question.maxSelections !== undefined &&
    (answer?.picks.length ?? 0) >= question.maxSelections
  );
}

/** Pick or toggle an option; a pick drops the question's typed answer, as in T3 Code. */
export function pickInputOption(
  question: UserInputQuestion,
  answer: AskAnswer | undefined,
  label: string,
): AskAnswer {
  if (answer && atPickLimit(question, answer) && !answer.picks.includes(label)) return answer;
  return { ...pickOption(question, answer ?? { picks: [], other: "" }, label), other: "" };
}

/** Typed text answers the question at `index` and replaces its picks, as T3 Code's custom answer. */
export function withCustomAnswer(
  answers: readonly AskAnswer[],
  index: number,
  message: Message,
  count: number,
): AskAnswer[] {
  const { text, modelParts } = asWritten(changed(message, (whole) => whole.trim()));
  const answer = { picks: [], other: text, ...(modelParts.length ? { otherParts: modelParts } : {}) };
  return Array.from({ length: count }, (_, i) =>
    i === index ? answer : (answers[i] ?? { picks: [], other: "" }),
  );
}

/**
 * The step after the question at `step`: the next question, or `"submit"` on
 * the last one when every question has an answer. A last step with an open
 * question goes back to the first open one.
 */
export function advanceInput(
  questions: readonly UserInputQuestion[],
  answers: readonly AskAnswer[],
  step: number,
  attached = NO_FILES,
): number | "submit" {
  if (step < questions.length - 1) return step + 1;
  if (inputComplete(questions, answers, attached)) return "submit";
  return Math.max(
    0,
    questions.findIndex((q, i) => !inputAnswered(q, answers[i], attached)),
  );
}

/** The answers a local CLI's question request sends: each question's values, keyed by question id. */
export function userInputAnswers(
  questions: readonly UserInputQuestion[],
  answers: readonly AskAnswer[],
): Record<string, Message[]> {
  const action = answers[questions.length];
  if (action) return { [ACTION_ID]: action.picks };
  return Object.fromEntries(
    questions.map((q, i) => {
      const { other = "", otherParts } = answers[i] ?? {};
      const own = (value: string) => (otherParts && value === other ? { text: value, modelParts: otherParts } : value);
      return [q.id, answerValues(q, answers[i]).map(own)];
    }),
  );
}

/** The question as a quote; one with no words quotes `choose`, as its card shows. */
function quoted(question: UserInputQuestion, choose: string): Written {
  const words = (question.question || question.header).trim() || choose;
  return joinWritten(
    words.split(/\r\n|[\n\r\u2028\u2029]/).map((line) => joinWritten(["> ", byModel(line)])),
    "\n",
  );
}

/**
 * The chat message that carries answers the CLI can no longer take: each
 * question as a quote, then its answer. The answers to an MCP server's form
 * are only for that server, so they drop out.
 *
 * Args:
 *   questions: The request's questions.
 *   answers: Each question's values, keyed by question id.
 *   choose: The words for a question that has none.
 *   none: The words for a question answered with no option; without it, such a question drops out.
 */
export function lateAnswerMessage(
  questions: readonly UserInputQuestion[],
  answers: Record<string, Message[]>,
  choose: string,
  none = "",
): Message {
  const parts = questions.flatMap((q) => {
    if (q.skippable) return [];
    const answer = joinWritten(
      (answers[q.id] ?? []).map((value) =>
        typeof value === "string" && q.options.some((option) => option.label === value) ? byModel(value) : value,
      ),
      ", ",
    );
    if (!answer.text && !none) return [];
    return [joinWritten([quoted(q, choose), answer.text ? answer : none], "\n")];
  });
  return asMessage(joinWritten(parts, "\n\n"));
}

/**
 * A message can carry the picks of late questions. A slash command that the user wrote and the app's own automatic turn work
 * only at the start of a message, so each goes alone and the cards stay. A second slash makes it a path.
 */
export function carriesPicks(message: Message): boolean {
  const written = asWritten(message);
  return !typedCommand(written) && automaticTurnBody(written.text) === null;
}

/**
 * A message sent under late questions carries the answers picked so far, as those cards then close.
 * A message that `carriesPicks` refuses goes alone.
 *
 * Args:
 *   late: The late questions, the one on screen first.
 *   states: Each card's answers and step, by request id.
 *   text: The message.
 *   choose: The words for a question that has none.
 *   typed: The user typed the text under the card, so it answers the question on screen if that is open.
 */
export function withLatePicks(
  late: readonly UserInputRequestPayload[],
  states: Record<string, { answers: AskAnswer[]; step: number }>,
  text: Message,
  choose: string,
  typed = false,
): Message {
  if (!carriesPicks(text)) return text;
  const picked = late.map(({ requestId, questions }) =>
    lateAnswerMessage(questions, userInputAnswers(questions, states[requestId]?.answers ?? []), choose),
  );
  const state = late[0] && states[late[0].requestId];
  const step = state?.step ?? 0;
  const shown = late[0]?.questions[step];
  const names = typed && shown && asWritten(text).text && !answerValues(shown, state?.answers[step]).length;
  const pieces = [...picked, names ? joinWritten([quoted(shown, choose), text], "\n") : text];
  return asMessage(joinWritten(pieces.filter((piece) => asWritten(piece).text), "\n\n"));
}
