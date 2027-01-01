/** When a Claude Code chat offers to compact before its next message. The values are T3 Code's. */

const MIN_TOKENS = 200_000;
/** Claude's prompt cache is cold by then, so the next message pays for the whole history again. */
const IDLE_MS = 70 * 60_000;

/**
 * The time from which the next message should compact first.
 *
 * Args:
 *   usedTokens: The chat's context size, or null when it is not known.
 *   activityTimes: The known times of the chat's messages, in epoch ms.
 *
 * Returns:
 *   An epoch time in ms, or null when the chat is small or has no known time.
 */
export function idleCompactAt(
  usedTokens: number | null | undefined,
  activityTimes: ReadonlyArray<number | null | undefined>,
): number | null {
  if (usedTokens == null || usedTokens < MIN_TOKENS) return null;
  const known = activityTimes.filter((at): at is number => at != null && at > 0);
  return known.length ? Math.max(...known) + IDLE_MS : null;
}
