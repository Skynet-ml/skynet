/**
 * The keyboard focus ring for controls whose ring is their only focus mark.
 * The full ring color keeps 3:1 against both page grounds; a translucent one
 * does not. Bordered fields and the shared Button keep their border plus 3px ring.
 */
export const FOCUS_RING =
  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring";

/** For full-width rows and controls inside a parent that clips. */
export const FOCUS_RING_INSET = `${FOCUS_RING} focus-visible:ring-inset`;

/** For accent-filled controls: a gap keeps the ring apart from the fill of the same color. */
export const FOCUS_RING_OFFSET = `${FOCUS_RING} focus-visible:ring-offset-2 focus-visible:ring-offset-background`;
