import type { AskAnswer } from "@/shared/ui/agent/types";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { answerValues, pickOption } from "../../../shared/ui/agent/types.ts";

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

/**
 * The chat message that carries answers the CLI can no longer take: each
 * question as a quote, then its answer.
 *
 * Args:
 *   questions: The request's questions.
 *   answers: Each question's values, keyed by question id.
 *   none: The words for a question answered with no option; without it, such a question drops out.
 */
export function lateAnswerMessage(
  questions: readonly UserInputQuestion[],
  answers: Record<string, string[]>,
  none = "",
): string {
  return questions
    .flatMap((q) => {
      const answer = answers[q.id]?.join(", ") || none;
      if (!answer) return [];
      const quote = (q.question || q.header).trim().replace(/^/gm, "> ");
      return [quote === "> " ? answer : `${quote}\n${answer}`];
    })
    .join("\n\n");
}

/** Text typed under late questions carries the answers picked so far, as those cards then close. */
export function withLatePicks(
  late: readonly UserInputRequestPayload[],
  states: Record<string, { answers: AskAnswer[] }>,
  typed: string,
): string {
  const picked = late.map(({ requestId, questions }) =>
    lateAnswerMessage(questions, userInputAnswers(questions, states[requestId]?.answers ?? [])),
  );
  return [...picked, typed].filter(Boolean).join("\n\n");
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
