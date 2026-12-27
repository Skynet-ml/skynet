import type {
  AgentMessage,
  AnsweredItem,
  AskAnswer,
  AskedQuestion,
  QuestionChoice,
} from "@/shared/ui/agent/types";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { answerValues, unansweredCount } from "../../../shared/ui/agent/types.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { asMessage, byModel, joinWritten, type Message } from "../../../shared/ui/agent/model-parts.ts";

// The picker's own rules live beside its types, where the shared picker reads them.
export {
  answerValues,
  arrowStep,
  emptyAnswers,
  moveStep,
  nextUnanswered,
  pickOption,
  unansweredCount,
  // @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
} from "../../../shared/ui/agent/types.ts";

export const ASK_USER_TOOL = "ask_user";

/** What the agent gets when the user cancels the questions (Claude Code's wording). */
export const DECLINED_ANSWER = "User declined to answer questions";
const ANSWERS_HEAD = "User has answered your questions: ";
const ANSWERS_TAIL = ". You can now continue with the user's answers in mind.";

/** The questions one `ask_user` call showed, with its optional title. */
export interface AskedSet {
  title: string;
  questions: AskedQuestion[];
}

export type { AnsweredItem };

/** Read the labelled options of one question; a label is required, the rest is optional. */
function readOptions(raw: unknown): QuestionChoice[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item): QuestionChoice[] => {
    if (!item || typeof item !== "object") return [];
    const { label, description, preview } = item as Record<string, unknown>;
    if (typeof label !== "string" || !label.trim()) return [];
    const option: QuestionChoice = {
      label: label.trim(),
      description: typeof description === "string" ? description.trim() : "",
    };
    if (typeof preview === "string" && preview.trim()) option.preview = preview.trim();
    return [option];
  });
}

/** Read one question; null when it offers fewer than two answers. */
function readQuestion(raw: unknown): AskedQuestion | null {
  if (!raw || typeof raw !== "object") return null;
  const { question, header, options, multiSelect } = raw as Record<string, unknown>;
  const read = readOptions(options);
  if (read.length < 2) return null;
  return {
    question: typeof question === "string" ? question.trim() : "",
    header: typeof header === "string" ? header.trim() : "",
    options: read,
    multiSelect: multiSelect === true,
  };
}

/** The questions an assistant message showed, or null when it asked none. */
function shownQuestions(message: AgentMessage | undefined): AskedSet | null {
  if (message?.role !== "assistant") return null;
  const call = [...(message.toolCalls ?? [])]
    .reverse()
    .find((c) => c.tool === ASK_USER_TOOL && c.status === "done");
  const result = call?.payload?.result;
  if (!result || typeof result !== "object") return null;
  const { questions, title } = result as Record<string, unknown>;
  // A result stored before SKY-1198 is one `{question, options}`.
  const raw = Array.isArray(questions) ? questions : [result];
  const read = raw.flatMap((item) => readQuestion(item) ?? []);
  if (!read.length) return null;
  return { title: typeof title === "string" ? title.trim() : "", questions: read };
}

/**
 * The questions that ended the chat, or null once the user replied, the turn
 * still runs, or the turn asked nothing.
 */
export function askedQuestions(messages: readonly AgentMessage[]): AskedSet | null {
  return shownQuestions(messages[messages.length - 1]);
}

/**
 * The message the agent gets, in Claude Code's format. Unanswered questions
 * are left out; with no answer at all the user declined.
 */
export function answersMessage(questions: readonly AskedQuestion[], answers: readonly AskAnswer[]): Message {
  const pairs = questions.flatMap((q, i) => {
    const values = answerValues(q, answers[i]).map((v) => (q.options.some((o) => o.label === v) ? byModel(v) : v));
    return values.length ? [joinWritten(['"', byModel(q.question), '"="', joinWritten(values, ", "), '"'])] : [];
  });
  return pairs.length ? asMessage(joinWritten([ANSWERS_HEAD, joinWritten(pairs, ", "), ANSWERS_TAIL])) : DECLINED_ANSWER;
}

/** A message typed in the composer while questions show: the answers so far, then the text. */
export function withAnswersSoFar(
  questions: readonly AskedQuestion[],
  answers: readonly AskAnswer[],
  typed: Message,
): Message {
  if (unansweredCount(questions, answers) === questions.length) return typed;
  return asMessage(joinWritten([answersMessage(questions, answers), typed], "\n\n"));
}

/**
 * One answered question with its options, the picked labels and the typed
 * rest, split from the sent text as `answerValues` joined it.
 */
function answeredItem(question: AskedQuestion, answer: string): AnsweredItem {
  const { picks, other } = splitAnswer(
    question.options.map((o) => o.label),
    answer,
    0,
  );
  return { question: question.question, answer, options: question.options, picks, other };
}

/**
 * Split `text` into labels from `labels[from:]`, in option order, and the
 * typed rest. A split that uses all the text wins, since one label plus ", "
 * can start another ("Yes" and "Yes, add tests too"); else the shortest rest.
 */
function splitAnswer(
  labels: readonly string[],
  text: string,
  from: number,
  // The model writes the labels, so many can share a start. Each (from, rest) pair is
  // split once, which keeps the search polynomial.
  seen = new Map<string, { picks: string[]; other: string }>(),
): { picks: string[]; other: string } {
  const key = `${from}:${text.length}`;
  const known = seen.get(key);
  if (known) return known;
  let best = { picks: [] as string[], other: text };
  for (let i = from; i < labels.length; i++) {
    const label = labels[i]!;
    if (text === label) {
      best = { picks: [label], other: "" };
      break;
    }
    if (!text.startsWith(`${label}, `)) continue;
    const tail = splitAnswer(labels, text.slice(label.length + 2), i + 1, seen);
    const found = { picks: [label, ...tail.picks], other: tail.other };
    if (!found.other) {
      best = found;
      break;
    }
    if (found.other.length < best.other.length) best = found;
  }
  seen.set(key, best);
  return best;
}

/** Read the answers out of a message built by `answersMessage`, or null when it is not one. */
function parseAnswers(
  text: string,
  questions: readonly AskedQuestion[],
): { answers: AnsweredItem[]; note: string } | null {
  if (!text.startsWith(ANSWERS_HEAD)) return null;
  let rest = text.slice(ANSWERS_HEAD.length);
  const answers: AnsweredItem[] = [];
  let from = 0;
  for (;;) {
    const index = questions.findIndex((q, k) => k >= from && rest.startsWith(`"${q.question}"="`));
    if (index < 0) return null;
    rest = rest.slice(questions[index]!.question.length + 4);
    // An answer ends where the next answered question or the closing sentence starts.
    const ends = [
      ...questions.slice(index + 1).map((q) => ({ at: rest.indexOf(`", "${q.question}"="`), skip: 3 })),
      { at: rest.indexOf(`"${ANSWERS_TAIL}`), skip: 1 + ANSWERS_TAIL.length },
    ].filter((end) => end.at >= 0);
    if (!ends.length) return null;
    const end = ends.reduce((a, b) => (b.at < a.at ? b : a));
    answers.push(answeredItem(questions[index]!, rest.slice(0, end.at)));
    const last = end.skip !== 3;
    rest = rest.slice(end.at + end.skip);
    if (last) break;
    from = index + 1;
  }
  if (rest && !rest.startsWith("\n\n")) return null;
  return { answers, note: rest.slice(2) };
}

/**
 * The questions a user message answers through the picker, as Claude Code
 * shows them after the answers; null for a typed reply, or a reply with
 * attachments, because the card cannot show them. A decline has no answers
 * and `declined` set, so the transcript shows it in the user's language.
 */
export function answeredQuestion(
  messages: readonly AgentMessage[],
  userIndex: number,
): { answers: AnsweredItem[]; note: string; declined?: boolean } | null {
  const reply = messages[userIndex];
  if (reply?.role !== "user" || reply.media?.length) return null;
  let before = userIndex - 1;
  while (before >= 0 && messages[before]?.hidden) before--;
  const shown = shownQuestions(messages[before]);
  if (!shown) return null;
  const text = reply.content.trim();
  if (text === DECLINED_ANSWER) return { answers: [], note: "", declined: true };
  const parsed = parseAnswers(text, shown.questions);
  if (parsed) return parsed;
  // Before SKY-1198 a pick sent the bare label of the one question.
  const [only] = shown.questions;
  if (shown.questions.length !== 1 || !only?.question) return null;
  if (!only.options.some((o) => o.label === text)) return null;
  return { answers: [answeredItem(only, text)], note: "" };
}

/** The answer to one question out of an `answers` record: a text, a list, or Codex's `{answers: [...]}`. */
function recordedAnswer(answers: unknown, keys: readonly unknown[]): string {
  if (!answers || typeof answers !== "object") return "";
  for (const key of keys) {
    if (typeof key !== "string" || !Object.hasOwn(answers, key)) continue;
    const value = (answers as Record<string, unknown>)[key];
    const list = value && typeof value === "object" && "answers" in value ? value.answers : value;
    if (typeof list === "string") return list.trim();
    if (Array.isArray(list)) return list.filter((v) => typeof v === "string").join(", ");
  }
  return "";
}

/**
 * Claude Code's result for a questions call that got no answers (read in 2.1.332 to 2.1.353). The
 * CLI gives no other sign of it. A typed answer always stands after its question, so the same words
 * from the user stay an answer.
 */
const NO_ANSWERS = "The user did not answer the questions.";

/** Claude Code's text after a question that got notes and no picked option. The notes come after it. */
const NOTHING_PICKED = "=(no option selected)";

/** The answer to one question out of a CLI's `"question"="answer"` text. */
function writtenAnswer(body: string, question: string, others: readonly string[]): string {
  const start = body.indexOf(`"${question}"="`);
  if (start < 0) return "";
  const rest = body.slice(start + question.length + 4);
  // An answer ends at the next question, at the notes Claude Code adds, or at the closing sentence.
  const ends = [
    ...others.flatMap((q) => [`", "${q}"="`, `", "${q}"${NOTHING_PICKED}`].map((next) => rest.indexOf(next))),
    rest.indexOf('" selected preview:'),
    rest.indexOf('" user notes:'),
    rest.indexOf('". You can now continue'),
    rest.indexOf('". Read the answers carefully'),
  ].filter((at) => at >= 0);
  return rest.slice(0, ends.length ? Math.min(...ends) : Math.max(rest.lastIndexOf('"'), 0)).trim();
}

/**
 * Read a CLI's own question call with the answers it got.
 *
 * Args:
 *   args: The call's arguments: `questions`, or one `question` with its `options`.
 *   result: The call's result: Claude Code's answer text, or a record with `answers`.
 *
 * Returns:
 *   Each question with its answer ("" for none), whether the user declined, and any
 *   result text that gives no answer; null when the call asks no question.
 */
export function endedQuestions(
  args: Record<string, unknown>,
  result: unknown,
): { items: AnsweredItem[]; declined: boolean; note: string } | null {
  const raw: unknown[] = Array.isArray(args.questions) ? args.questions : [args];
  const asked = raw.flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const { question, options, id, header } = item as Record<string, unknown>;
    if (typeof question !== "string" || !question.trim()) return [];
    // Some CLIs give an option as its bare label.
    const labelled = Array.isArray(options)
      ? options.map((o: unknown) => (typeof o === "string" ? { label: o } : o))
      : [];
    return [{ raw: question, options: readOptions(labelled), keys: [question, id, header] }];
  });
  if (!asked.length) return null;
  const body = typeof result === "string" ? result.trim() : "";
  const record = result && typeof result === "object" ? (result as Record<string, unknown>).answers : undefined;
  const items = asked.map(({ raw: question, options, keys }) => {
    const answer =
      recordedAnswer(record, keys) ||
      recordedAnswer(args.answers, keys) ||
      writtenAnswer(
        body,
        question,
        asked.map((q) => q.raw).filter((q) => q !== question),
      );
    return answeredItem({ question: question.trim(), header: "", options, multiSelect: false }, answer);
  });
  const declined = body.startsWith(DECLINED_ANSWER);
  const answered = items.some((item) => item.answer);
  // The plain result of a call that takes one question is its answer. A call that takes a list pairs
  // each answer with its question, so its plain result is a message.
  if (!answered && !declined && body && !Array.isArray(args.questions)) {
    const only = asked[0]!;
    return {
      items: [answeredItem({ question: only.raw.trim(), header: "", options: only.options, multiSelect: false }, body)],
      declined,
      note: "",
    };
  }
  // The row's "No answer" already says `NO_ANSWERS`.
  return { items, declined, note: answered || declined || body === NO_ANSWERS ? "" : body };
}
