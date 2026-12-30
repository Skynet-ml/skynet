"use client";

import type { ReactNode } from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { msg } from "@/shared/lib/messages";
import { useChatHandoff } from "../hooks/use-chat-handoff";
import { HandoffStatus } from "./HandoffStatus";

/** The move of the open chat above its message box. A chat that moves or moved has no message box. */
export function ChatHandoff({
  chatId,
  className,
  children,
}: {
  chatId: string | null;
  className?: string;
  children: ReactNode;
}) {
  const handoff = useChatHandoff(chatId);
  const act = (method: "retry" | "cancel") => {
    engineCall<void>("handoff", method, chatId).catch(() =>
      toast.error(msg("machine_handoff.action_failed"), { toastId: "machine-handoff" }),
    );
  };
  return (
    <>
      {handoff && (
        <div className={className}>
          <HandoffStatus
            handoff={handoff}
            onKeepHere={() => act("cancel")}
            onRetry={() => act("retry")}
            onDismiss={() => act("cancel")}
          />
        </div>
      )}
      {handoff?.phase !== "moving" && handoff?.phase !== "moved" && children}
    </>
  );
}
