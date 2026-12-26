import type { View } from "./canvas-view";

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

/** Where the climb starts: all of it when that is readable, else its natural size around ``focus``. */
export function startClimbView(plot: Box, layout: Box, focus: Point | null): View {
  const full = fullClimbView(plot, layout);
  if (full.k >= READABLE_FIT || focus === null) return full;
  return clampClimbView({ k: 1, tx: plot.w / 2 - focus.x, ty: plot.h / 2 - focus.y }, plot, layout);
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

/** Pan only as far as ``point`` needs to be in view with ``margin`` px around it. */
export function revealInClimb(
  view: View,
  point: Point,
  margin: number,
  plot: Box,
  layout: Box,
): View {
  const into = (at: number, room: number) =>
    at < margin ? margin - at : at > room - margin ? room - margin - at : 0;
  return clampClimbView(
    {
      k: view.k,
      tx: view.tx + into(view.tx + point.x * view.k, plot.w),
      ty: view.ty + into(view.ty + point.y * view.k, plot.h),
    },
    plot,
    layout,
  );
}
