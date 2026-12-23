import type { AskAnswer } from "@/shared/ui/agent/types";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { answerValues, pickOption } from "../../../shared/ui/agent/types.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { automaticTurnBody } from "../../../shared/ui/agent/automatic-turn.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { modelText } from "../../../shared/ui/agent/model-marks.ts";

import type { UserInputQuestion, UserInputRequestPayload } from "./types";

// A local CLI's questions answer as T3 Code's pending user input does: one
// question at a time, the composer text is the active question's own answer,
// and the last step sends every answer at once.

/**
 * The question has an answer. A multi-select question with nothing checked
 * answers "none of these", as in T3 Code.
 */
export function inputAnswered(question: UserInputQuestion, answer: AskAnswer | undefined): boolean {
  return question.multiSelect || answerValues(question, answer).length > 0;
}

/** Every question has an answer, so the request can go. */
export function inputComplete(
  questions: readonly UserInputQuestion[],
  answers: readonly AskAnswer[],
): boolean {
  return questions.every((q, i) => inputAnswered(q, answers[i]));
}

/** Pick or toggle an option; a pick drops the question's typed answer, as in T3 Code. */
export function pickInputOption(
  question: UserInputQuestion,
  answer: AskAnswer | undefined,
  label: string,
): AskAnswer {
  return { ...pickOption(question, answer ?? { picks: [], other: "" }, label), other: "" };
}

/** Typed text answers the question at `index` and replaces its picks, as T3 Code's custom answer. */
export function withCustomAnswer(
  answers: readonly AskAnswer[],
  index: number,
  text: string,
  count: number,
): AskAnswer[] {
  return Array.from({ length: count }, (_, i) =>
    i === index ? { picks: [], other: text.trim() } : (answers[i] ?? { picks: [], other: "" }),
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
): number | "submit" {
  if (step < questions.length - 1) return step + 1;
  if (inputComplete(questions, answers)) return "submit";
  return Math.max(
    0,
    questions.findIndex((q, i) => !inputAnswered(q, answers[i])),
  );
}

/** The answers a local CLI's question request sends: each question's values, keyed by question id. */
export function userInputAnswers(
  questions: readonly UserInputQuestion[],
  answers: readonly AskAnswer[],
): Record<string, string[]> {
  return Object.fromEntries(questions.map((q, i) => [q.id, answerValues(q, answers[i])]));
}

/** The question as a quote; one with no words quotes `choose`, as its card shows. */
function quoted(question: UserInputQuestion, choose: string): string {
  const words = (question.question || question.header).trim() || choose;
  return words
    .split(/\r\n|[\n\r\u2028\u2029]/)
    .map((line) => `> ${modelText(line)}`)
    .join("\n");
}

/**
 * The chat message that carries answers the CLI can no longer take: each
 * question as a quote, then its answer.
 *
 * Args:
 *   questions: The request's questions.
 *   answers: Each question's values, keyed by question id.
 *   choose: The words for a question that has none.
 *   none: The words for a question answered with no option; without it, such a question drops out.
 */
export function lateAnswerMessage(
  questions: readonly UserInputQuestion[],
  answers: Record<string, string[]>,
  choose: string,
  none = "",
): string {
  return questions
    .flatMap((q) => {
      const values = answers[q.id] ?? [];
      const answer = values
        .map((value) => (q.options.some((option) => option.label === value) ? modelText(value) : value))
        .join(", ");
      if (!answer) return none ? [`${quoted(q, choose)}\n${none}`] : [];
      return [`${quoted(q, choose)}\n${answer}`];
    })
    .join("\n\n");
}

/**
 * A message can carry the picks of late questions. A slash command and the app's own automatic turn work
 * only at the start of a message, so each goes alone and the cards stay. A second slash makes it a path.
 */
export function carriesPicks(message: string): boolean {
  return !/^\s*\/[^\s/]+(\s|$)/.test(message) && automaticTurnBody(message) === null;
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
  text: string,
  choose: string,
  typed = false,
): string {
  if (!carriesPicks(text)) return text;
  const picked = late.map(({ requestId, questions }) =>
    lateAnswerMessage(questions, userInputAnswers(questions, states[requestId]?.answers ?? []), choose),
  );
  const state = late[0] && states[late[0].requestId];
  const step = state?.step ?? 0;
  const shown = late[0]?.questions[step];
  const names = typed && shown && text && !answerValues(shown, state?.answers[step]).length;
  return [...picked, names ? `${quoted(shown, choose)}\n${text}` : text].filter(Boolean).join("\n\n");
}

/**
 * The CLI question whose card shows, or null. An open edit of an earlier
 * message hides the card, and the composer then sends a normal message.
 *
 * Args:
 *   pending: The chat's pending CLI questions, oldest first.
 *   editing: The user edits an earlier message.
 */
export function shownInput(
  pending: readonly UserInputRequestPayload[],
  editing: boolean,
): UserInputRequestPayload | null {
  return editing ? null : (pending[0] ?? null);
}
