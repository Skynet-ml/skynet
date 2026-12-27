import type { View } from "./canvas-view";
// @ts-expect-error TS5097: node strip-types tests need the .ts extension.
import { CLIMB_LAYOUT } from "./climb.ts";

// Below this scale the climb's text and nodes get too small to read and to tap,
// so the climb starts at its natural size (44px nodes) and the viewer pans.
const READABLE_FIT = 0.9;
const ZOOM_MAX = 6;

interface Box {
  w: number;
  h: number;
}

interface Point {
  x: number;
  y: number;
}

/** The scale and place at which the whole climb is in view: the zoom floor. */
export function fullClimbView(plot: Box, layout: Box): View {
  if (plot.w < 2 || plot.h < 2 || layout.w <= 0 || layout.h <= 0) return { k: 1, tx: 0, ty: 0 };
  const k = Math.min(1, plot.w / layout.w, plot.h / layout.h);
  return { k, tx: 0, ty: Math.max(0, (plot.h - layout.h * k) / 2) };
}

/**
 * Keep a view inside the climb.
 *
 * At the zoom floor the frame is fully decided. Above it, a side that overflows
 * the plot pans within its overflow while a side that fits stays where the full
 * view puts it, so bare canvas never opens up beside the drawing.
 */
export function clampClimbView(view: View, plot: Box, layout: Box): View {
  const full = fullClimbView(plot, layout);
  if (view.k <= full.k) return full;
  const k = Math.min(ZOOM_MAX, view.k);
  const slackX = plot.w - layout.w * k;
  const slackY = plot.h - layout.h * k;
  return {
    k,
    tx: slackX >= 0 ? 0 : Math.max(slackX, Math.min(0, view.tx)),
    ty: slackY >= 0 ? slackY / 2 : Math.max(slackY, Math.min(0, view.ty)),
  };
}

// A view that starts inside the strip of the score axis would cut its labels, so
// it moves those few pixels back to the start of the climb if ``point`` stays in view.
function clearOfAxis(view: View, point: Point, margin: number, plot: Box): View {
  const cuts = view.tx < 0 && view.tx > -CLIMB_LAYOUT.padStart * view.k;
  return cuts && point.x * view.k + margin <= plot.w ? { ...view, tx: 0 } : view;
}

/** Whether a box of the drawing is on the canvas with no part cut off. */
export function wholeOnCanvas(view: View, box: Point & Box, canvas: Box): boolean {
  const x = view.tx + box.x * view.k;
  const y = view.ty + box.y * view.k;
  // The slack takes up rounding where a box ends exactly at the edge.
  return (
    x >= -0.01 &&
    y >= -0.01 &&
    x + box.w * view.k <= canvas.w + 0.01 &&
    y + box.h * view.k <= canvas.h + 0.01
  );
}

/** Where the climb starts: all of it when that is readable, else its natural size around ``focus``. */
export function startClimbView(
  plot: Box,
  layout: Box,
  focus: Point | null,
  margin: number,
): View {
  const full = fullClimbView(plot, layout);
  if (full.k >= READABLE_FIT || focus === null) return full;
  const centered = { k: 1, tx: plot.w / 2 - focus.x, ty: plot.h / 2 - focus.y };
  return clearOfAxis(clampClimbView(centered, plot, layout), focus, margin, plot);
}

/** Zoom around a canvas point, never further out than the full view. */
export function zoomClimbView(view: View, at: Point, factor: number, plot: Box, layout: Box): View {
  const k = Math.max(fullClimbView(plot, layout).k, Math.min(ZOOM_MAX, view.k * factor));
  if (k === view.k) return view;
  const scale = k / view.k;
  return clampClimbView(
    { k, tx: at.x - (at.x - view.tx) * scale, ty: at.y - (at.y - view.ty) * scale },
    plot,
    layout,
  );
}

/**
 * Bring ``point`` into view with ``margin`` px around it. A point whose ``ring``
 * (px) is already whole on the canvas does not move the view.
 */
export function revealInClimb(
  view: View,
  point: Point,
  ring: number,
  margin: number,
  plot: Box,
  layout: Box,
): View {
  const whole = (at: number, room: number) => at >= ring && at <= room - ring;
  if (whole(view.tx + point.x * view.k, plot.w) && whole(view.ty + point.y * view.k, plot.h)) {
    return view;
  }
  const into = (at: number, room: number) =>
    at < margin ? margin - at : at > room - margin ? room - margin - at : 0;
  const dx = into(view.tx + point.x * view.k, plot.w);
  const dy = into(view.ty + point.y * view.k, plot.h);
  const next = clampClimbView({ k: view.k, tx: view.tx + dx, ty: view.ty + dy }, plot, layout);
  return dx === 0 ? next : clearOfAxis(next, point, margin, plot);
}
