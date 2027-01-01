"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { engineCall } from "@/features/local-engine";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import { useManagedPolicy } from "@/features/managed-policy";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { Button } from "@/shared/ui/primitives/button";
import { openMove } from "../lib/open-move";
import { HandoffMenuItem } from "./HandoffMenuItem";

/** True when the engine has a linked computer to move a chat to, and the organization allows it. */
function useMoveOffered(): boolean {
  const denied = useManagedPolicy("limits.linkedEnvironments");
  const mayMove = usePairedMay("POST /local/engine/v1/handoff/start");
  const [linked, setLinked] = React.useState(false);
  React.useEffect(() => {
    let gone = false;
    engineCall<boolean>("handoff", "linked").then(
      (answer) => {
        if (!gone) setLinked(answer);
      },
      () => {},
    );
    return () => {
      gone = true;
    };
  }, []);
  return linked && !denied && mayMove;
}

function Item({ chat }: { chat: string }) {
  if (!useMoveOffered()) return null;
  return (
    <PopoverPrimitive.Close asChild>
      <HandoffMenuItem onClick={() => openMove(chat)} />
    </PopoverPrimitive.Close>
  );
}

/** The same offer as a small button, for a popover that lists chats of the engine. */
export function ChatMoveButton({ chat }: { chat: string }) {
  if (!useMoveOffered()) return null;
  return (
    <PopoverPrimitive.Close asChild>
      <Button type="button" variant="ghost" size="xs" onClick={() => openMove(chat)}>
        {msg("machine_handoff.move")}
      </Button>
    </PopoverPrimitive.Close>
  );
}

/**
 * `HandoffMenuItem` for one chat of the local engine. Hidden while the engine has no linked computer
 * to move to, or the organization allows none.
 */
export function ChatHandoffItem({ chat }: { chat: string }) {
  return isLocalMode() && isKnownEngineChat(chat) ? <Item chat={chat} /> : null;
}
