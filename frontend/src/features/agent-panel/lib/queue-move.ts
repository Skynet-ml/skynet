/** The one row that a drag moved, and the row that it now stands before (null: it is the last one). */
export function queueMove(from: readonly string[], to: readonly string[]): { id: string; before: string | null } | null {
  if (from.length !== to.length || from.every((id, at) => id === to[at])) return null;
  const without = (ids: readonly string[], id: string) => ids.filter((other) => other !== id).join("\n");
  const id = to.find((moved) => without(from, moved) === without(to, moved));
  return id === undefined ? null : { id, before: to[to.indexOf(id) + 1] ?? null };
}
