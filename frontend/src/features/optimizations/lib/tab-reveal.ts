/**
 * How far a sideways row must scroll to show all of its active tab.
 *
 * Both boxes are in viewport pixels, so the result fits `scrollLeft` in either
 * text direction. A tab wider than the row shows its left edge.
 *
 * Args:
 *   row: The visible box of the row.
 *   tab: The box of the active tab.
 *
 * Returns:
 *   The change of `scrollLeft`; 0 when the tab is already in view.
 */
export function tabRevealDelta(
  row: { left: number; right: number },
  tab: { left: number; right: number },
): number {
  if (tab.left < row.left) return tab.left - row.left;
  if (tab.right > row.right) return Math.min(tab.right - row.right, tab.left - row.left);
  return 0;
}
