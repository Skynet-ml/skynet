import { toast } from "react-toastify";

import { formatMsg, msg } from "@/shared/lib/messages";
import type { ForceStopResult } from "../types";
import { engineCall } from "./client";

/** Closes the agent of a chat that does not stop, and says what is left of it. `turnId`: only while the chat still runs that turn. */
export const forceStopEngineChat = (chatId: string, turnId?: string): Promise<boolean> =>
  forceStop(() => engineCall("turns", "forceStop", chatId, ...(turnId ? [turnId] : [])));

/** Does the same for a chat of a linked computer. */
export const forceStopLinkedChat = (chatId: string): Promise<boolean> => forceStop(() => engineCall("movedChat", "forceStop", chatId));

async function forceStop(call: () => Promise<ForceStopResult>): Promise<boolean> {
  try {
    const { outcome, sharedWith } = await call();
    if (outcome === "releasing") toast.info(msg("agent.force_stop.releasing"));
    if (outcome === "shared") toast.info(formatMsg("agent.force_stop.shared", { count: sharedWith }));
    return true;
  } catch {
    toast.error(msg("agent.force_stop.failed"));
    return false;
  }
}
