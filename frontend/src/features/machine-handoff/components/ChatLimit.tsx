"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { accessLabel } from "@/features/computer-links";
import { msg } from "@/shared/lib/messages";
import { Desktop } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { PairedFields } from "@/shared/ui/paired-may";
import { useChatLimit } from "../hooks/use-chat-limit";
import { Row } from "./HandoffStatus";

/** A chat from another computer keeps the limit of that computer's link, until the user ends it. */
export function ChatLimit({ chatId, className }: { chatId: string | null; className?: string }) {
  const { limit, end } = useChatLimit(chatId);
  const [ending, setEnding] = React.useState(false);
  if (!limit) return null;
  const adopt = async () => {
    setEnding(true);
    try {
      await end();
    } catch {
      toast.error(msg("machine_handoff.action_failed"), { toastId: "machine-handoff" });
    } finally {
      setEnding(false);
    }
  };
  return (
    <div className={className}>
      <Row
        icon={<Desktop className="size-4 text-muted-foreground" aria-hidden="true" />}
        title={msg("machine_handoff.limit.title")}
        detail={msg("machine_handoff.limit.detail", { access: accessLabel(limit) })}
      >
        <PairedFields call="POST /local/engine/v1/handoff/adopt">
          <Button variant="outline" size="sm" disabled={ending} onClick={() => void adopt()}>
            {msg("machine_handoff.limit.end")}
          </Button>
        </PairedFields>
      </Row>
    </div>
  );
}
