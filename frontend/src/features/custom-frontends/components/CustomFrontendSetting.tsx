"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { interfaceBridge, type InterfaceState } from "../bridge";
import { CustomFrontendRow } from "./CustomFrontendRow";

/** The row with the desktop app's own state. There is no row without the desktop app. */
export function CustomFrontendSetting() {
  const [state, setState] = React.useState<InterfaceState | null>(null);
  const [checking, setChecking] = React.useState(false);
  React.useEffect(() => {
    const bridge = interfaceBridge();
    if (!bridge) return;
    let gone = false;
    const show = (next: InterfaceState | null) => {
      if (!gone) setState(next);
    };
    bridge.state().then(show, () => {});
    // The app menu can end the custom interface too.
    const stop = bridge.onChanged(show);
    return () => {
      gone = true;
      stop();
    };
  }, []);
  const bridge = interfaceBridge();
  if (!state || !bridge) return null;
  const run = (action: () => Promise<InterfaceState | null>) => {
    if (checking) return;
    setChecking(true);
    action()
      .then((next) => next && setState(next))
      .catch(() => toast.error(msg("settings.upkeep.save_failed")))
      .finally(() => setChecking(false));
  };
  return (
    <CustomFrontendRow
      {...state}
      checking={checking}
      onUse={(source) => run(() => bridge.use(source))}
      onRestore={() => run(() => bridge.restore())}
      onRetry={() => run(() => bridge.retry())}
    />
  );
}
