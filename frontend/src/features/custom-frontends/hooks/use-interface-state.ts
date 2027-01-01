"use client";

import * as React from "react";

import { interfaceBridge, type InterfaceState } from "../bridge";

/** The saved custom interface, live. Null while it is not read, and without the desktop app. */
export function useInterfaceState() {
  const [state, setState] = React.useState<InterfaceState | null>(null);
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
  return [state, setState] as const;
}
