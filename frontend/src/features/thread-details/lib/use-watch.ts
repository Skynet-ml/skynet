import * as React from "react";

import { engineWatch } from "@/features/local-engine";

/**
 * Follow one list of the engine while the component shows.
 *
 * `args` names the list; null follows nothing. The engine connects again by itself, so only an end is a failure.
 */
export function useWatch<T>(group: string, method: string, args: readonly string[] | null) {
  const key = args && JSON.stringify(args);
  const [state, setState] = React.useState<{ key: string | null; value: T | null; failed: boolean }>({
    key,
    value: null,
    failed: false,
  });
  const [attempt, retry] = React.useReducer((count: number) => count + 1, 0);
  React.useEffect(() => {
    if (key === null) return;
    setState((now) => ({ key, value: now.key === key ? now.value : null, failed: false }));
    return engineWatch<T>(
      group,
      method,
      JSON.parse(key) as string[],
      (value) => setState({ key, value, failed: false }),
      (error) => {
        const off = error.reason === "off" || error.reason === "failed";
        if (error.code === "disconnected" && !off) return;
        // Old numbers must not stay on the screen as if they were current.
        setState({ key, value: null, failed: true });
      },
    );
  }, [group, method, key, attempt]);
  const own = state.key === key;
  return { value: own ? state.value : null, failed: own && state.failed, retry };
}
