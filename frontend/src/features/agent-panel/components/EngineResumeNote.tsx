"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { useTurnRecovery } from "@/features/local-engine/chats";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

/**
 * Above the message box, after a turn that stopped, met a usage limit or had no folder: continue it.
 * After a worktree that could not be made: make it again. `stopped`: this page shows no running turn.
 */
export function EngineResumeNote({
  chatId,
  stopped,
  className,
}: {
  chatId: string;
  stopped: boolean;
  className?: string;
}) {
  const { recovery, reload } = useTurnRecovery(chatId);
  const may = usePairedMay("POST /local/engine/v1/turns/resume");
  const [busy, setBusy] = React.useState(false);
  const changing = React.useRef(false);

  const retryTurnId = recovery?.retryTurnId ?? null;
  // The queue above the message box has its own Resume, which continues the turn too.
  const resumes = recovery?.resumable === true && !recovery.queueHeld;
  if (!stopped || (retryTurnId === null && !resumes)) return null;

  const act = async () => {
    if (changing.current) return;
    changing.current = true;
    setBusy(true);
    try {
      await (retryTurnId === null
        ? engineCall("turns", "resume", chatId)
        : engineCall("turns", "retrySetup", chatId, retryTurnId));
    } catch {
      toast.error(msg(retryTurnId === null ? "agent.engine_resume.failed" : "agent.engine_resume.setup_retry_failed"));
    } finally {
      await reload();
      changing.current = false;
      setBusy(false);
    }
  };
  return (
    <div className={className}>
      <div role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
        <Warning className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1">
          {msg(retryTurnId === null ? "agent.engine_resume.note" : "agent.engine_resume.setup_failed")}
        </span>
        <Button type="button" variant="outline" size="xs" disabled={!may || busy} aria-busy={busy} onClick={() => void act()}>
          {msg(retryTurnId === null ? "agent.pending.resume" : "agent.engine_resume.setup_retry")}
        </Button>
      </div>
    </div>
  );
}
