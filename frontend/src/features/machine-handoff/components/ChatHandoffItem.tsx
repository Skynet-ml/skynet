"use client";

import * as React from "react";
import { Popover as PopoverPrimitive } from "radix-ui";

import { engineCall } from "@/features/local-engine";
import { isKnownEngineChat } from "@/features/local-engine/chats";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { openMove } from "../lib/open-move";
import { HandoffMenuItem } from "./HandoffMenuItem";

/** `HandoffMenuItem` for one chat of the local engine. Hidden while the engine has no linked computer to move to. */
export function ChatHandoffItem({ chat }: { chat: string }) {
  const movable = isLocalMode() && isKnownEngineChat(chat);
  const [linked, setLinked] = React.useState(false);
  React.useEffect(() => {
    if (!movable) return;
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
  }, [movable]);
  if (!movable || !linked) return null;
  return (
    <PopoverPrimitive.Close asChild>
      <HandoffMenuItem onClick={() => openMove(chat)} />
    </PopoverPrimitive.Close>
  );
}
