import * as React from "react";
import { isPairedBrowser } from "@/shared/lib/runtime-env";

const never = () => () => {};

/**
 * Whether this page is open in a browser that used a pairing link.
 *
 * The server does not know it while it renders, so the first render says no.
 */
export function usePairedBrowser(): boolean {
  return React.useSyncExternalStore(never, isPairedBrowser, () => false);
}
