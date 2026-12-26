/** Framing and label sizes shared by the candidate tree and the climb. */

export interface View {
  k: number;
  tx: number;
  ty: number;
}

export interface CanvasSize {
  w: number;
  h: number;
  // Height at the top edge that the zoom controls cover.
  top: number;
  // Height at the bottom edge that the legend covers. It wraps to three rows on a phone.
  bottom: number;
}

const FIT_PADDING_PX = 16;
// Below this scale a disc is under 16px, so a very large tree keeps this size
// and starts with its winner in view.
const FIT_MIN = 0.25;

const LABEL_MAX_PX = 10;
const LABEL_MIN_PX = 9;
// Advance width of one monospace glyph, as a share of the font size.
const MONO_ADVANCE = 0.6;
const LABEL_GAP_PX = 2;

// Where one axis of the drawing starts: centered when it fits, else as close to
// centering the focus as the drawing's own edges allow.
function place(start: number, room: number, length: number, focus: number): number {
  if (length <= room) return start + (room - length) / 2;
  return Math.max(start + room - length, Math.min(start, start + room / 2 - focus));
}

/** Frame a tree in the part of the canvas that no control and no legend covers, never above its natural size. */
export function fitTree(
  size: CanvasSize,
  layout: { width: number; height: number },
  focus: { x: number; y: number },
): View {
  if (size.w < 2 || size.h < 2 || layout.width <= 0 || layout.height <= 0) {
    return { k: 1, tx: 0, ty: 0 };
  }
  const { width } = layout;
  const roomW = size.w - 2 * FIT_PADDING_PX;
  const roomH = size.h - size.top - size.bottom;
  const k = Math.min(1, Math.max(FIT_MIN, Math.min(roomW / width, roomH / layout.height)));
  return {
    k,
    tx: place(FIT_PADDING_PX, roomW, width * k, focus.x * k),
    ty: place(size.top, roomH, layout.height * k, focus.y * k),
  };
}

// From this label scale on, a winner's badge and score reach the row below.
export const TALL_LABEL_SCALE = 1.9;

export interface LabelSize {
  // How much larger than its natural size a label is drawn, to stay readable at this zoom.
  scale: number;
  // Whether a readable label fits between two neighboring columns.
  fits: boolean;
}

/** Size a score label so it stays 9 to 10px on screen while the canvas is zoomed out. */
export function labelSize(
  k: number,
  fontSize: number,
  characters: number,
  columnGap: number,
): LabelSize {
  const room = (columnGap * k - LABEL_GAP_PX) / (Math.max(1, characters) * MONO_ADVANCE);
  const px = Math.max(LABEL_MIN_PX, Math.min(LABEL_MAX_PX, room));
  return { scale: Math.max(1, px / (fontSize * k)), fits: room >= LABEL_MIN_PX };
}

/** Size the number inside a disc: 9px on screen, but never wider than the disc. */
export function numberScale(
  k: number,
  fontSize: number,
  characters: number,
  innerRadius: number,
): number {
  const width = Math.max(1, characters) * MONO_ADVANCE * fontSize;
  const limit = Math.min((innerRadius * 1.84) / width, (innerRadius * 1.5) / fontSize);
  return Math.max(1, Math.min(LABEL_MIN_PX / (fontSize * k), limit));
}

const HIT_RADIUS_PX = 12;

/** Scale of a node's click area, so it is 24px wide on screen without covering its neighbor. */
export function hitScale(k: number, nodeRadius: number, columnGap: number): number {
  return Math.max(1, Math.min(HIT_RADIUS_PX / k, columnGap / 2) / nodeRadius);
}

/** The smallest distance between two nodes of one row; Infinity when every row has one node. */
export function smallestGap(nodes: ReadonlyArray<{ x: number; y: number }>): number {
  const sorted = [...nodes].sort((a, b) => a.y - b.y || a.x - b.x);
  let gap = Infinity;
  for (let i = 1; i < sorted.length; i += 1) {
    const [a, b] = [sorted[i - 1]!, sorted[i]!];
    if (a.y === b.y) gap = Math.min(gap, b.x - a.x);
  }
  return gap;
}
