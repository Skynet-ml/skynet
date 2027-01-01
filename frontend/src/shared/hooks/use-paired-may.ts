import * as React from "react";
import { pairedMay } from "@/shared/lib/paired-may";

const never = () => () => {};

/** `pairedMay` for render code. The server does not know the browser, so the first render says yes. */
export function usePairedMay(call: string): boolean {
  return React.useSyncExternalStore(never, () => pairedMay(call), () => true);
}
