/** Open a minimized floating chat when its turn needs the user. */

import type { ChatFloat } from "../hooks/use-wizard-state";

/**
 * Expand a minimized floating chat when the chat starts to need the user.
 *
 * A minimized chat hides its thread, so an error, a question or an approval
 * request would not show. Only the start of the need expands the chat, so the
 * user can minimize it again while the need stays.
 *
 * Args:
 *   was: The chat needed the user at the last check.
 *   needs: The chat needs the user now.
 *   float: The floating chat, or null when the chat is docked.
 */
export function expandOnAttention(was: boolean, needs: boolean, float: ChatFloat | null): void {
  if (needs && !was && float && !float.expanded) float.onExpand(true);
}

/**
 * The chat needs the user: an error, an approval, a CLI question that blocks
 * the turn, or a question that the ended turn asked.
 */
export function chatNeedsUser(state: {
  error: string | null;
  approvals: number;
  inputs: number;
  asked: boolean;
  streaming: boolean;
}): boolean {
  return !!state.error || state.approvals > 0 || state.inputs > 0 || (state.asked && !state.streaming);
}
