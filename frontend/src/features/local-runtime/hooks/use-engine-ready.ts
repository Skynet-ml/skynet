"use client";

import * as React from "react";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { engineReady, engineRuns, watchEngineRuns } from "../lib/engine-accounts";

/** True while this is the Mac app's local mode with the engine on; false until the engine answers. */
export function useEngineReady(): boolean {
  React.useEffect(() => {
    const load = () => void engineReady();
    load();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, load);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, load);
  }, []);
  return React.useSyncExternalStore(watchEngineRuns, engineRuns, () => false);
}
