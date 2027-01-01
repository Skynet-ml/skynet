import * as React from "react";

/** The composer's offer to compact an idle chat before its next message. */
export interface IdleCompact {
  /** The next message compacts first; false when the user keeps the full history. */
  on: boolean;
  toggle: () => void;
}

/**
 * Offer to compact a chat once it is idle for long enough.
 *
 * Args:
 *   chat: The chat's key.
 *   at: The time from which the offer shows, in epoch ms; null for no offer.
 *
 * Returns:
 *   The offer, or null while there is none.
 */
export function useIdleCompact(chat: string, at: number | null): IdleCompact | null {
  const [now, setNow] = React.useState(() => Date.now());
  // A new message moves `at`, so the choice to keep the history ends with the message it was for.
  const offer = `${chat}:${at}`;
  const [kept, setKept] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (at === null) return;
    const read = () => setNow(Date.now());
    const timer = setTimeout(read, Math.max(0, at - Date.now()));
    // A sleeping computer stops the timer, and the user comes back to the window.
    window.addEventListener("focus", read);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("focus", read);
    };
  }, [at]);
  const toggle = React.useCallback(
    () => setKept((last) => (last === offer ? null : offer)),
    [offer],
  );
  return at !== null && now >= at ? { on: kept !== offer, toggle } : null;
}
