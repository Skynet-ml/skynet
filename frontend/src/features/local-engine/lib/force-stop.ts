import { toast } from "react-toastify";

import { formatMsg, msg } from "@/shared/lib/messages";
import type { ForceStopResult } from "../types";
import { engineCall } from "./client";

/** Closes the agent of a chat that does not stop, and says what is left of it. `turnId`: only while the chat still runs that turn. */
export async function forceStopEngineChat(chatId: string, turnId?: string): Promise<boolean> {
  try {
    const { outcome, sharedWith } = await engineCall<ForceStopResult>("turns", "forceStop", chatId, ...(turnId ? [turnId] : []));
    if (outcome === "releasing") toast.info(msg("agent.force_stop.releasing"));
    if (outcome === "shared") toast.info(formatMsg("agent.force_stop.shared", { count: sharedWith }));
    return true;
  } catch {
    toast.error(msg("agent.force_stop.failed"));
    return false;
  }
}
