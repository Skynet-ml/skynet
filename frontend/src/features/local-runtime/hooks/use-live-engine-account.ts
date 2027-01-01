"use client";

import * as React from "react";
import { keepEngineWatch } from "@/features/local-engine";
import type { EngineAccountInfo } from "../lib/engine-accounts";

/** The engine's row of an account as it changes. `row` is the last known one; null as `account` stops the watch. */
export function useLiveEngineAccount(
  account: string | null,
  row: EngineAccountInfo | undefined,
): EngineAccountInfo | undefined {
  const [live, setLive] = React.useState<EngineAccountInfo>();
  React.useEffect(() => {
    if (!account) return;
    const stop = keepEngineWatch<EngineAccountInfo[]>(
      "providers",
      "watch",
      [],
      (rows) => setLive(rows.find((next) => next.account === account)),
      // The row of the last list stays on the screen.
      () => {},
    );
    return () => {
      stop();
      setLive(undefined);
    };
  }, [account]);
  return live?.account === account ? live : row;
}
