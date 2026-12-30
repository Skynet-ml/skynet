import * as React from "react";

import { engineStatus } from "@/features/local-engine";
import { isLocalMode } from "@/shared/lib/runtime-env";

/** True in the Mac app's local mode while the engine is on. False until that is known. */
export function useEngineOn(): boolean {
  const [on, setOn] = React.useState(false);
  React.useEffect(() => {
    if (!isLocalMode()) return;
    let gone = false;
    engineStatus().then(
      ({ state }) => {
        if (!gone) setOn(state !== "off");
      },
      () => {},
    );
    return () => {
      gone = true;
    };
  }, []);
  return on;
}
