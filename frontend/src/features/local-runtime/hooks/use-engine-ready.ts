"use client";

import * as React from "react";
import { PROVIDERS_CHANGED_EVENT } from "../lib/add-provider";
import { engineReady } from "../lib/engine-accounts";

let known = false;
let reads = 0;
let knownFrom = 0;

/** True while this is the Mac app's local mode with the engine on; false until the engine answers. */
export function useEngineReady(): boolean {
  const [ready, setReady] = React.useState(known);
  React.useEffect(() => {
    let last = 0;
    const load = () => {
      const turn = (last = ++reads);
      void engineReady().then((now) => {
        // Every user of this hook shares `known`, and the answers can come in another order.
        if (turn > knownFrom) {
          knownFrom = turn;
          known = now;
        }
        if (turn === last) setReady(known);
      });
    };
    load();
    window.addEventListener(PROVIDERS_CHANGED_EVENT, load);
    return () => {
      last = -1;
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, load);
    };
  }, []);
  return ready;
}
