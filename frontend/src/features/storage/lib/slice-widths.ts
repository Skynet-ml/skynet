/** The smallest slice in px, so a category too small to see at true scale stays visible. */
const SLIVER = 3;

/**
 * CSS widths of the slices of a usage bar, for `scale` bytes over the full track. The largest slice
 * gives back what the slivers and the 1px gaps add, so the filled length stays used / scale.
 */
export function sliceWidths(bytes: number[], scale: number): string[] {
  const percent = (value: number) => (value / scale) * 100;
  const width = (value: number) => `max(${SLIVER}px, ${percent(value)}%)`;
  const largest = bytes.indexOf(Math.max(...bytes));
  const total = percent(bytes.reduce((sum, value) => sum + value, 0));
  const others = bytes.filter((_, index) => index !== largest).map((v) => ` - ${width(v)} - 1px`);
  return bytes.map((value, index) =>
    index === largest ? `max(${SLIVER}px, ${total}%${others.join("")})` : width(value),
  );
}
