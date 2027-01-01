"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import { forceStopEngineChat, knownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { StopState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";

const READ_MS = 2_000;
const working = (chatId: string) =>
  ["starting", "running", "waiting"].includes(knownEngineChat(chatId)?.status ?? "");

/**
 * Above the message box, after the user stopped a turn that its CLI does not end.
 * `stopped`: this page shows no running turn, so a chat that the engine still works on was stopped here.
 */
export function ForceStopNote({
  chatId,
  stopped,
  className,
}: {
  chatId: string;
  stopped: boolean;
  className?: string;
}) {
  const works = React.useSyncExternalStore(onEngineChats, () => working(chatId), () => false);
  const mayStop = usePairedMay("POST /local/engine/v1/turns/forceStop");
  const ask = stopped && works && mayStop;
  const [turnId, setTurnId] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (!ask) return;
    let ended = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      try {
        const stop = await engineCall<StopState | null>("turns", "stopState", chatId);
        if (!ended) setTurnId(stop?.state === "unresponsive" ? stop.turnId : null);
      } catch {
        // The next read asks again.
      }
      if (!ended) timer = setTimeout(() => void read(), READ_MS);
    };
    void read();
    return () => {
      ended = true;
      clearTimeout(timer);
      setTurnId(null);
    };
  }, [ask, chatId]);

  if (!ask || turnId === null) return null;
  const force = async () => {
    setBusy(true);
    if (await forceStopEngineChat(chatId, turnId)) setTurnId(null);
    setBusy(false);
  };
  return (
    <div className={className}>
      <div role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
        <Warning className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="min-w-0 flex-1">{msg("agent.force_stop.note")}</span>
        <Button type="button" variant="outline" size="xs" disabled={busy} aria-busy={busy} onClick={() => void force()}>
          {msg("agent.force_stop.action")}
        </Button>
      </div>
    </div>
  );
}
