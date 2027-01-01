"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { engineCall } from "@/features/local-engine";
import { useManagedPolicy } from "@/features/managed-policy";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { useChatHandoff } from "../hooks/use-chat-handoff";
import type { Handoff } from "../types";
import { ChatLimit } from "./ChatLimit";
import { HandoffStatus as Status } from "./HandoffStatus";
import { MovedChatDialog } from "./MovedChatDialog";

function HandoffStatus({ onKeepHere, onRetry, onDismiss, ...rest }: React.ComponentProps<typeof Status>) {
  const denied = useManagedPolicy("limits.linkedEnvironments");
  const mayCancel = usePairedMay("POST /local/engine/v1/handoff/cancel");
  const mayRetry = usePairedMay("POST /local/engine/v1/handoff/retry");
  return (
    <Status
      {...rest}
      onKeepHere={denied || !mayCancel ? undefined : onKeepHere}
      onRetry={denied || !mayRetry ? undefined : onRetry}
      onDismiss={mayCancel ? onDismiss : undefined}
    />
  );
}

/** The move of the open chat above its message box. A chat that moves or moved has no message box. */
export function ChatHandoff({
  chatId,
  className,
  children,
}: {
  chatId: string | null;
  className?: string;
  children: React.ReactNode;
}) {
  const handoff = useChatHandoff(chatId);
  const [openChat, setOpenChat] = React.useState<string | null>(null);
  const phase = handoff?.phase ?? null;
  // A move that ends while the user looks at the chat opens it there. An old move waits for the button.
  const before = React.useRef<{ chatId: string | null; phase: Handoff["phase"] | null }>({ chatId, phase: null });
  React.useEffect(() => {
    const last = before.current;
    before.current = { chatId, phase };
    if (phase === "moved" && last.chatId === chatId && (last.phase === "moving" || last.phase === "waiting"))
      setOpenChat(chatId);
  }, [chatId, phase]);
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
            onOpenThere={() => setOpenChat(chatId)}
            onRetry={() => act("retry")}
            onDismiss={() => act("cancel")}
          />
        </div>
      )}
      {chatId && handoff?.phase === "moved" && (
        <MovedChatDialog
          key={chatId}
          chatId={chatId}
          machine={handoff.machine}
          open={openChat === chatId}
          onOpenChange={(open) => setOpenChat(open ? chatId : null)}
        />
      )}
      {phase !== "moving" && phase !== "moved" && (
        <>
          <ChatLimit chatId={chatId} className={className} />
          {children}
        </>
      )}
    </>
  );
}
