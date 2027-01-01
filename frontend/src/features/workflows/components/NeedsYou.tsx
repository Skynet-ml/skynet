"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import { QuestionChoices } from "@/shared/ui/agent";
import { ChatText } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Textarea } from "@/shared/ui/primitives/textarea";
import { Spinner } from "@/shared/ui/spinner";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import type { RunActions, WorkflowQuestion, WorkflowRun } from "../types";
import { Markdown } from "./parts";

/** The part at the foot of a run that waits for the user. */
function Foot({ title, children }: { title: React.ReactNode; children: React.ReactNode }) {
  const id = React.useId();
  return (
    <section
      aria-labelledby={id}
      className="max-h-[65%] shrink-0 overflow-y-auto border-t border-border bg-card"
    >
      <div className="flex flex-col gap-3 p-4">
        <h3 id={id} dir="auto" className="text-sm! font-semibold! break-words">
          {title}
        </h3>
        {children}
      </div>
    </section>
  );
}

/** One question of a run. A press on a choice is the answer. */
export function QuestionBox({
  question,
  reason,
  setReason,
  actions,
}: {
  question: WorkflowQuestion;
  reason: string;
  setReason: (reason: string) => void;
  actions: RunActions;
}) {
  const [sending, setSending] = React.useState<string | null>(null);
  const [problem, setProblem] = React.useState<{ choice: string; kind: "reason" | "send" }>();
  const box = React.useRef<HTMLTextAreaElement>(null);
  const may = usePairedMay("POST /local/engine/v1/workflows/answer");

  const answer = async (value: string) => {
    if (sending) return;
    const choice = question.choices.find((c) => c.value === value);
    const why = reason.trim();
    if (choice?.needsReason && !why) {
      setProblem({ choice: value, kind: "reason" });
      box.current?.focus();
      return;
    }
    setProblem(undefined);
    setSending(value);
    const arrived = await actions
      .answer(question.runId, question.name, value, why || undefined)
      .catch(() => false);
    setSending(null);
    if (arrived) setReason("");
    else setProblem({ choice: value, kind: "send" });
  };

  const { chatId } = question;
  return (
    <Foot title={question.title}>
      {question.body && <Markdown>{question.body}</Markdown>}
      <Textarea
        ref={box}
        dir="auto"
        rows={2}
        value={reason}
        disabled={sending !== null || !may}
        aria-label={msg("workflows.reason")}
        aria-invalid={problem?.kind === "reason" || undefined}
        placeholder={msg("workflows.reason")}
        className="min-h-16 text-sm"
        onChange={(event) => {
          setReason(event.target.value);
          if (problem?.kind === "reason") setProblem(undefined);
        }}
      />
      {problem && (
        <InlineErrorRow
          message={msg(problem.kind === "reason" ? "workflows.needs_reason" : "workflows.not_sent", {
            choice: problem.choice,
          })}
        />
      )}
      <QuestionChoices
        className="border-t-0 p-0"
        ariaLabel={question.title}
        disabled={sending !== null || !may}
        options={question.choices.map(({ value, description }) => ({
          label: value,
          description: description ?? "",
        }))}
        onSelect={(value) => void answer(value)}
      />
      <div role="status" className="empty:hidden">
        {sending && (
          <span className="flex items-center gap-2 text-xs text-muted-foreground">
            <Spinner now className="size-3.5" />
            {msg("workflows.sending", { choice: sending })}
          </span>
        )}
      </div>
      {chatId && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="self-start text-muted-foreground max-lg:min-h-11"
          onClick={() => actions.openChat(chatId)}
        >
          <ChatText aria-hidden />
          {msg("workflows.ask_first")}
        </Button>
      )}
    </Foot>
  );
}

/** Why a run is paused, and how to go on. */
export function PausedBox({ run, onResume }: { run: WorkflowRun; onResume: () => void }) {
  const may = usePairedMay("POST /local/engine/v1/workflows/resume");
  return (
    <Foot title={run.step ? msg("workflows.paused_at", { step: run.step }) : msg("workflows.state_paused")}>
      {run.detail && (
        <p dir="auto" className="text-sm break-words">
          {run.detail}
        </p>
      )}
      <p className="text-sm text-muted-foreground">
        {msg(run.retired ? "workflows.retired" : "workflows.resume_more")}
      </p>
      {!run.retired && (
        <Button type="button" className="self-start max-lg:min-h-11" disabled={!may} onClick={onResume}>
          {msg("workflows.resume")}
        </Button>
      )}
    </Foot>
  );
}
