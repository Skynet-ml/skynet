"use client";

import * as React from "react";

import { engineWatch } from "@/features/local-engine";
import type { KeyBindings } from "@/features/local-engine/types";
import { PROVIDERS_CHANGED_EVENT } from "@/features/local-runtime";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { publishBindings } from "../lib/bindings";

/**
 * Gives the app the keys that the engine saved, and each later change of them: from another window, or from the
 * file itself. Outside the Mac app the keys stay the fixed ones.
 */
export function KeybindingsHost() {
  React.useEffect(() => {
    if (!isLocalMode()) return;
    let stop: (() => void) | null = null;
    const open = () => {
      stop ??= engineWatch<KeyBindings>("keybindings", "watch", [], publishBindings, ({ code, reason }) => {
        // A lost connection comes back by itself, and the keys stay until then.
        if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
        stop = null;
        publishBindings(null);
      });
    };
    open();
    // An engine that was off or failed can run again.
    window.addEventListener(PROVIDERS_CHANGED_EVENT, open);
    window.addEventListener("focus", open);
    return () => {
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, open);
      window.removeEventListener("focus", open);
      stop?.();
      publishBindings(null);
    };
  }, []);
  return null;
}
