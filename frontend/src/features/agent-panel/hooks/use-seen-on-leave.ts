"use client";

import * as React from "react";

/**
 * Mark the chat on view seen when its turn ends, when the user switches to
 * another chat, and when the chat stops showing. A hidden chat is never marked.
 *
 * The server moves a chat's ``updated_at`` when it saves the reply, after the
 * turn's first meta event marked the chat seen. Without a later mark, a chat
 * the user watched live shows as unread once they leave it.
 *
 * Args:
 *   shownId: The chat on view, or null for a new chat with no id yet.
 *   busy: Whether the chat on view has a turn running or queued.
 *   shown: Whether the chat shows at all (a surface docks it).
 *   markSeen: Marks one chat seen.
 */
export function useSeenOnLeave(
  shownId: string | null,
  busy: boolean,
  shown: boolean,
  markSeen: (id: string) => void,
): void {
  const prev = React.useRef({ id: shownId, busy, shown });
  React.useEffect(() => {
    const was = prev.current;
    prev.current = { id: shownId, busy, shown };
    if (!was.id) return;
    // A chat that does not show was not seen: its reply must stay unread.
    if (!was.shown) return;
    const switched = was.id !== shownId;
    const turnEnded = was.busy && !busy;
    const hidden = !shown;
    if (switched || turnEnded || hidden) markSeen(was.id);
  }, [shownId, busy, shown, markSeen]);
}

/**
 * Read the chat lists again when a chat's turn ends.
 *
 * The server moves ``updated_at`` when it saves the reply, and no event tells
 * the stores. Without a new read, a chat that finished while the user looked at
 * another one keeps its old time and shows no unread dot.
 *
 * Args:
 *   busyIds: The chats with a turn running or queued.
 *   resync: Reads the lists again.
 */
export function useResyncOnTurnEnd(busyIds: ReadonlySet<string>, resync: () => void): void {
  const prev = React.useRef(busyIds);
  React.useEffect(() => {
    const was = prev.current;
    prev.current = busyIds;
    for (const id of was) {
      if (!busyIds.has(id)) {
        resync();
        return;
      }
    }
  }, [busyIds, resync]);
}
