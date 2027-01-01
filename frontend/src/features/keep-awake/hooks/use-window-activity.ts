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
    let latest = 0;
    const report = async () => {
      const turn = ++latest;
      // Only the desktop app knows the power mode of this computer.
      const lowPower = await window.skynetDesktop?.lowPower?.().catch(() => null);
      // A later report, or the end of the window, makes this one old.
      if (turn !== latest) return;
      const now: WindowActivity = {
        window: id,
        visible: document.visibilityState === "visible",
        focused: document.hasFocus(),
        active: Date.now() - used < ACTIVE_MS,
        ...(typeof lowPower === "boolean" ? { lowPower } : {}),
      };
      // The next report comes in a minute. Until then the engine only does less.
      void engineCall("keepAwake", "seen", now).catch(() => undefined);
    };
    const touch = () => {
      const back = Date.now() - used >= ACTIVE_MS;
      used = Date.now();
      if (back) void report();
    };
    const changed = () => void report();
    changed();
    const timer = setInterval(changed, REPORT_MS);
    const uses = ["pointerdown", "keydown", "wheel"];
    document.addEventListener("visibilitychange", changed);
    for (const name of ["focus", "blur"]) window.addEventListener(name, changed);
    for (const name of uses) window.addEventListener(name, touch, { passive: true, capture: true });
    return () => {
      latest += 1;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", changed);
      for (const name of ["focus", "blur"]) window.removeEventListener(name, changed);
      for (const name of uses) window.removeEventListener(name, touch, { capture: true });
    };
  }, [on]);
}
