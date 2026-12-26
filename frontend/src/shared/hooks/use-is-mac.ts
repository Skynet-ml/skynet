import * as React from "react";

// The system does not change while the page is open.
const noSubscription = () => () => {};

/** Whether this browser runs on an Apple system. Call it only in the browser. */
export function isMac(): boolean {
  return /Mac|iPhone|iPad/.test(navigator.userAgent);
}

/** `isMac` for render. The server does not know the system, so the first render says Mac on both sides. */
export function useIsMac(): boolean {
  return React.useSyncExternalStore(noSubscription, isMac, () => true);
}
