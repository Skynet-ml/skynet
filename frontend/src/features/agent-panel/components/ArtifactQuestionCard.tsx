"use client";

import * as React from "react";

import { ARTIFACT_QUESTION_CLOSE_EVENT, ARTIFACT_QUESTION_EVENT, type ArtifactQuestion } from "@/features/artifacts";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ChatCenteredDots, CircleNotch } from "@/shared/ui/icons";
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
      <div className="flex items-start gap-2.5 border-b border-border/40 px-4 py-3">
        <span className="inline-flex size-8 shrink-0 items-center justify-center rounded-full bg-foreground/10 text-foreground/70">
          <ChatCenteredDots className="size-4" aria-hidden="true" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="text-[0.875rem] font-semibold leading-tight text-foreground">{question.title}</div>
          <div className="mt-1 text-[0.75rem] leading-snug text-muted-foreground">{question.text}</div>
          {question.detail !== undefined && (
            <pre
              dir="ltr"
              className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted px-2 py-1.5 text-start font-mono text-[0.7rem] leading-snug text-foreground"
            >
              {question.detail}
            </pre>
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
              disabled={busy !== null}
              onClick={() => void choose(choice.id)}
            >
              {busy === choice.id && <CircleNotch className="size-3.5 animate-spin" aria-hidden="true" />}
              <span dir="auto">{choice.label}</span>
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
