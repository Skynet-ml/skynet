import * as React from "react";

import { engineCall } from "@/features/local-engine";
import type { WindowActivity } from "@/features/local-engine/types";

// The engine forgets a window after 2 minutes.
const REPORT_MS = 60_000;
const ACTIVE_MS = 120_000;

/** Tells the engine whether this window shows and is in use. The engine works in the background only for such a window. */
export function useWindowActivity(on: boolean) {
  React.useEffect(() => {
    if (!on) return;
    const id = crypto.randomUUID();
    let used = Date.now();
    const report = () => {
      const now: WindowActivity = {
        window: id,
        visible: document.visibilityState === "visible",
        focused: document.hasFocus(),
        active: Date.now() - used < ACTIVE_MS,
      };
      // The next report comes in a minute. Until then the engine only does less.
      void engineCall("keepAwake", "seen", now).catch(() => undefined);
    };
    const touch = () => {
      const back = Date.now() - used >= ACTIVE_MS;
      used = Date.now();
      if (back) report();
    };
    report();
    const timer = setInterval(report, REPORT_MS);
    const uses = ["pointerdown", "keydown", "wheel"];
    document.addEventListener("visibilitychange", report);
    for (const name of ["focus", "blur"]) window.addEventListener(name, report);
    for (const name of uses) window.addEventListener(name, touch, { passive: true, capture: true });
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", report);
      for (const name of ["focus", "blur"]) window.removeEventListener(name, report);
      for (const name of uses) window.removeEventListener(name, touch, { capture: true });
    };
  }, [on]);
}
