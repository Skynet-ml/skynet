"use client";

import * as React from "react";

import { interfaceBridge } from "../bridge";
import { createInterfaceRelay } from "../relay";

/** Draws nothing. While the user's own interface shows, this hidden page makes its engine calls. */
export function InterfaceRelay() {
  React.useEffect(() => {
    const bridge = interfaceBridge();
    if (!bridge?.relay || !bridge.answer) return;
    const relay = createInterfaceRelay(bridge.answer);
    const stop = bridge.relay(relay.ask);
    return () => {
      stop();
      relay.end();
    };
  }, []);
  return null;
}
