"use client";

import { motion, useReducedMotion } from "motion/react";
import {
  ArrowCounterClockwise,
  ArrowsIn,
  ArrowsOut,
  Crosshair,
  Minus,
  Plus,
} from "@/shared/ui/icons";
import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { createPortal } from "react-dom";
import { formatBlackboxScore, scoreDecimals as decimalsOf, sentenceCase } from "@/shared/lib";
import { formatMsg, msg } from "@/shared/lib/messages";
import { TERMS } from "@/shared/lib/terms";
import { cn } from "@/shared/lib/utils";
import { Skeleton } from "@/shared/ui/skeleton";
import {
  CanvasControlButton,
  CanvasControlDivider,
  CanvasControlGroup,
} from "@/shared/ui/canvas-control-button";
import {
  CLIMB_LAYOUT,
  layoutClimb,
  type ClimbLayout,
  type ClimbModel,
  type ClimbPoint,
} from "../lib/climb";
import { labelSize, numberScale, TALL_LABEL_SCALE, type View } from "../lib/canvas-view";
import {
  clampClimbView,
  fullClimbView,
  revealInClimb,
  startClimbView,
  wholeOnCanvas,
  zoomClimbView,
} from "../lib/climb-view";
import { usePinchZoom } from "../lib/pinch-zoom";
import { displayCandidateId } from "../lib/types";
import { useFullscreenButtonFocus } from "../lib/use-fullscreen-button-focus";
import { drawerIsOpen, FocusRing } from "./TrajectoryTree";

// The palette mirrors TrajectoryTree so a climb and a tree read as one family.
const EDGE_STROKE = "color-mix(in srgb, var(--muted-foreground) 42%, transparent)";
const NODE_CORE_FILL = "var(--card)";
const NODE_CORE_STROKE = "color-mix(in srgb, var(--foreground) 16%, transparent)";
const NODE_CORE_STROKE_HOVER = "color-mix(in srgb, var(--foreground) 42%, transparent)";
const NODE_CORE_STROKE_SELECTED = "var(--foreground)";
const IMPROVED_FILL = "var(--tree-pass)";
const REGRESSED_FILL = "var(--tree-fail)";
const SCORE_TRACK_STROKE = "color-mix(in srgb, var(--muted-foreground) 14%, transparent)";
const PENDING_STROKE = "color-mix(in srgb, var(--muted-foreground) 60%, transparent)";
const PENDING_PROGRESS = "var(--primary)";
const WINNER_INDICATOR = "var(--tree-winner)";
const WINNER_HALO = "var(--tree-winner-halo)";
const WINNER_FILL = "var(--tree-winner-fill)";
const WINNER_BADGE_FILL = "var(--tree-winner)";
const WINNER_BADGE_INK = "var(--tree-winner-badge-ink)";
const LABEL_HALO = "color-mix(in srgb, var(--background) 90%, transparent)";
const GRID_LINE_COLOR = "var(--tree-grid)";
const AXIS_INK = "color-mix(in srgb, var(--foreground) 55%, transparent)";
const SURFACE_GRADIENT = "radial-gradient(ellipse at 50% 0%, var(--muted), var(--background) 70%)";
// Room under the plot for the legend that floats over the chart's bottom edge.
// A coarse pointer (any iPad, even with a trackpad attached) grows every legend
// toggle to a 44px target, so the legend needs more room there or it covers
// the axis labels.
const LEGEND_ROOM_PX = 48;
const LEGEND_ROOM_COARSE_PX = 68;
const LEGEND_GAP_PX = 16;
const COARSE_POINTER_QUERY = "(any-pointer: coarse)";
// Inline the chart is as tall as the climb's natural layout plus that room;
// maximized, the climb stretches to the screen instead.
const PLOT_HEIGHT_PX = CLIMB_LAYOUT.padTop + CLIMB_LAYOUT.plotHeight + CLIMB_LAYOUT.padBottom;

function subscribeCoarsePointer(onChange: () => void): () => void {
  const query = window.matchMedia(COARSE_POINTER_QUERY);
  query.addEventListener("change", onChange);
  return () => query.removeEventListener("change", onChange);
}

function useLegendRoom(): number {
  const coarse = useSyncExternalStore(
    subscribeCoarsePointer,
    () => window.matchMedia(COARSE_POINTER_QUERY).matches,
    () => false,
  );
  return coarse ? LEGEND_ROOM_COARSE_PX : LEGEND_ROOM_PX;
}

// The map controls mirror TrajectoryTree, except that zooming out stops where
// the whole climb is in view. A climb too long to be readable there starts at
// its natural size near the best or newest version, and the viewer pans.
const ZOOM_WHEEL_FACTOR = 0.0015;
const ZOOM_BUTTON_IN = 1.25;
const ZOOM_BUTTON_OUT = 0.8;
const DRAG_THRESHOLD_PX = 4;
const TOUCH_TARGET_PX = 44;

const RING_R = CLIMB_LAYOUT.nodeRadius - CLIMB_LAYOUT.ringThickness / 2;
const INNER_R = CLIMB_LAYOUT.nodeRadius - CLIMB_LAYOUT.ringThickness;
// Around a focused version: its ring, halo and labels.
const FOCUS_MARGIN = CLIMB_LAYOUT.nodeRadius * 2 + 8;
const SCORE_FONT_SIZE = 10.5;
const NUMBER_FONT_SIZE = 13;
const AXIS_FONT_SIZE = 10;
const AXIS_MIN_PX = 9;

interface LayerVisibility {
  improved: boolean;
  regressed: boolean;
  lineage: boolean;
  winner: boolean;
}

interface PanState {
  pointerId: number;
  startClientX: number;
  startClientY: number;
  startTx: number;
  startTy: number;
  moved: boolean;
}

export interface ClimbChartProps {
  model: ClimbModel;
  live: boolean;
  selectedId: string | null;
  newestId: string | null;
  // How many decimals every score of the run shows (see runScoreDecimals).
  // Left out, a score shows its own digits.
  scoreDecimals?: number;
  onSelect: (id: string) => void;
}

// Whether the legend has this version's kind of outcome switched on.
function versionShown(point: ClimbPoint, layers: LayerVisibility): boolean {
  return point.version.improved ? layers.improved : layers.regressed;
}

// The seed has no disc to cover the line, so its line starts at the ring's edge.
function edgePath(from: ClimbPoint, to: { x: number; y: number }): string {
  const isSeed = from.version.candidate.parent_id === null;
  const startX = from.x + (isSeed ? CLIMB_LAYOUT.nodeRadius : 0);
  const midX = (startX + to.x) / 2;
  return `M ${startX} ${from.y} C ${midX} ${from.y}, ${midX} ${to.y}, ${to.x} ${to.y}`;
}

// Only a 0 to 1 score is an amount of a whole. Any other score gets a full ring
// in its outcome color; its height and label carry the value.
function ringFraction(score: number, domain: ClimbLayout["domain"]): number {
  return domain.unit ? score : 1;
}

// A stroked circle normalised to one unit of path length: the dash offset
// rotates the arc to start at 12 o'clock (a circle's path begins at 3 o'clock).
function arc(cx: number, cy: number, r: number, width: number, color: string, fraction: number) {
  if (fraction <= 0) return null;
  const full = fraction >= 1;
  return (
    <circle
      cx={cx}
      cy={cy}
      r={r}
      fill="none"
      stroke={color}
      strokeWidth={width}
      pathLength={1}
      strokeDasharray={full ? undefined : `${fraction} ${1 - fraction}`}
      strokeDashoffset={full ? undefined : -0.75}
    />
  );
}

/**
 * A climbing engine's run as a climb: versions left to right in the order they
 * were scored, height by score, the best so far drawn as a staircase and each
 * version tied to the version it was rewritten from. The chart pans and zooms
 * like the candidate tree, and every legend entry filters what it shows.
 */
export function ClimbChart({
  model,
  live,
  selectedId,
  newestId,
  scoreDecimals,
  onSelect,
}: ClimbChartProps) {
  const reduceMotion = useReducedMotion() === true;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [legendHeight, setLegendHeight] = useState(0);
  const [view, setView] = useState<View>({ k: 1, tx: 0, ty: 0 });
  const [isDragging, setIsDragging] = useState(false);
  const [isMaximized, setIsMaximized] = useState(false);
  const fullscreenButton = useFullscreenButtonFocus(isMaximized);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [layers, setLayers] = useState<LayerVisibility>({
    improved: true,
    regressed: true,
    lineage: true,
    winner: true,
  });
  const panStateRef = useRef<PanState | null>(null);
  // While versions stream in, "start" follows the newest one and "full" keeps
  // the whole climb in view. A view that the viewer panned or zoomed ("free")
  // stays where it is until reset or the maximize toggle. The start view of a
  // finished run is its best version, but a run that ends while the viewer
  // watches stays at its newest one ("newest").
  const followRef = useRef<"start" | "newest" | "full" | "free">("start");
  const wasLiveRef = useRef(live);
  const toggleLayer = useCallback((key: keyof LayerVisibility) => {
    setLayers((prev) => ({ ...prev, [key]: !prev[key] }));
  }, []);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    // The legend floats in the canvas's last child.
    const legend = el.lastElementChild?.firstElementChild as HTMLElement;
    // Measure synchronously so the first paint after a portal move has the new
    // container's dimensions rather than one stale frame.
    const measure = () => {
      const rect = el.getBoundingClientRect();
      setSize({ w: el.clientWidth || rect.width, h: el.clientHeight || rect.height });
      setLegendHeight(legend.offsetHeight);
    };
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    ro.observe(legend);
    return () => ro.disconnect();
    // The maximize toggle moves the container through a portal, so the
    // observer has to re-attach to the new host element.
  }, [isMaximized]);

  useEffect(() => {
    followRef.current = "start";
  }, [isMaximized]);

  useEffect(() => {
    if (!isMaximized) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !drawerIsOpen()) setIsMaximized(false);
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.body.style.overflow = previousOverflow;
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [isMaximized]);

  // On a phone the legend wraps to more rows than the reserved room.
  const legendRoom = Math.max(useLegendRoom(), legendHeight + LEGEND_GAP_PX);
  const plot = useMemo(() => ({ w: size.w, h: size.h - legendRoom }), [size, legendRoom]);
  const layout = useMemo(
    () =>
      layoutClimb(model, {
        availableWidth: plot.w,
        availableHeight: isMaximized ? plot.h : undefined,
        showPending: live,
      }),
    [model, plot, isMaximized, live],
  );
  const bestPoint = useMemo(
    () => layout.points.find((point) => point.id === model.bestId) ?? null,
    [layout, model.bestId],
  );

  const bounds = useMemo(
    () => ({ w: layout.width, h: layout.height }),
    [layout.width, layout.height],
  );
  const newestPoint = layout.pending ?? layout.points.at(-1) ?? null;
  const restView = useMemo(() => fullClimbView(plot, bounds), [plot, bounds]);
  const newestView = useMemo(
    () => startClimbView(plot, bounds, newestPoint, FOCUS_MARGIN),
    [plot, bounds, newestPoint],
  );
  const bestView = useMemo(
    () => startClimbView(plot, bounds, bestPoint ?? newestPoint, FOCUS_MARGIN),
    [plot, bounds, bestPoint, newestPoint],
  );
  const startView = live ? newestView : bestView;

  useEffect(() => {
    if (wasLiveRef.current && !live && followRef.current === "start") followRef.current = "newest";
    wasLiveRef.current = live;
    if (size.w < 2 || size.h < 2) return;
    setView((v) =>
      followRef.current === "free"
        ? clampClimbView(v, plot, bounds)
        : followRef.current === "full"
          ? restView
          : followRef.current === "newest"
            ? newestView
            : startView,
    );
  }, [live, size, plot, bounds, restView, newestView, startView]);

  const zoomAt = useCallback(
    (cx: number, cy: number, factor: number) => {
      setView((v) => {
        const next = zoomClimbView(v, { x: cx, y: cy }, factor, plot, bounds);
        if (next === v) return v;
        // Zoomed all the way out, the full view keeps up with new versions.
        followRef.current =
          next.k > restView.k ? "free" : restView.k === startView.k ? "start" : "full";
        return next;
      });
    },
    [plot, bounds, restView.k, startView.k],
  );

  // A version off the canvas comes into view when the keyboard reaches it. Only a
  // view that really moved stops following new versions, as after a pan.
  const handleFocus = useCallback(
    (point: { x: number; y: number }, focusRadius: number) => {
      setView((v) => {
        // Half of the 2px focus line lies outside its radius.
        const ring = focusRadius * v.k + 1;
        const next = revealInClimb(v, point, ring, FOCUS_MARGIN * v.k, plot, bounds);
        if (next.tx === v.tx && next.ty === v.ty) return v;
        followRef.current = "free";
        return next;
      });
    },
    [plot, bounds],
  );

  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const rect = container.getBoundingClientRect();
      zoomAt(e.clientX - rect.left, e.clientY - rect.top, Math.exp(-e.deltaY * ZOOM_WHEEL_FACTOR));
    };
    container.addEventListener("wheel", onWheel, { passive: false });
    return () => container.removeEventListener("wheel", onWheel);
    // Same portal caveat as the ResizeObserver: the listener follows the host.
  }, [zoomAt, isMaximized]);

  const { start: pinchStart, move: pinchMove, end: pinchEnd } = usePinchZoom(containerRef, zoomAt);

  const handlePointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (e.pointerType === "mouse" && e.button !== 0) return;
      const target = e.target as Element | null;
      if (target?.closest("[data-trajectory-controls]")) return;
      if (pinchStart(e)) {
        if (panStateRef.current?.moved) setIsDragging(false);
        panStateRef.current = null;
        return;
      }
      // Capturing here would steal the click from the node under the pointer,
      // so capture waits until the pointer actually starts panning.
      panStateRef.current = {
        pointerId: e.pointerId,
        startClientX: e.clientX,
        startClientY: e.clientY,
        startTx: 0,
        startTy: 0,
        moved: false,
      };
    },
    [pinchStart],
  );

  const handlePointerMove = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      if (pinchMove(e)) return;
      const ps = panStateRef.current;
      if (!ps || ps.pointerId !== e.pointerId) return;
      if (e.buttons === 0) {
        // The release went elsewhere: the page moved the canvas away from the pointer.
        panStateRef.current = null;
        setIsDragging(false);
        return;
      }
      const dx = e.clientX - ps.startClientX;
      const dy = e.clientY - ps.startClientY;
      if (!ps.moved && Math.hypot(dx, dy) > DRAG_THRESHOLD_PX) {
        ps.moved = true;
        // A new version can move the view between the press and the drag.
        ps.startTx = view.tx;
        ps.startTy = view.ty;
        setIsDragging(true);
        (e.currentTarget as Element).setPointerCapture?.(e.pointerId);
      }
      if (ps.moved) {
        const next = clampClimbView(
          { k: view.k, tx: ps.startTx + dx, ty: ps.startTy + dy },
          plot,
          bounds,
        );
        // A drag with nothing to move does not stop the climb from following new
        // versions. It starts again here, because one of them can move the view.
        if (followRef.current !== "free" && next.tx === view.tx && next.ty === view.ty) {
          ps.startClientX = e.clientX;
          ps.startClientY = e.clientY;
          ps.startTx = view.tx;
          ps.startTy = view.ty;
          return;
        }
        followRef.current = "free";
        setView(next);
      }
    },
    [plot, bounds, view, pinchMove],
  );

  const handlePointerUp = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      pinchEnd(e);
      const ps = panStateRef.current;
      if (!ps || ps.pointerId !== e.pointerId) return;
      panStateRef.current = null;
      if (ps.moved) {
        (e.currentTarget as Element).releasePointerCapture?.(e.pointerId);
        setIsDragging(false);
      }
    },
    [pinchEnd],
  );

  // A release that ends a pan must not also select the node it lands on.
  const handleSelect = useCallback(
    (id: string) => {
      if (panStateRef.current?.moved) return;
      onSelect(id);
    },
    [onSelect],
  );

  const zoomFromCenter = useCallback(
    (factor: number) => zoomAt(size.w / 2, size.h / 2, factor),
    [size.w, size.h, zoomAt],
  );
  const resetView = useCallback(() => {
    followRef.current = "start";
    setView(startView);
  }, [startView]);
  const isTransformed =
    view.k !== startView.k || view.tx !== startView.tx || view.ty !== startView.ty;
  const atZoomFloor = view.k <= restView.k;

  // A climb shrunk to fit a phone still needs a touch-sized node. The resting frame is
  // the smallest one, and half the narrowest version slot never reaches into a neighbor.
  const hitRadius = Math.max(
    CLIMB_LAYOUT.nodeRadius,
    Math.min(TOUCH_TARGET_PX / 2 / restView.k, CLIMB_LAYOUT.stepMin / 2),
  );

  const transform = `translate(${view.tx}, ${view.ty}) scale(${view.k})`;
  // Gridlines run past the last version to the edge of whatever is in view.
  const gridEnd = Math.max(layout.width, (size.w - view.tx) / view.k);
  const tickDecimals = decimalsOf(layout.ticks.map((tick) => tick.value));
  const tickLabels = layout.ticks.map((tick) => formatBlackboxScore(tick.value, tickDecimals));
  // Zoomed out, the axis texts keep a readable size, and the gridlines start
  // after the wider tick labels.
  const axisFontSize = Math.max(AXIS_FONT_SIZE, AXIS_MIN_PX / view.k);
  const tickWidth = Math.max(...tickLabels.map((label) => label.length)) * 0.6 * axisFontSize;
  const tickEnd = Math.max(CLIMB_LAYOUT.padStart - 4, tickWidth);
  // The edge of the canvas would cut "0.55" down to "5", which is another score,
  // so an axis text is drawn only where all of it is in view. All tick labels
  // count as wide as the widest: the scale stays or goes as one.
  const axisTextShown = (x: number, width: number, baseline: number) =>
    wholeOnCanvas(view, { x, y: baseline - axisFontSize, w: width, h: axisFontSize * 1.2 }, size);
  const captionShown = (text: string, baseline: number) =>
    axisTextShown(CLIMB_LAYOUT.padStart, text.length * 0.8 * axisFontSize, baseline);
  const scoreCaption = msg("climb.axis.score");
  const scoreCaptionY = CLIMB_LAYOUT.padTop - axisFontSize * 1.8;
  const versionCaption = `${msg("climb.axis.version")} →`;
  const versionCaptionY =
    layout.height - CLIMB_LAYOUT.padBottom + Math.max(34, axisFontSize * 1.8);
  // Too close together to read, only the two ends of the scale keep their label.
  const plotHeight = (layout.ticks[0]?.y ?? 0) - (layout.ticks.at(-1)?.y ?? 0);
  const allTicks = plotHeight / (layout.ticks.length - 1) >= axisFontSize * 1.2;
  const [first, second] = layout.points;
  const columnGap = first && second ? second.x - first.x : layout.width;
  const characters = Math.max(
    1,
    ...model.versions.map((v) => formatBlackboxScore(v.score, scoreDecimals).length),
  );
  const label = labelSize(view.k, SCORE_FONT_SIZE, characters, columnGap);
  // Zoomed out, the last score is wider than the room to the edge of the chart.
  const lastX = layout.points.at(-1)?.x ?? 0;
  const halfLabel = characters * 0.3 * SCORE_FONT_SIZE * label.scale;
  const lastLabelShift = Math.min(0, layout.width - lastX - halfLabel - 2 / view.k);
  // Set on the parent of the memoized climb, so a zoom step does not render it again.
  const labelVars = {
    "--climb-label-scale": label.scale,
    "--climb-last-label-shift": `${lastLabelShift}px`,
    ...Object.fromEntries(
      [1, 2, 3, 4].map((digits) => [
        `--climb-number-scale-${digits}`,
        numberScale(view.k, NUMBER_FONT_SIZE, digits, INNER_R),
      ]),
    ),
  } as React.CSSProperties;

  const body = (
    <div
      ref={containerRef}
      className={
        isMaximized
          ? "@container fixed inset-0 z-50 h-dvh w-screen overflow-hidden border-0"
          : "@container relative w-full overflow-hidden rounded-xl border border-border/60"
      }
      style={
        isMaximized
          ? { background: SURFACE_GRADIENT }
          : { height: PLOT_HEIGHT_PX + legendRoom, background: SURFACE_GRADIENT }
      }
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerCancel={handlePointerUp}
    >
      <svg
        width="100%"
        height="100%"
        viewBox={`0 0 ${Math.max(size.w, 1)} ${Math.max(size.h, 1)}`}
        preserveAspectRatio="xMidYMid meet"
        role="group"
        aria-label={msg("climb.a11y.chart_label")}
        className="block select-none"
        style={{
          direction: "ltr",
          cursor: isDragging ? "grabbing" : "grab",
          touchAction: "none",
        }}
      >
        <g transform={transform} style={labelVars}>
          <g aria-hidden="true">
            {layout.ticks.map((tick, i) => (
              <g key={tick.value}>
                <line
                  x1={tickEnd + 4}
                  x2={gridEnd}
                  y1={tick.y}
                  y2={tick.y}
                  stroke={GRID_LINE_COLOR}
                  strokeWidth={1}
                />
                {(allTicks || i === 0 || i === layout.ticks.length - 1) &&
                axisTextShown(tickEnd - tickWidth, tickWidth, tick.y + axisFontSize * 0.3) ? (
                  <text
                    x={tickEnd}
                    y={tick.y + axisFontSize * 0.3}
                    textAnchor="end"
                    fontSize={axisFontSize}
                    fill={AXIS_INK}
                    style={{ fontVariantNumeric: "tabular-nums" }}
                  >
                    {tickLabels[i]}
                  </text>
                ) : null}
              </g>
            ))}
            {captionShown(scoreCaption, scoreCaptionY) ? (
              <text
                x={CLIMB_LAYOUT.padStart}
                y={scoreCaptionY}
                fontSize={axisFontSize}
                fontWeight={600}
                fill={AXIS_INK}
                style={{ letterSpacing: "0.08em", textTransform: "uppercase" }}
              >
                {scoreCaption}
              </text>
            ) : null}
            {captionShown(versionCaption, versionCaptionY) ? (
              <text
                x={CLIMB_LAYOUT.padStart}
                y={versionCaptionY}
                fontSize={axisFontSize}
                fontWeight={600}
                fill={AXIS_INK}
                style={{ letterSpacing: "0.08em", textTransform: "uppercase" }}
              >
                {versionCaption}
              </text>
            ) : null}
          </g>
          <ClimbContent
            layout={layout}
            model={model}
            bestPoint={bestPoint}
            layers={layers}
            selectedId={selectedId}
            hoveredId={hoveredId}
            newestId={newestId}
            hitRadius={hitRadius}
            reduceMotion={reduceMotion}
            onSelect={handleSelect}
            onHover={setHoveredId}
            scoreDecimals={scoreDecimals}
            allLabels={label.fits}
            tallLabels={label.scale > TALL_LABEL_SCALE}
            onFocusPoint={handleFocus}
          />
        </g>
      </svg>

      <CanvasControlGroup data-trajectory-controls className="absolute end-3 top-3 z-10">
        <CanvasControlButton
          icon={Plus}
          label={msg("trajectory.controls.zoom_in")}
          onClick={() => zoomFromCenter(ZOOM_BUTTON_IN)}
        />
        <CanvasControlButton
          icon={Minus}
          label={msg("trajectory.controls.zoom_out")}
          onClick={() => zoomFromCenter(ZOOM_BUTTON_OUT)}
          disabled={atZoomFloor}
        />
        <CanvasControlButton
          icon={isTransformed ? ArrowCounterClockwise : Crosshair}
          label={msg("trajectory.controls.zoom_reset")}
          onClick={resetView}
        />
        <CanvasControlDivider />
        <span ref={fullscreenButton} className="contents">
          <CanvasControlButton
            icon={isMaximized ? ArrowsIn : ArrowsOut}
            label={
              isMaximized
                ? msg("trajectory.controls.fullscreen_exit")
                : msg("trajectory.controls.fullscreen_enter")
            }
            onClick={() => setIsMaximized((prev) => !prev)}
          />
        </span>
      </CanvasControlGroup>

      <div className="pointer-events-none absolute inset-x-0 bottom-0 z-10 flex justify-center px-3 pb-3">
        <div className="pointer-events-auto flex max-w-full flex-wrap items-center justify-center gap-x-3 gap-y-1.5 rounded-full border border-border/50 bg-background/80 px-3 py-1 text-[0.6875rem] text-muted-foreground backdrop-blur">
          <LegendToggle
            pressed={layers.improved}
            onToggle={() => toggleLayer("improved")}
            swatch={<RingSwatch color={IMPROVED_FILL} />}
            label={msg("climb.legend.improved")}
          />
          <LegendToggle
            pressed={layers.regressed}
            onToggle={() => toggleLayer("regressed")}
            swatch={<RingSwatch color={REGRESSED_FILL} />}
            label={msg("climb.legend.regressed")}
          />
          <LegendDivider />
          <LegendToggle
            pressed={layers.lineage}
            onToggle={() => toggleLayer("lineage")}
            swatch={
              <svg className="h-2.5 w-4" viewBox="0 0 16 10" aria-hidden="true">
                <path
                  d="M 1 8 C 8 8, 8 2, 15 2"
                  fill="none"
                  stroke={EDGE_STROKE}
                  strokeWidth="1.6"
                />
              </svg>
            }
            label={msg("climb.legend.lineage")}
          />
          <LegendDivider />
          <LegendToggle
            pressed={layers.winner}
            onToggle={() => toggleLayer("winner")}
            swatch={
              <span
                className="inline-block h-2.5 w-4 rounded-[2px]"
                style={{ background: WINNER_BADGE_FILL }}
              />
            }
            label={sentenceCase(TERMS.winningCandidate)}
          />
        </div>
      </div>
    </div>
  );

  if (isMaximized && typeof document !== "undefined") {
    return (
      <>
        <div
          aria-hidden
          className="w-full rounded-xl border border-border/60 opacity-40"
          style={{ height: PLOT_HEIGHT_PX + legendRoom, background: SURFACE_GRADIENT }}
        />
        {createPortal(body, document.body)}
      </>
    );
  }
  return body;
}

/**
 * The inline chart's place while the run loads. The hidden toggles wrap as the
 * legend's do, so the height is right in every language and at every width.
 */
export function ClimbChartBone() {
  return (
    <div
      className="relative min-h-(--climb-h) any-pointer-coarse:min-h-(--climb-h-coarse)"
      style={
        {
          "--climb-h": `${PLOT_HEIGHT_PX + LEGEND_ROOM_PX}px`,
          "--climb-h-coarse": `${PLOT_HEIGHT_PX + LEGEND_ROOM_COARSE_PX}px`,
        } as React.CSSProperties
      }
    >
      <Skeleton
        height="100%"
        borderRadius={12}
        containerClassName="absolute inset-0 block leading-none"
      />
      {/* mx-px stands for the chart's border. */}
      <div
        className="invisible mx-px flex justify-center px-3"
        style={{ paddingTop: PLOT_HEIGHT_PX + LEGEND_GAP_PX }}
      >
        <div className="flex max-w-full flex-wrap items-center justify-center gap-x-3 gap-y-1.5 border px-3 py-1 text-[0.6875rem]">
          {[
            { swatch: "w-2.5", label: msg("climb.legend.improved") },
            { swatch: "w-2.5", label: msg("climb.legend.regressed") },
            { swatch: "w-4", label: msg("climb.legend.lineage") },
            { swatch: "w-4", label: sentenceCase(TERMS.winningCandidate) },
          ].map(({ swatch, label }) => (
            <LegendToggle
              key={label}
              pressed
              onToggle={() => {}}
              swatch={<span className={swatch} />}
              label={label}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

interface ClimbContentProps {
  layout: ClimbLayout;
  model: ClimbModel;
  bestPoint: ClimbPoint | null;
  layers: LayerVisibility;
  selectedId: string | null;
  hoveredId: string | null;
  newestId: string | null;
  hitRadius: number;
  reduceMotion: boolean;
  onSelect: (id: string) => void;
  onHover: (id: string | null) => void;
  scoreDecimals?: number;
  // Off when the columns are too close: then only the winner, the selected and
  // the pointed-at score show.
  allLabels: boolean;
  tallLabels: boolean;
  onFocusPoint: (point: { x: number; y: number }, focusRadius: number) => void;
}

const ClimbContent = memo(function ClimbContent({
  layout,
  model,
  bestPoint,
  layers,
  selectedId,
  hoveredId,
  newestId,
  hitRadius,
  reduceMotion,
  onSelect,
  onHover,
  scoreDecimals,
  allLabels,
  tallLabels,
  onFocusPoint,
}: ClimbContentProps) {
  const R = CLIMB_LAYOUT.nodeRadius;
  const lastId = layout.points.at(-1)?.id;
  const pending = layout.pending;
  const pendingDone = model.pending?.scores.size ?? 0;
  const pendingTotal = model.pending?.total ?? 0;
  // The version being scored answers to its trial number, like the finished
  // ones answer to their candidate id, so it selects the same way.
  const pendingId = model.pending === null ? null : String(model.pending.index);
  const pendingSelected = pendingId !== null && pendingId === selectedId;
  const pendingHovered = pendingId !== null && pendingId === hoveredId;
  const activate = (id: string) => (e: React.KeyboardEvent) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onSelect(id);
    }
  };

  return (
    <>
      <LayerFade show={layers.lineage} reduceMotion={reduceMotion}>
        {layout.edges.map((edge) => (
          <LayerFade
            key={`edge-${edge.to.id}`}
            show={versionShown(edge.from, layers) && versionShown(edge.to, layers)}
            reduceMotion={reduceMotion}
          >
            <motion.path
              d={edgePath(edge.from, edge.to)}
              fill="none"
              stroke={EDGE_STROKE}
              strokeWidth={1.4}
              initial={reduceMotion ? false : { pathLength: 0, opacity: 0 }}
              animate={reduceMotion ? undefined : { pathLength: 1, opacity: 1 }}
              transition={reduceMotion ? undefined : { duration: 0.5, ease: "easeOut" }}
            />
          </LayerFade>
        ))}
        {pending !== null && bestPoint !== null ? (
          <LayerFade show={versionShown(bestPoint, layers)} reduceMotion={reduceMotion}>
            <path
              d={edgePath(bestPoint, pending)}
              fill="none"
              stroke={EDGE_STROKE}
              strokeWidth={1.2}
              strokeDasharray="3 3"
            />
          </LayerFade>
        ) : null}
      </LayerFade>

      <g>
        {layout.points.map((point) => {
          const { version } = point;
          const isSelected = point.id === selectedId;
          const isHovered = point.id === hoveredId;
          const isNewest = point.id === newestId;
          const isWinner = point.id === model.bestId;
          const winnerShown = isWinner && layers.winner;
          const focusRadius = R + (winnerShown ? 17 : 9);
          // The seed is the baseline the climb starts from, not a version the
          // harness wrote, so it keeps its ring and number but no disc.
          const isSeed = version.candidate.parent_id === null;
          const shown = versionShown(point, layers);
          const coreStroke = isSelected
            ? NODE_CORE_STROKE_SELECTED
            : isHovered
              ? NODE_CORE_STROKE_HOVER
              : NODE_CORE_STROKE;
          const number = displayCandidateId(point.id);
          // Zoomed out, a readable badge is wider than the last column and the
          // canvas would cut it; the gold ring and the legend still name the winner.
          const badgeShown = layers.winner && !tallLabels;
          const score = formatBlackboxScore(version.score, scoreDecimals);
          // A node grows from the center of its ring. Motion's default is the
          // middle of the box, and the label pulls that down. In `style`, not in
          // `initial`: the point moves when the width of the canvas is known.
          const growOrigin = { originX: `${point.x}px`, originY: `${point.y}px` };
          return (
            <LayerFade key={point.id} show={shown} reduceMotion={reduceMotion}>
              <motion.g
                role="button"
                aria-label={formatMsg("climb.a11y.node_label", {
                  id: number,
                  score,
                })}
                aria-pressed={isSelected}
                tabIndex={shown ? 0 : -1}
                onMouseEnter={() => onHover(point.id)}
                onMouseLeave={() => onHover(null)}
                onClick={() => onSelect(point.id)}
                onKeyDown={activate(point.id)}
                onFocus={(e) => {
                  if (e.currentTarget.matches(":focus-visible")) onFocusPoint(point, focusRadius);
                }}
                initial={reduceMotion ? false : { scale: isNewest ? 0 : 0.7, opacity: 0 }}
                animate={reduceMotion ? undefined : { scale: 1, opacity: 1 }}
                transition={
                  reduceMotion ? undefined : { duration: 0.45, ease: [0.2, 0.8, 0.2, 1] }
                }
                className="group/node outline-none"
                style={{ cursor: "pointer", transformBox: "view-box", ...growOrigin }}
              >
                <g transform={`translate(${point.x} ${point.y})`}>
                  <FocusRing radius={focusRadius} />
                </g>
                {/* A ring has no fill, so without this disc a click in its middle hits nothing. */}
                <circle data-node-hit cx={point.x} cy={point.y} r={hitRadius} fill="transparent" />
                {isNewest && !reduceMotion ? (
                  <motion.circle
                    cx={point.x}
                    cy={point.y}
                    r={R}
                    fill="none"
                    stroke={WINNER_INDICATOR}
                    strokeWidth="1.6"
                    initial={{ r: R, opacity: 0.6 }}
                    animate={{ r: R * 2.2, opacity: 0 }}
                    transition={{ duration: 1.2, ease: "easeOut", repeat: 2 }}
                  />
                ) : null}
                {isSelected ? (
                  <circle
                    cx={point.x}
                    cy={point.y}
                    r={R + 5}
                    fill="none"
                    stroke={NODE_CORE_STROKE_SELECTED}
                    strokeWidth={1.5}
                    strokeOpacity={0.7}
                  />
                ) : null}
                {isWinner ? (
                  <LayerFade show={layers.winner} reduceMotion={reduceMotion}>
                    <circle
                      cx={point.x}
                      cy={point.y}
                      r={R + 11}
                      fill="none"
                      stroke={WINNER_HALO}
                      strokeWidth={3}
                    />
                    {reduceMotion ? null : (
                      <motion.circle
                        cx={point.x}
                        cy={point.y}
                        r={R + 4}
                        fill="none"
                        stroke={WINNER_INDICATOR}
                        strokeWidth={1.4}
                        initial={{ opacity: 0.5, r: R + 4 }}
                        animate={{ opacity: [0.5, 0.12, 0.5], r: [R + 4, R + 10, R + 4] }}
                        transition={{ duration: 3.2, ease: "easeInOut", repeat: Infinity }}
                      />
                    )}
                    <circle
                      cx={point.x}
                      cy={point.y}
                      r={R + 4}
                      fill="none"
                      stroke={WINNER_INDICATOR}
                      strokeWidth={2.6}
                    />
                  </LayerFade>
                ) : null}
                <circle
                  cx={point.x}
                  cy={point.y}
                  r={RING_R}
                  fill="none"
                  stroke={SCORE_TRACK_STROKE}
                  strokeWidth={CLIMB_LAYOUT.ringThickness}
                />
                {arc(
                  point.x,
                  point.y,
                  RING_R,
                  CLIMB_LAYOUT.ringThickness,
                  version.improved ? IMPROVED_FILL : REGRESSED_FILL,
                  ringFraction(version.score, layout.domain),
                )}
                {isSeed ? null : (
                  <circle
                    cx={point.x}
                    cy={point.y}
                    r={INNER_R}
                    fill={winnerShown ? WINNER_FILL : NODE_CORE_FILL}
                    stroke={coreStroke}
                    strokeWidth={isSelected ? 1.4 : 0.8}
                    style={{
                      transition: "fill 250ms ease, stroke 120ms ease, stroke-width 120ms ease",
                    }}
                  />
                )}
                {/* A run whose candidates are all seeds would otherwise be a row of identical rings. */}
                <text
                  data-node-number
                  x={point.x}
                  y={point.y + 4.5}
                  textAnchor="middle"
                  fontFamily="var(--font-mono, monospace)"
                  fontSize={NUMBER_FONT_SIZE}
                  fontWeight={700}
                  fill={
                    winnerShown && !isSeed ? "var(--tree-winner-number)" : "var(--foreground)"
                  }
                  pointerEvents="none"
                  style={{
                    transform: `scale(var(--climb-number-scale-${Math.min(4, number.length)}))`,
                    transformOrigin: `${point.x}px ${point.y}px`,
                  }}
                >
                  {number}
                </text>
                {allLabels || isWinner || isSelected || isHovered ? (
                  <g transform={`translate(${point.x} ${point.y})`}>
                    <g style={point.id === lastId ? LAST_LABEL_STYLE : LABEL_STYLE}>
                      {isWinner ? (
                        <LayerFade show={badgeShown} reduceMotion={reduceMotion}>
                          <WinnerBadge x={0} y={0} />
                        </LayerFade>
                      ) : null}
                      <motion.g
                        initial={false}
                        animate={{ y: isWinner && !badgeShown ? -20 : 0 }}
                        transition={
                          reduceMotion ? { duration: 0 } : { duration: 0.25, ease: "easeOut" }
                        }
                      >
                        <text
                          data-node-score
                          y={isWinner ? 30 : 10}
                          textAnchor="middle"
                          fontFamily="var(--font-mono, monospace)"
                          fontSize={SCORE_FONT_SIZE}
                          fontWeight={600}
                          fill="color-mix(in srgb, var(--foreground) 72%, transparent)"
                          stroke={LABEL_HALO}
                          strokeWidth={2.5}
                          strokeLinejoin="round"
                          pointerEvents="none"
                          style={{ fontVariantNumeric: "tabular-nums", paintOrder: "stroke" }}
                        >
                          {score}
                        </text>
                      </motion.g>
                    </g>
                  </g>
                ) : null}
              </motion.g>
            </LayerFade>
          );
        })}

        {pending !== null && model.pending !== null && pendingId !== null ? (
          <motion.g
            key={`pending-${model.pending.index}`}
            role="button"
            aria-label={formatMsg("climb.a11y.pending_label", {
              id: displayCandidateId(String(model.pending.index)),
              done: pendingDone,
              total: pendingTotal,
            })}
            aria-pressed={pendingSelected}
            tabIndex={0}
            onMouseEnter={() => onHover(pendingId)}
            onMouseLeave={() => onHover(null)}
            onClick={() => onSelect(pendingId)}
            onKeyDown={activate(pendingId)}
            onFocus={(e) => {
              if (e.currentTarget.matches(":focus-visible")) onFocusPoint(pending, R + 17);
            }}
            initial={reduceMotion ? false : { opacity: 0, y: pending.y }}
            animate={{ opacity: 1, y: pending.y }}
            transition={reduceMotion ? { duration: 0 } : { duration: 0.6, ease: "easeOut" }}
            className="group/node outline-none"
            style={{ cursor: "pointer" }}
          >
            <circle data-node-hit cx={pending.x} cy={0} r={hitRadius} fill="transparent" />
            {pendingSelected ? (
              <circle
                cx={pending.x}
                cy={0}
                r={R + 9}
                fill="none"
                stroke={NODE_CORE_STROKE_SELECTED}
                strokeWidth={1.5}
                strokeOpacity={0.7}
              />
            ) : null}
            <g transform={`translate(${pending.x} 0)`}>
              <FocusRing radius={R + 17} />
            </g>
            {reduceMotion ? (
              <circle
                cx={pending.x}
                cy={0}
                r={R + 4}
                fill="none"
                stroke={PENDING_STROKE}
                strokeWidth={1.2}
                strokeDasharray="4 4"
              />
            ) : (
              <motion.circle
                cx={pending.x}
                cy={0}
                r={R + 4}
                fill="none"
                stroke={PENDING_STROKE}
                strokeWidth={1.2}
                pathLength={1}
                strokeDasharray="0.08 0.06"
                animate={{ strokeDashoffset: [0, -1] }}
                transition={{ duration: 6, ease: "linear", repeat: Infinity }}
              />
            )}
            <circle
              cx={pending.x}
              cy={0}
              r={RING_R}
              fill="none"
              stroke={SCORE_TRACK_STROKE}
              strokeWidth={CLIMB_LAYOUT.ringThickness}
            />
            {arc(
              pending.x,
              0,
              RING_R,
              CLIMB_LAYOUT.ringThickness,
              PENDING_PROGRESS,
              pendingTotal > 0 ? pendingDone / pendingTotal : 0,
            )}
            <circle
              cx={pending.x}
              cy={0}
              r={INNER_R}
              fill={NODE_CORE_FILL}
              stroke={
                pendingSelected
                  ? NODE_CORE_STROKE_SELECTED
                  : pendingHovered
                    ? NODE_CORE_STROKE_HOVER
                    : NODE_CORE_STROKE
              }
              strokeWidth={pendingSelected ? 1.4 : 0.8}
            />
            <text
              x={pending.x}
              y={4}
              textAnchor="middle"
              fontFamily="var(--font-mono, monospace)"
              fontSize="10.5"
              fontWeight={700}
              fill="var(--foreground)"
              pointerEvents="none"
              style={{
                fontVariantNumeric: "tabular-nums",
                transform: `scale(var(--climb-number-scale-${Math.min(4, `${pendingDone}/${pendingTotal}`.length)}))`,
                transformOrigin: `${pending.x}px 0px`,
              }}
            >
              {pendingDone}/{pendingTotal}
            </text>
            <text
              x={pending.x}
              y={R + 14}
              textAnchor="middle"
              fontFamily="var(--font-mono, monospace)"
              fontSize="10.5"
              fontWeight={600}
              fill="color-mix(in srgb, var(--foreground) 72%, transparent)"
              stroke={LABEL_HALO}
              strokeWidth={2.5}
              strokeLinejoin="round"
              pointerEvents="none"
              style={{
                paintOrder: "stroke",
                transform: "scale(var(--climb-label-scale))",
                transformOrigin: `${pending.x}px ${R + 4}px`,
              }}
            >
              {displayCandidateId(String(model.pending.index))}
            </text>
          </motion.g>
        ) : null}
      </g>
    </>
  );
});

// Labels hang from the bottom edge of the ring and grow downward from there.
const LABEL_STYLE = {
  transform: `translateY(${CLIMB_LAYOUT.nodeRadius + 4}px) scale(var(--climb-label-scale))`,
} as const;

const LAST_LABEL_STYLE = {
  transform: `translateX(var(--climb-last-label-shift)) ${LABEL_STYLE.transform}`,
} as const;

function LayerFade({
  show,
  reduceMotion,
  children,
}: {
  show: boolean;
  reduceMotion: boolean;
  children: React.ReactNode;
}) {
  return (
    <motion.g
      initial={false}
      animate={{ opacity: show ? 1 : 0 }}
      transition={reduceMotion ? { duration: 0 } : { duration: 0.25, ease: "easeOut" }}
      style={{ pointerEvents: show ? "auto" : "none" }}
    >
      {children}
    </motion.g>
  );
}

function WinnerBadge({ x, y }: { x: number; y: number }) {
  const label = msg("trajectory.node.winning_label");
  // SVG text can't auto-size its background rect, so estimate the label's
  // width from its glyph count (~5.6px per glyph at 9.5px bold Heebo).
  const w = Math.round(label.length * 5.6) + 14;
  const h = 16;
  const top = y + 4;
  return (
    <g pointerEvents="none">
      <rect x={x - w / 2} y={top} width={w} height={h} rx={3} ry={3} fill={WINNER_BADGE_FILL} />
      <text
        x={x}
        y={top + h / 2 + 3.4}
        textAnchor="middle"
        fontFamily='"Heebo", "Assistant", system-ui, sans-serif'
        fontSize="9.5"
        fontWeight={700}
        letterSpacing="0.4"
        fill={WINNER_BADGE_INK}
      >
        {label}
      </text>
    </g>
  );
}

function RingSwatch({ color }: { color: string }) {
  return (
    <svg className="size-2.5" viewBox="0 0 10 10" aria-hidden="true">
      <circle cx="5" cy="5" r="3.5" fill="none" stroke={SCORE_TRACK_STROKE} strokeWidth="3" />
      <circle
        cx="5"
        cy="5"
        r="3.5"
        fill="none"
        stroke={color}
        strokeWidth="3"
        pathLength={1}
        strokeDasharray="0.65 0.35"
        strokeDashoffset={-0.75}
      />
    </svg>
  );
}

function LegendToggle({
  swatch,
  label,
  pressed,
  onToggle,
}: {
  swatch: React.ReactNode;
  label: string;
  pressed: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onToggle}
      className={cn(
        "inline-flex min-h-[24px] cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-md px-1.5 py-0.5 press duration-150 hover:bg-accent/70 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        !pressed && "opacity-40",
      )}
    >
      {swatch}
      <span>{label}</span>
    </button>
  );
}

// Hidden where the legend can wrap: a divider alone at the end of a row divides
// nothing. The widest legend of all languages is 655px in one row.
function LegendDivider() {
  return <span aria-hidden="true" className="hidden h-3 w-px bg-border/70 @2xl:inline-block" />;
}
