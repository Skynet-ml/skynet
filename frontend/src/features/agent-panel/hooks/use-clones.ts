import * as React from "react";

import { keepEngineWatch } from "@/features/local-engine";
import type { RepositoryClone } from "@/features/local-engine/types";

/**
 * The repositories that the engine clones now, and those that ended a moment ago.
 *
 * Args:
 *   on: Follow the list. The caller turns it off when nothing shows it.
 */
export function useClones(on: boolean): readonly RepositoryClone[] {
  const [clones, setClones] = React.useState<readonly RepositoryClone[]>([]);
  React.useEffect(() => {
    if (!on) return;
    // The stream starts again by itself. The dialog's own calls show each failure.
    return keepEngineWatch<readonly RepositoryClone[]>("projects", "watchClones", [], setClones, () => {});
  }, [on]);
  return clones;
}
