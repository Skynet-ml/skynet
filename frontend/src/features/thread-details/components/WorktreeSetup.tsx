import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { useWorktreeProgress } from "@/features/local-engine/files";
import type { WorktreeSetupProgress, WorktreeSetupStage } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { Check, Minus, WarningCircle, X } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Spinner } from "@/shared/ui/spinner";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

import { stepTime } from "../lib/step-time";

/** T3 Code shows this many of the script's last lines. */
const OUTPUT_LINES = 4;

function StageIcon({ status }: { status: WorktreeSetupStage["status"] }) {
  if (status === "running") return <Spinner now className="size-3" />;
  if (status === "pending")
    return <span aria-hidden="true" className="size-3 rounded-full border-[1.5px] border-current opacity-60" />;
  const Mark = { done: Check, skipped: Minus, warning: WarningCircle, failed: X }[status];
  return <Mark aria-hidden="true" className="size-3.5" />;
}

function Time({ start, end, now }: { start: string | null; end: string | null; now: number }) {
  const ms = (end ? Date.parse(end) : now) - Date.parse(start ?? "");
  if (!Number.isFinite(ms)) return null;
  return <bdi className="shrink-0 text-xs text-muted-foreground tabular-nums">{stepTime(Math.max(0, ms))}</bdi>;
}

function Stage({ stage, setup, now }: { stage: WorktreeSetupStage; setup: WorktreeSetupProgress; now: number }) {
  const { id, status, percent, detail, tail } = stage;
  const output =
    id === "setup-script" && tail.length > 0 && (status === "failed" || status === "running")
      ? tail.slice(-OUTPUT_LINES)
      : null;
  const note =
    id === "checkout" && status === "running" && percent !== null
      ? `${percent}%`
      : // The detail of a failed stage is a raw error, and that of a skipped one is an English word.
        status === "running" || status === "done"
        ? detail
        : null;
  return (
    <li>
      <div
        data-setup-stage={id}
        data-setup-status={status}
        className={cn(
          "flex min-w-0 items-center gap-2 px-2 py-1 text-sm text-muted-foreground",
          status === "failed" && "text-destructive",
          status === "warning" && "text-[var(--warning)]",
          status === "pending" && "opacity-60",
        )}
      >
        <span className="flex w-3.5 shrink-0 items-center justify-center">
          <StageIcon status={status} />
        </span>
        <bdi className="min-w-0 flex-1 truncate">
          {(id === "setup-script" && setup.scriptName) || msg(`chat_details.setup.stage.${id}`)}
        </bdi>
        <span className={status === "skipped" ? "shrink-0 text-xs" : "sr-only"}>
          {msg(`chat_details.setup.status.${status}`)}
        </span>
        {note && (
          <span dir="ltr" className="max-w-1/2 min-w-0 truncate text-xs text-muted-foreground tabular-nums">
            {note}
          </span>
        )}
        {status !== "pending" && status !== "skipped" && (
          <Time start={stage.startedAt} end={stage.endedAt ?? setup.endedAt} now={now} />
        )}
      </div>
      {output && (
        <pre
          dir="ltr"
          className={cn(
            "mx-2 mb-1 overflow-hidden border border-border bg-muted/40 px-2 py-1 font-mono text-xs text-muted-foreground",
            status === "failed" && "border-destructive/30 text-destructive",
          )}
        >
          {output.join("\n")}
        </pre>
      )}
    </li>
  );
}

/** The making of the chat's worktree, stage by stage, with a button that stops it. */
export function WorktreeSetup({ chatId, shown }: { chatId: string; shown: boolean }) {
  const setup = useWorktreeProgress(chatId);
  const [stopping, setStopping] = React.useState(false);
  const [now, setNow] = React.useState(Date.now);
  const running = setup?.phase === "running";
  const may = usePairedMay("POST /local/engine/v1/worktrees/cancelSetup");
  React.useEffect(() => {
    if (!running || !shown) return;
    const tick = () => setNow(Date.now());
    tick();
    const timer = setInterval(tick, 1_000);
    return () => clearInterval(timer);
  }, [running, shown]);
  const stageFailed = setup?.stages.some((stage) => stage.status === "failed");
  // As in T3 Code, a finished setup stays only when one of its stages failed.
  if (!setup || (setup.phase === "done" && !stageFailed)) return null;
  const stop = async () => {
    setStopping(true);
    try {
      // False when the setup ended first. The next state then says how.
      await engineCall<boolean>("worktrees", "cancelSetup", chatId);
    } catch {
      toast.error(msg("chat_details.stop_setup_failed"));
    } finally {
      setStopping(false);
    }
  };
  const title = {
    running: "local_engine.worktree.making",
    done: "chat_details.setup.script_failed",
    failed: "local_engine.worktree.failed",
    cancelled: "local_engine.worktree.cancelled",
  } as const;
  return (
    <div>
      <div className="flex min-w-0 items-center gap-2 px-2 py-1 text-sm text-muted-foreground">
        {running && <Spinner now />}
        <span role={running ? "status" : "alert"} className="min-w-0 flex-1">
          {msg(title[setup.phase])}
        </span>
        <Time start={setup.startedAt} end={setup.endedAt} now={now} />
      </div>
      <ul className="flex flex-col">
        {setup.stages.map((stage) => (
          <Stage key={stage.id} stage={stage} setup={setup} now={now} />
        ))}
      </ul>
      {running && (
        <Button type="button" variant="ghost" size="xs" disabled={stopping || !may} onClick={() => void stop()}>
          {msg("chat_details.stop_setup")}
        </Button>
      )}
    </div>
  );
}
