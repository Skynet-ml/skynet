/**
 * The sidebar's "By repository or folder" view: one group for each repository or folder,
 * as the Codex "By project" sidebar shows it. This file is import-free so node:test can load it.
 */

/** One group of rows; `key` is null for the rows with no repository or folder. */
export interface WorkspaceGroup<T> {
  key: string | null;
  items: T[];
}

/**
 * Group the rows by their repository or folder.
 *
 * Args:
 *   items: The rows, in the order the list shows them.
 *   keyOf: The row's workspace key (see `workspaceKey`), or null for no workspace.
 *   timeOf: The row's time in ms; a group's newest row places the group.
 *
 * Returns:
 *   The groups, newest first, with the no-workspace group last. Inside a group the
 *   rows keep their order in `items`.
 */
export function groupByWorkspace<T>(
  items: readonly T[],
  keyOf: (item: T) => string | null,
  timeOf: (item: T) => number,
): Array<WorkspaceGroup<T>> {
  const groups = new Map<string | null, { group: WorkspaceGroup<T>; latest: number }>();
  for (const item of items) {
    const key = keyOf(item);
    const entry = groups.get(key) ?? { group: { key, items: [] }, latest: -Infinity };
    entry.group.items.push(item);
    entry.latest = Math.max(entry.latest, timeOf(item));
    groups.set(key, entry);
  }
  return [...groups.values()]
    .sort((a, b) => {
      if ((a.group.key === null) !== (b.group.key === null)) return a.group.key === null ? 1 : -1;
      return b.latest - a.latest;
    })
    .map((entry) => entry.group);
}
