/** Finds the engine's own names for "before message N" and "after message N" of a chat. */
import type { ChatSnapshot } from "../types";

const sent = (snapshot: ChatSnapshot) => snapshot.messages.filter((message) => message.role === "user");

/**
 * The checkpoint to go back to so that `keep` user messages stay, or null when there is none.
 *
 * It is the checkpoint of the turn before the first message that goes. A message that joined a running
 * turn has no checkpoint of its own, because the turn goes back as a whole.
 */
export function checkpointBefore(snapshot: ChatSnapshot, keep: number): string | null {
  const messages = sent(snapshot);
  const target = messages[keep];
  const previous = messages[keep - 1];
  if (!target || (previous && previous.turnId === target.turnId)) return null;
  return (
    snapshot.checkpoints.findLast((checkpoint) =>
      previous ? checkpoint.turnId === previous.turnId : checkpoint.turnNumber === 0,
    )?.id ?? null
  );
}

/** The turn after which a fork with the first `keep` user messages ends, or null when no turn ends there. */
export function turnAfter(snapshot: ChatSnapshot, keep: number): string | null {
  const messages = sent(snapshot);
  const last = messages[Math.min(keep, messages.length) - 1];
  if (!last?.turnId || messages[keep]?.turnId === last.turnId) return null;
  return last.turnId;
}
