"use client";

import * as React from "react";

import {
  ARTIFACT_QUESTION_CLOSE_EVENT,
  ARTIFACT_QUESTION_EVENT,
  detailRows,
  type ArtifactQuestion,
} from "@/features/artifacts";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ChatCenteredDots } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import type { AgentToolCall } from "@/shared/ui/agent/types";

import { artifactCallInfo } from "./ArtifactCard";

function isQuestion(value: unknown): value is ArtifactQuestion {
  const q = value as Partial<ArtifactQuestion> | null;
  return (
    !!q &&
    typeof q.id === "string" &&
    typeof q.artifactId === "string" &&
    typeof q.title === "string" &&
    typeof q.text === "string" &&
    (q.detail === undefined || typeof q.detail === "string") &&
    Array.isArray(q.choices) &&
    typeof q.choose === "function"
  );
}

// One store for the open questions and the chat's artifact cards. A question
// shows under the last card of its artifact, so it shows once.
let questions: ArtifactQuestion[] = [];
const slots: Array<{ key: object; artifactId: string }> = [];
let version = 0;
const listeners = new Set<() => void>();

function changed(): void {
  version += 1;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const snapshot = () => version;

if (typeof window !== "undefined") {
  window.addEventListener(ARTIFACT_QUESTION_EVENT, (event) => {
    const question = (event as CustomEvent<unknown>).detail;
    if (!isQuestion(question)) return;
    // The chat shows one card of an artifact. A card that waits behind a job question, or a
    // job question that waits behind a card, shows under the user's cursor when the first
    // one closes and could get a click meant for it, so the new one is dismissed (SKY-1053).
    const isJob = (q: ArtifactQuestion) => q.id.startsWith("job:");
    if (questions.some((q) => q.artifactId === question.artifactId && q.id !== question.id && (isJob(q) || isJob(question)))) {
      void question.choose(null).catch(() => false);
      return;
    }
    questions = [...questions.filter((q) => q.id !== question.id), question];
    changed();
  });
  window.addEventListener(ARTIFACT_QUESTION_CLOSE_EVENT, (event) => {
    const id = (event as CustomEvent<unknown>).detail;
    if (typeof id === "string") removeQuestion(id);
  });
}

function removeQuestion(id: string): void {
  questions = questions.filter((q) => q.id !== id);
  changed();
}

/**
 * The open question of an artifact call's artifact, when this call's card
 * is the last card of that artifact in the chat.
 */
export function ArtifactQuestionSlot({ call }: { call: AgentToolCall }) {
  const artifactId = artifactCallInfo(call).id;
  const [key] = React.useState(() => ({}));
  React.useEffect(() => {
    if (!artifactId) return;
    slots.push({ key, artifactId });
    changed();
    return () => {
      const at = slots.findIndex((slot) => slot.key === key);
      if (at >= 0) slots.splice(at, 1);
      changed();
    };
  }, [artifactId, key]);
  React.useSyncExternalStore(subscribe, snapshot, snapshot);

  if (!artifactId) return null;
  const last = slots.findLast((slot) => slot.artifactId === artifactId);
  const question = last?.key === key ? questions.find((q) => q.artifactId === artifactId) : undefined;
  if (!question) return null;
  return <ArtifactQuestionCard key={question.id} question={question} onDone={() => removeQuestion(question.id)} />;
}

/**
 * Mark the non-ASCII characters of a line, because they can look like other
 * letters, such as a Cyrillic "р" in a path or a host (SKY-1053).
 *
 * Args:
 *   text: The line.
 *
 * Returns:
 *   The line, with each run of non-ASCII characters in a mark.
 */
function markNonAscii(text: string): React.ReactNode {
  const parts = text.split(/([^\x00-\x7f]+)/);
  if (parts.length === 1) return text;
  return parts.map((part, index) =>
    index % 2 ? (
      <mark key={index} data-non-ascii className="rounded-sm bg-amber-200 text-foreground dark:bg-amber-500/40">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

// RTL letters reorder the digits and signs around them; code and paths must show in
// the order that runs. The overflow clip keeps each row's ink inside its own row.
const LOGICAL_ORDER: React.CSSProperties = { unicodeBidi: "bidi-override", direction: "ltr" };
// A letter of a left-to-right script. In a right-to-left line, the phrases of such a
// letter show in reverse order, so "delete every row. Do not" could read "Do not ... delete".
const LTR_LETTER = /(?![\p{Script=Hebrew}\p{Script=Arabic}\p{Script=Syriac}\p{Script=Thaana}\p{Script=Nko}])\p{L}/u;
// The time a request box must show before its choices work.
const SHOW_DELAY_MS = 1000;
// The spec field of the title, as jobSpecText writes it.
const TITLE_FIELD = "title: ";

/**
 * The exact data of a question. Each line of a value sits in a bordered block
 * with its number, so its wrapped lines cannot look like a field or a new line. The user must scroll to the
 * end before the choices work.
 */
function QuestionDetail({
  detail,
  label,
  hint,
  onSeen,
}: {
  detail: string;
  label: string;
  hint: string | undefined;
  onSeen: () => void;
}) {
  const ref = React.useRef<HTMLDivElement | null>(null);
  const timer = React.useRef<number | undefined>(undefined);
  const inView = React.useRef(false);
  const [armed, setArmed] = React.useState(false);
  // A page that reloads can close its question and open another in the same place.
  // The wait stops a click meant for the old card from approving the new one. It counts
  // only while the user can see the box: a card that swaps in a background tab, or out
  // of view, must not be ready when the user comes back.
  const arm = React.useCallback(() => {
    const box = ref.current;
    const shown = !!box && box.clientHeight > 0 && inView.current && document.visibilityState === "visible";
    if (!shown) {
      window.clearTimeout(timer.current);
      timer.current = undefined;
      setArmed(false);
      return;
    }
    if (timer.current === undefined) timer.current = window.setTimeout(() => setArmed(true), SHOW_DELAY_MS);
  }, []);
  const check = React.useCallback(() => {
    const box = ref.current;
    arm();
    // A box in a hidden chat measures 0, which would count as read before the user saw it.
    if (!box || box.clientHeight === 0) return;
    if (armed && box.scrollTop + box.clientHeight >= box.scrollHeight - 2) onSeen();
  }, [onSeen, armed, arm]);
  React.useEffect(() => {
    const box = ref.current;
    if (!box) return;
    const observer = new IntersectionObserver((entries) => {
      inView.current = entries.at(-1)?.isIntersecting ?? inView.current;
      arm();
    });
    observer.observe(box);
    document.addEventListener("visibilitychange", arm);
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", arm);
      window.clearTimeout(timer.current);
    };
  }, [arm]);
  React.useLayoutEffect(() => {
    check();
    const box = ref.current;
    if (!box) return;
    // The box gets its size when the chat opens; a short request is then read in full.
    const observer = new ResizeObserver(check);
    observer.observe(box);
    return () => observer.disconnect();
  }, [check, detail]);
  return (
    <div
      ref={ref}
      dir="ltr"
      // Safari puts no scroll box in the tab order; without focus, a keyboard user could not
      // scroll to the end, and the choices would stay off.
      tabIndex={0}
      role="region"
      aria-label={label}
      aria-describedby={hint}
      onScroll={check}
      className="mt-2 max-h-48 overflow-auto rounded-md bg-muted px-2 py-1.5 text-start font-mono text-[0.7rem] leading-snug text-foreground"
    >
      {detailRows(detail).map((row, index) =>
        row.value ? (
          // Spaces at the end of a line hang and push the rest to a new visual line; only
          // the number beside each real line tells it from a wrapped part.
          <div key={index} className="flex" style={{ marginInlineStart: `${row.indent}ch` }}>
            <span data-line className="min-w-[3ch] shrink-0 select-none pe-1 text-end text-muted-foreground">
              {row.line}
            </span>
            <div
              className="min-w-0 flex-1 overflow-hidden whitespace-pre-wrap break-all border-s-2 border-foreground/30 ps-1.5"
              style={row.prose ? undefined : LOGICAL_ORDER}
            >
              {/* A prompt is prose, maybe RTL; its inner block takes its direction
                  while the border and the indent stay in place. Only a line with no
                  left-to-right letter may run right to left. */}
              {row.prose ? (
                <div dir={LTR_LETTER.test(row.text) ? "ltr" : "auto"}>{markNonAscii(row.text) || "\u00a0"}</div>
              ) : (
                markNonAscii(row.text) || "\u00a0"
              )}
            </div>
          </div>
        ) : (
          // The wrapped part starts right of a file line's "- ", so it cannot pass for one.
          <div
            key={index}
            className="overflow-hidden whitespace-pre-wrap break-all ps-[6ch] -indent-[6ch]"
            style={row.text.startsWith(TITLE_FIELD) ? undefined : LOGICAL_ORDER}
          >
            {/* The title is only the card's name, maybe in the user's own script; the
                isolate keeps its letters in their own order. */}
            {row.text.startsWith(TITLE_FIELD) ? (
              <>
                {TITLE_FIELD}
                <bdi>{row.text.slice(TITLE_FIELD.length)}</bdi>
              </>
            ) : (
              markNonAscii(row.text)
            )}
          </div>
        ),
      )}
    </div>
  );
}

/**
 * One generic question in the chat: a title, a text and its choices as
 * buttons, plus a dismiss button. A choice that fails keeps the card.
 */
export function ArtifactQuestionCard({
  question,
  onDone,
  className,
}: {
  question: Pick<ArtifactQuestion, "title" | "text" | "detail" | "choices" | "choose">;
  onDone: () => void;
  className?: string;
}) {
  const [busy, setBusy] = React.useState<string | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [seen, setSeen] = React.useState(question.detail === undefined);
  const onSeen = React.useCallback(() => setSeen(true), []);
  const hintId = React.useId();

  const choose = async (choiceId: string | null) => {
    setBusy(choiceId ?? "");
    setFailed(false);
    const ok = await question.choose(choiceId).catch(() => false);
    setBusy(null);
    if (ok) onDone();
    else setFailed(true);
  };

  return (
    <div
      role="group"
      aria-label={question.title}
      className={cn("mt-2 overflow-hidden rounded-md border border-border/50 bg-white dark:bg-card", className)}
    >
      <div className="flex items-start gap-2.5 border-b border-border/40 px-4 py-2.5">
        <span className="inline-flex size-7 shrink-0 items-center justify-center rounded-full bg-foreground/10 text-foreground/70">
          <ChatCenteredDots className="size-3.5" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[0.875rem] font-semibold leading-tight text-foreground">{question.title}</div>
          <div className="mt-1 text-[0.75rem] leading-snug text-muted-foreground">{question.text}</div>
          {question.detail !== undefined && (
            <QuestionDetail
              detail={question.detail}
              label={question.title}
              hint={seen ? undefined : hintId}
              onSeen={onSeen}
            />
          )}
          {!seen && (
            <p id={hintId} className="mt-1 text-[0.7rem] text-muted-foreground">
              {msg("artifacts.question.read_all")}
            </p>
          )}
        </div>
      </div>
      {question.choices.length > 0 && (
        <div className="flex flex-wrap gap-2 px-4 py-3">
          {question.choices.map((choice) => (
            <Button
              key={choice.id}
              type="button"
              variant="outline"
              size="sm"
              disabled={busy !== null || !seen}
              aria-busy={busy === choice.id}
              onClick={() => void choose(choice.id)}
            >
              {/* The label stays in place, so the choices beside it do not move. */}
              <span dir="auto" className={cn(busy === choice.id && "opacity-0")}>
                {choice.label}
              </span>
              {busy === choice.id && (
                <span className="absolute">
                  <Spinner className="block size-3.5" />
                </span>
              )}
            </Button>
          ))}
        </div>
      )}
      {failed && (
        <p role="alert" className="px-4 pb-2 text-[0.75rem] text-destructive">
          {msg("artifacts.question.failed")}
        </p>
      )}
      <div className="flex justify-end border-t border-border/40 px-4 py-2">
        <Button type="button" variant="ghost" size="sm" disabled={busy !== null} onClick={() => void choose(null)}>
          {msg("artifacts.question.dismiss")}
        </Button>
      </div>
    </div>
  );
}
