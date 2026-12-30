"use client";

import * as React from "react";

import { draftStorage } from "@/shared/lib/composer-draft-storage";
import type { MidTurnQueue } from "@/shared/ui/agent/steer-queue";

import { queueRecord } from "../lib/stored-queue";

/** Keep the open chat's queued messages over a reload. They come back held, with a Resume button. */
export function useKeptQueue(
  midTurn: MidTurnQueue,
  owner: string | null,
  conversationId: string | null,
): void {
  React.useEffect(() => {
    if (owner && conversationId) midTurn.keepIn(queueRecord(owner, conversationId, draftStorage()));
  }, [midTurn, owner, conversationId]);
}
