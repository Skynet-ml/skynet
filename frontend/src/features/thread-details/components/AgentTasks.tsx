import * as React from "react";

import type { ChatStreamEvents } from "@/features/local-engine/chat-stream";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { CaretDown, CheckCircle } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";

import { stepTime } from "../lib/step-time";

export type AgentTask = ChatStreamEvents["todo_update"]["steps"][number];

function Mark({ status, working }: { status: AgentTask["status"]; working: boolean }) {
  if (status === "completed")
    return <CheckCircle aria-hidden="true" weight="fill" className="size-3.5 text-muted-foreground" />;
  if (status === "in_progress" && working) return <Spinner now className="size-3" />;
  return <span aria-hidden="true" className="size-3 rounded-full border-[1.5px] border-current opacity-60" />;
}

/** The agent's to-do list: the step it is at, and all steps after a click. */
export function AgentTasks({
  steps,
  working,
  className,
}: {
  steps: readonly AgentTask[];
  /** The agent works now. A step that a stopped agent left open does not spin. */
  working: boolean;
  /** The look of the button that opens the list. */
  className: string;
}) {
  const [open, setOpen] = React.useState(false);
  const listId = React.useId();
  const done = steps.filter((step) => step.status === "completed").length;
  const current =
    steps.find((step) => step.status === "in_progress") ?? steps.find((step) => step.status === "pending");
  return (
    <>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={listId}
        onClick={() => setOpen(!open)}
        className={className}
      >
        <CaretDown
          className={cn("size-3.5 shrink-0 text-muted-foreground", !open && "-rotate-90 rtl:rotate-90")}
          aria-hidden="true"
        />
        <bdi className="min-w-0 flex-1 truncate">{current?.step ?? msg("chat_details.tasks_done")}</bdi>
        <span dir="ltr" className="shrink-0 text-xs text-muted-foreground tabular-nums">
          {done}/{steps.length}
        </span>
      </button>
      {open && (
        <ul id={listId} className="flex flex-col">
          {steps.map(({ step, status, duration_ms }, index) => (
            <li key={index} className="flex min-w-0 items-start gap-2 px-2 py-1 text-sm">
              <span className="flex h-5 w-3.5 shrink-0 items-center justify-center">
                <Mark status={status} working={working} />
              </span>
              <span className="sr-only">
                {msg(
                  status === "in_progress" && !working
                    ? "agent.cli.todo_status.stopped"
                    : `agent.cli.todo_status.${status}`,
                )}
              </span>
              <bdi className={cn("min-w-0 flex-1 break-words", status === "completed" && "text-muted-foreground")}>
                {step}
              </bdi>
              {duration_ms !== undefined && (
                <bdi className="shrink-0 text-xs leading-5 text-muted-foreground tabular-nums">
                  {stepTime(duration_ms)}
                </bdi>
              )}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
