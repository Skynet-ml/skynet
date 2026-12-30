"use client";

import * as React from "react";
import { engineReady } from "../lib/engine-accounts";

let known = false;

/** True while this is the Mac app's local mode with the engine on; false until the engine answers. */
export function useEngineReady(): boolean {
  const [ready, setReady] = React.useState(known);
  React.useEffect(() => {
    let live = true;
    void engineReady().then((now) => {
      known = now;
      if (live) setReady(now);
    });
    return () => {
      live = false;
    };
  }, []);
  return ready;
}
