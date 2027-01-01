"use client";

import * as React from "react";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { engineState, readEngineState, watchEngineState } from "../lib/engine-accounts";

/** The engine's last known state in the Mac app's local mode; null until the engine answers. */
export function useEngineState() {
  React.useEffect(() => {
    const load = () => void readEngineState();
    load();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, load);
    return () => window.removeEventListener(PROVIDERS_CHANGED_EVENT, load);
  }, []);
  return React.useSyncExternalStore(watchEngineState, engineState, () => null);
}

/** True while this is the Mac app's local mode with the engine on; false until the engine answers. */
export const useEngineReady = (): boolean => useEngineState() === "ready";
