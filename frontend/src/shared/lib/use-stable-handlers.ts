import * as React from "react";

type Handlers = Record<string, (...args: never[]) => unknown>;

/** Handlers that never change, plus the call that gives them their newest versions. */
function createStableHandlers<T extends Handlers>(first: T) {
  let latest = first;
  const stable = Object.fromEntries(
    Object.keys(first).map((name) => [name, (...args: never[]) => latest[name]!(...args)]),
  ) as T;
  return {
    stable,
    update: (next: T) => {
      latest = next;
    },
  };
}

/**
 * Give event handlers one identity for the life of the component.
 *
 * A memoized child skips a render only when its props stay the same, and an
 * inline handler is new on every render. Each handler here stays the same
 * function and calls the newest version of itself. Call them from events only,
 * never while a component renders.
 *
 * Args:
 *   handlers: The handlers of this render. The set of names must not change.
 *
 * Returns:
 *   The same names with handlers that never change.
 */
export function useStableHandlers<T extends Handlers>(handlers: T): T {
  const [store] = React.useState(() => createStableHandlers(handlers));
  React.useLayoutEffect(() => store.update(handlers));
  return store.stable;
}
