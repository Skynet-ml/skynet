/** Keyboard movement between the nodes of the candidate tree. */

export interface TreeStop {
  key: string;
  // The stop it branched from, or null for a root.
  parent: string | null;
  x: number;
  y: number;
}

/**
 * The stop a key moves to, or null when the key does not move. The tree is drawn left to right in
 * every language, so the arrows follow the screen: up to the parent, down to
 * the nearest child, left and right along the row.
 */
export function nextStop(stops: TreeStop[], from: string, key: string): string | null {
  const current = stops.find((stop) => stop.key === from);
  if (current === undefined) return null;
  const nearest = (candidates: TreeStop[]): string | null =>
    candidates.reduce<TreeStop | null>(
      (best, stop) =>
        best === null || Math.abs(stop.x - current.x) < Math.abs(best.x - current.x) ? stop : best,
      null,
    )?.key ?? null;
  const ordered = () => [...stops].sort((a, b) => a.y - b.y || a.x - b.x);
  switch (key) {
    case "ArrowUp":
      return stops.some((stop) => stop.key === current.parent) ? current.parent : null;
    case "ArrowDown":
      return nearest(stops.filter((stop) => stop.parent === from));
    case "ArrowLeft":
      return nearest(stops.filter((stop) => stop.y === current.y && stop.x < current.x));
    case "ArrowRight":
      return nearest(stops.filter((stop) => stop.y === current.y && stop.x > current.x));
    case "Home":
      return ordered()[0]?.key ?? null;
    case "End":
      return ordered().at(-1)?.key ?? null;
    default:
      return null;
  }
}
