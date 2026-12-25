import * as React from "react";

/**
 * Compare two values of plain data: arrays, Maps, Sets and plain objects by
 * their members, all else by identity. Not for React elements or other data
 * that can point back to itself.
 *
 * Args:
 *   a: One value.
 *   b: The other value.
 *
 * Returns:
 *   True when both hold the same data.
 */
export function sameData(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
  const proto = Object.getPrototypeOf(a);
  if (proto !== Object.getPrototypeOf(b)) return false;
  if (a instanceof Set) return sameData([...a], [...(b as Set<unknown>)]);
  if (a instanceof Map) return sameData([...a], [...(b as Map<unknown, unknown>)]);
  if (!Array.isArray(a) && proto !== Object.prototype && proto !== null) return false;
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length &&
    keys.every(
      (key) =>
        Object.hasOwn(b, key) &&
        sameData((a as Record<string, unknown>)[key], (b as Record<string, unknown>)[key]),
    )
  );
}

/** A keeper that gives back its earlier value while the new one holds the same data. */
function keeper() {
  let last: unknown;
  return <T>(next: T) => {
    if (!sameData(last, next)) last = next;
    return last as T;
  };
}

/**
 * Keep a value's identity while its data stays the same, so memoized work and
 * children that depend on it do not run again.
 *
 * Args:
 *   value: The value of this render.
 *
 * Returns:
 *   The earlier value when it holds the same data, else the new one.
 */
export function useSameData<T>(value: T): T {
  const [keep] = React.useState(keeper);
  return keep(value);
}
