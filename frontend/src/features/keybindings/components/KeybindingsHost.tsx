"use client";

import * as React from "react";

import { useEngineRead } from "@/features/local-engine";
import { publishBindings, readBindings } from "../lib/bindings";

/** The user can also edit the file by hand while this window keeps the focus. */
const READ_AGAIN_MS = 60_000;

/** Gives the app the keys that the engine saved. Outside the Mac app the keys stay the fixed ones. */
export function KeybindingsHost() {
  const { shown, reload } = useEngineRead(readBindings, READ_AGAIN_MS);
  React.useEffect(() => {
    if (shown) return () => publishBindings(null);
  }, [shown]);
  // The user edits the file in another app, so the edit is done when this window has the focus again.
  React.useEffect(() => {
    if (!shown) return;
    const again = () => void reload();
    window.addEventListener("focus", again);
    return () => window.removeEventListener("focus", again);
  }, [shown, reload]);
  return null;
}
