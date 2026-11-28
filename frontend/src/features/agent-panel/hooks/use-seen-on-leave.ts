"use client";

import * as React from "react";

/**
 * Mark the chat on view seen when its turn ends, when the user switches to
 * another chat, and when the chat stops showing.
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
    const switched = was.id !== shownId;
    const turnEnded = was.busy && !busy;
    const hidden = was.shown && !shown;
    if (switched || turnEnded || hidden) markSeen(was.id);
  }, [shownId, busy, shown, markSeen]);
}
