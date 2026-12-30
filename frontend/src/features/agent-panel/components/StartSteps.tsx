"use client";

import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { IconSwap } from "@/shared/ui/icon-swap";
import type { StartStep, StartStepState } from "@/shared/ui/agent";
import { CheckCircle, MinusCircle, XCircle } from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { WaitProgress } from "@/shared/ui/wait-progress";

const STATE_KEYS = {
  waiting: "agent.cli.todo_status.pending",
  active: "agent.cli.todo_status.in_progress",
  done: "agent.cli.todo_status.completed",
  stopped: "agent.cli.todo_status.stopped",
  skipped: "agent.start_steps.skipped",
  failed: "agent.start_steps.failed",
} as const;

/** What a step does; the setup says if it runs the script or starts from the saved files. */
function stepText(step: StartStep): string {
  switch (step.id) {
    case "repository":
      return msg("agent.start_steps.repository");
    case "sandbox":
      return msg("agent.start_steps.sandbox");
    case "agent":
      return msg("agent.start_steps.agent");
    case "traffic":
      return msg("agent.start_steps.traffic");
    case "traffic_unknown":
      return msg("agent.start_steps.traffic_unknown");
    case "setup":
      if (step.savedCopy) return msg("agent.start_steps.setup_saved");
      return msg(step.fresh ? "agent.start_steps.setup_new" : "agent.start_steps.setup");
  }
}

function stepGlyph(state: StartStepState | "stopped") {
  if (state === "active") return <Spinner now className="size-3.5 text-foreground" />;
  if (state === "done")
    return (
      <CheckCircle aria-hidden="true" weight="fill" className="size-4 text-muted-foreground" />
    );
  if (state === "failed")
    return <XCircle aria-hidden="true" weight="fill" className="size-4 text-destructive" />;
  if (state === "skipped")
    return <MinusCircle aria-hidden="true" className="size-4 text-muted-foreground" />;
  return (
    <span
      aria-hidden="true"
      className="size-3.5 rounded-full border-[1.5px] border-muted-foreground/60"
    />
  );
}

function StepMark({ state }: { state: StartStepState | "stopped" }) {
  return <IconSwap id={state}>{stepGlyph(state)}</IconSwap>;
}

/** A setup script or a cold sandbox can take minutes, so the step at work shows its time. */
function StepWait({ step, state }: { step: StartStep; state: StartStepState | "stopped" }) {
  // `savedCopy` comes only with the end of the step, so a key with it never gets an estimate.
  const variant = step.fresh ? ":fresh" : "";
  const wait = useWait({
    key: `chat-start:${step.id}${variant}`,
    active: state === "active",
    startedAt: step.startedAt ?? null,
    // A chat can open in the middle of a step, and then nobody here saw the whole time.
    failed: step.startedAt === undefined || state !== "done",
  });
  return <WaitProgress wait={wait} label={msg("agent.start_steps.title")} className="py-1" />;
}

/**
 * How the chat's sandbox starts, step by step, above the answer.
 *
 * Args:
 *   steps: The steps in the order they run.
 *   streaming: Whether the turn goes on; without it no step can still be at work.
 */
export function StartSteps({
  steps,
  streaming,
}: {
  steps: readonly StartStep[];
  streaming: boolean;
}) {
  return (
    <ol
      aria-label={msg("agent.start_steps.title")}
      className="flex w-full min-w-0 select-text flex-col gap-1 text-[0.8125rem] leading-5"
    >
      {steps.map((step) => {
        const state = step.state === "active" && !streaming ? "stopped" : step.state;
        return (
          <li
            key={step.id}
            data-step={step.id}
            data-state={state}
            className={cn(
              "flex min-w-0 items-start gap-2",
              state === "active" || state === "failed"
                ? "text-foreground"
                : "text-muted-foreground",
            )}
          >
            <span className="flex h-5 w-4 shrink-0 items-center justify-center">
              <StepMark state={state} />
            </span>
            <div className="flex min-w-0 flex-1 flex-col gap-1">
              <span>
                {stepText(step)}
                <span className="sr-only"> ({msg(STATE_KEYS[state])})</span>
              </span>
              <StepWait step={step} state={state} />
              {step.problem && (
                <pre
                  dir="auto"
                  tabIndex={0}
                  className="max-h-56 overflow-auto whitespace-pre-wrap rounded-md border border-border/40 bg-muted/40 p-2 font-mono text-xs wrap-anywhere"
                >
                  {step.problem}
                </pre>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
