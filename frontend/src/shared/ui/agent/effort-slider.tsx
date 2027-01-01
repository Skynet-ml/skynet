"use client";

import * as React from "react";
import {
  effortCharge,
  effortFill,
  fillMotion,
  sliderStops,
  stepEffort,
} from "@/shared/lib/effort-slider";
import type { PriceRange } from "@/shared/lib/model-catalog";
import { effortLabel } from "@/shared/lib/model-efforts";
import { msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { ArrowCounterClockwise, CaretRight, Lightning } from "@/shared/ui/icons";
import { TooltipButton } from "@/shared/ui/tooltip-button";

// Track height in px; the thumb is a little taller than the track.
const TRACK_PX = 14;
// A short spring: the fill and thumb overshoot a hair and settle.
const SPRING =
  "duration-[320ms] ease-[cubic-bezier(0.34,1.3,0.64,1)] motion-reduce:transition-none";

// Angles (0deg points along the track toward the top level, negative is up),
// periods and delays for the idle sparks; uneven so they never fall in step.
// No angle points within 60deg of straight ahead or steeply down: the top
// level puts the thumb near the panel edge, and a bolt must stay inside it.
const SPARKS = [
  { a: -70, t: 1.3, delay: 0 },
  { a: 150, t: 1.7, delay: 0.45 },
  { a: -115, t: 1.1, delay: 0.8 },
  { a: 165, t: 1.9, delay: 0.2 },
  { a: -140, t: 1.5, delay: 1.05 },
  { a: -90, t: 2.1, delay: 0.6 },
];

// Gives a spark a new angle and length each cycle, so the bolts seem to jump.
// Upward bolts take -60 to -170deg; a few go back and down, at 140 to 170deg.
function rejumpSpark(e: React.AnimationEvent<HTMLSpanElement>) {
  const el = e.currentTarget;
  const angle = Math.random() < 0.75 ? -60 - Math.random() * 110 : 140 + Math.random() * 30;
  el.style.setProperty("--spark-a", `${Math.round(angle)}deg`);
  el.style.setProperty("--spark-r", (0.7 + Math.random() * 0.7).toFixed(2));
}

// Vertical position (% of the fill), period and delay for each streak of
// current along the fill at the top level.
const STREAKS = [
  { y: 22, t: 1.4, delay: 0 },
  { y: 58, t: 1.1, delay: 0.5 },
  { y: 38, t: 1.7, delay: 0.95 },
];

function Streak() {
  return (
    <svg viewBox="0 0 60 8" preserveAspectRatio="none" className="block size-full" aria-hidden>
      <path
        d="M0 4 14 3 22 5.5 34 2.5 44 4.6 60 3.6"
        fill="none"
        stroke="currentColor"
        strokeWidth="0.9"
        strokeLinecap="round"
        strokeLinejoin="round"
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

function Bolt() {
  return (
    <svg viewBox="0 0 12 7" className="block size-full overflow-visible" aria-hidden>
      <path
        d="M0 3.5 3.5 1.2 5.6 4.6 8.4 1.6 12 3.4"
        fill="none"
        stroke="var(--effort-volt)"
        strokeWidth="2.6"
        strokeLinecap="round"
        strokeLinejoin="round"
        opacity="0.55"
      />
      <path
        d="M0 3.5 3.5 1.2 5.6 4.6 8.4 1.6 12 3.4"
        fill="none"
        stroke="var(--effort-arc)"
        strokeWidth="1.1"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

const REDUCED = "(prefers-reduced-motion: reduce)";

function useReducedMotion(): boolean {
  return React.useSyncExternalStore(
    (notify) => {
      if (typeof window.matchMedia !== "function") return () => {};
      const query = window.matchMedia(REDUCED);
      query.addEventListener("change", notify);
      return () => query.removeEventListener("change", notify);
    },
    () => typeof window.matchMedia === "function" && window.matchMedia(REDUCED).matches,
    () => false,
  );
}

const preventDefault = (e: Event) => e.preventDefault();

/** The screen-reader hint for a slider level; `null` is the model default. */
export function effortHint(level: string | null): string {
  switch (level) {
    case "none":
      return msg("agent.model_menu.effort_none_hint");
    case "minimal":
      return msg("agent.model_menu.effort_minimal_hint");
    case "low":
      return msg("agent.model_menu.effort_low_hint");
    case "medium":
      return msg("agent.model_menu.effort_medium_hint");
    case "high":
      return msg("agent.model_menu.effort_high_hint");
    case "xhigh":
      return msg("agent.model_menu.effort_xhigh_hint");
    case "max":
    case "ultrathink":
    case "ultra":
    case "persistent":
      return msg("agent.model_menu.effort_max_hint");
    default:
      return msg("agent.model_menu.effort_default_hint");
  }
}

/** One speed tier toggle; `price` is its live price range as multiples of the standard price. */
interface SpeedTier {
  on: boolean;
  onChange: (on: boolean) => void;
  price?: PriceRange | null;
}

// One decimal is enough to tell 1.8x from 2x; a range shows that providers price the tier differently.
const priceTimes = ([low, high]: PriceRange) => {
  const fmt = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: 1 });
  return fmt(low) === fmt(high) ? fmt(low) : `${fmt(low)}–${fmt(high)}`;
};

interface EffortSliderProps {
  efforts: readonly string[];
  value: string | null;
  onChange: (effort: string | null) => void;
  /**
   * Called with the level under the pointer when a press on the track ends, also when the level is
   * the same. A cancelled press calls nothing. Given, the track takes no focus.
   */
  onCommit?: (effort: string | null) => void;
  /** The model the levels belong to; absent shows no model line. */
  modelName?: string;
  /** The model as the picker button shows it, with its icons; `modelName` stays its accessible name. */
  modelLabel?: React.ReactNode;
  /** Opens or closes the model list; the model name becomes its button. */
  onPickModel?: () => void;
  /** Whether the model list above the slider is open. */
  modelsOpen?: boolean;
  hintFor: (level: string | null) => string;
  /** The fast mode toggle; absent when the model does not take fast mode. */
  fast?: SpeedTier | null;
  /** The Ultrafast tier toggle; absent when the model has no Ultrafast endpoint. */
  ultrafast?: SpeedTier | null;
  /**
   * The level reset picks for a model whose default runs without thinking.
   * Given, the track has no default stop and starts at the lowest level.
   */
  defaultLevel?: string;
  /** Shows the reset button; the model settings dialog hides it. */
  showReset?: boolean;
}

/**
 * The effort picker for a reasoning model: a track from the model default to
 * the top level, with arrow keys and, on models that take it, a fast mode
 * toggle. The first stop and Home reach the default.
 */
export const EffortSlider = React.forwardRef<HTMLDivElement, EffortSliderProps>(
  function EffortSlider(
    {
      efforts,
      value,
      onChange,
      onCommit,
      modelName,
      modelLabel,
      onPickModel,
      modelsOpen = false,
      hintFor,
      fast,
      ultrafast,
      defaultLevel,
      showReset: resetShown = true,
    },
    ref,
  ) {
    // A model with no effort levels keeps only its name line and speed toggle.
    const hasLevels = efforts.length > 0;
    const showReset = resetShown && hasLevels;
    const withDefault = defaultLevel === undefined;
    const stops = sliderStops(efforts, withDefault);
    const index = Math.max(0, stops.indexOf(value));
    const level = stops[index] ?? null;
    const resetTo = defaultLevel ?? null;
    const fill = effortFill(efforts, level, withDefault);
    const motion = fillMotion(fill);
    const charge = effortCharge(efforts, level, useReducedMotion());
    // Each step up remounts the burst, so its flash and spray play once.
    const [seen, setSeen] = React.useState({ index, burst: 0 });
    if (seen.index !== index) {
      setSeen({
        index,
        burst: index > seen.index ? seen.burst + 1 : seen.burst,
      });
    }
    const label = level ? effortLabel(level) : msg("agent.model_menu.effort_default");
    const hintId = React.useId();
    const trackRef = React.useRef<HTMLDivElement>(null);
    const dragging = React.useRef(false);
    const [hovered, setHovered] = React.useState<number | null>(null);

    const speed = ultrafast?.on ? "ultrafast" : fast?.on ? "fast" : "off";
    // One button holds both tiers: a click turns Fast on or off, and the second click of a double
    // click picks Ultrafast. A keyboard press (detail 0) steps through the tiers instead.
    const pickSpeed = (clicks: number) => {
      const setTier = (tier: "off" | "fast" | "ultrafast") => {
        if (tier === "ultrafast") ultrafast?.onChange(true);
        else if (ultrafast?.on) ultrafast.onChange(false);
        if (tier === "fast") fast?.onChange(true);
        else if (fast?.on && tier === "off") fast.onChange(false);
      };
      if (clicks >= 2 && ultrafast) setTier("ultrafast");
      else if (clicks === 0 && ultrafast)
        setTier(speed === "off" && fast ? "fast" : speed === "ultrafast" ? "off" : "ultrafast");
      else if (clicks === 1) setTier(speed === "off" && fast ? "fast" : speed === "off" ? "ultrafast" : "off");
      else setTier(speed === "off" ? "fast" : "off");
    };

    const isRtl = (el: Element | null) => !!el && getComputedStyle(el).direction === "rtl";

    const stopAt = (clientX: number): number | null => {
      const track = trackRef.current;
      if (!track || stops.length < 2) return null;
      const rect = track.getBoundingClientRect();
      const scale = track.offsetWidth > 0 ? rect.width / track.offsetWidth : 1;
      const inset = TRACK_PX * scale;
      const along = (isRtl(track) ? rect.right - clientX : clientX - rect.left) - inset / 2;
      const at = Math.round((along / (rect.width - inset)) * (stops.length - 1));
      return Math.min(stops.length - 1, Math.max(0, at));
    };

    const pickAt = (clientX: number) => {
      const at = stopAt(clientX);
      if (at === null) return;
      const next = stops[at] ?? null;
      if (next !== level) onChange(next);
    };

    // A touch also sends mouse events after its release. The commit can close the slider, and then
    // they would press what is under it. The listener has no cleanup: the release comes after the close.
    const commits = Boolean(onCommit);
    React.useEffect(() => {
      if (commits) trackRef.current?.addEventListener("touchend", preventDefault);
    }, [commits]);

    // The thumb's center travels inside the track, half a track height from
    // each end, so the end stops sit inside the pill.
    const inset = TRACK_PX / 2;
    const at = (t: number) => `calc(${inset}px + (100% - ${TRACK_PX}px) * ${t})`;
    const levelLabel = (
      <span
        key={level ?? "default"}
        dir="auto"
        className={cn(
          "effort-level text-xl font-medium leading-7 tracking-[-0.01em]",
          "motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-bottom-1 motion-safe:duration-200",
        )}
      >
        {label}
      </span>
    );
    return (
      // Radix menus block Tab; letting it through reaches the fast button.
      <div
        className="effort-charge flex w-full flex-col gap-0 rounded-[inherit] px-3.5 pb-3.5 pt-3"
        style={{ "--effort-heat": charge.heat } as React.CSSProperties}
        onKeyDown={(e) => {
          if (e.key === "Tab") e.stopPropagation();
        }}
      >
        <div className="flex items-start gap-2 rounded-[inherit]">
          {fast || ultrafast ? (
            <TooltipButton
              side="top"
              tooltip={
                <span className="flex flex-col">
                  <span>{msg(ultrafast ? "agent.model_menu.fast_double" : "agent.model_menu.fast")}</span>
                  {fast?.price ? (
                    <span>{msg("agent.model_menu.fast_price", { range: priceTimes(fast.price) })}</span>
                  ) : null}
                  {ultrafast?.price ? (
                    <span>{msg("agent.model_menu.ultrafast_price", { range: priceTimes(ultrafast.price) })}</span>
                  ) : null}
                </span>
              }
            >
              <button
                type="button"
                aria-pressed={speed !== "off"}
                aria-label={msg(speed === "ultrafast" ? "agent.model_menu.ultrafast" : "agent.model_menu.fast")}
                onClick={(e) => pickSpeed(e.detail)}
                className={cn(
                  "group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 flex h-6 min-w-6 shrink-0 items-center justify-center rounded-full px-0.5 press duration-150 ease-out motion-reduce:transition-none",
                  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  speed !== "off"
                    ? "text-primary hover:bg-primary/10"
                    : "text-muted-foreground hover:bg-accent/60 hover:text-foreground",
                )}
              >
                <SpeedBolts ultrafast={speed === "ultrafast"} filled={speed !== "off"} />
              </button>
            </TooltipButton>
          ) : null}
          {onPickModel ? (
            <button
              type="button"
              aria-label={`${msg("agent.model_menu.label")}: ${modelName}`}
              aria-expanded={modelsOpen}
              onClick={onPickModel}
              className={cn(
                "flex min-w-0 flex-1 cursor-pointer flex-col items-center px-2 text-muted-foreground transition-colors duration-150 motion-reduce:transition-none",
                "hover:bg-accent/60",
                hasLevels && "rounded-soft",
                // A side with no button lets the hover reach the panel edge, like the add-provider row.
                // The padding keeps the name centered under the panel.
                !(fast || ultrafast) && cn("-ms-3.5 rounded-s-none", showReset ? "ps-[3.625rem]" : "ps-[1.375rem]"),
                !showReset && cn("-me-3.5 rounded-e-none", fast || ultrafast ? "pe-[3.375rem]" : "pe-[1.375rem]"),
                // With no slider below, the button is the whole panel, so the hover fills its height too.
                !hasLevels && "-mb-3.5 -mt-3 pb-3.5 pt-3",
                "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                !hasLevels && cn("rounded-[inherit] focus-visible:ring-inset", (fast || ultrafast) && "rounded-s-soft"),
              )}
            >
              {hasLevels && levelLabel}
              <span className="flex max-w-full items-center justify-center gap-1 text-base font-normal">
                {modelLabel ?? (
                  <span className="min-w-0 truncate" dir="ltr">
                    {modelName}
                  </span>
                )}
                <CaretRight
                  aria-hidden
                  className={cn(
                    "size-3.5 shrink-0 transition-transform duration-200 motion-reduce:transition-none",
                    modelsOpen && "-rotate-90",
                  )}
                />
              </span>
            </button>
          ) : (
            <div className="flex min-w-0 flex-1 flex-col items-center">{hasLevels && levelLabel}</div>
          )}
          {showReset && (
            <TooltipButton side="top" tooltip={msg("agent.model_menu.effort_reset")}>
              <button
                type="button"
                aria-label={msg("agent.model_menu.effort_reset")}
                aria-disabled={level === resetTo}
                onClick={() => {
                  if (level !== resetTo) onChange(resetTo);
                }}
                className={cn(
                  "group/reset flex size-7 shrink-0 cursor-pointer items-center justify-center rounded-full text-muted-foreground",
                  "transition-[background-color,color,scale] duration-150 motion-reduce:transition-none",
                  "hover:bg-accent hover:text-foreground active:scale-90 motion-reduce:active:scale-100",
                  // At the default there is nothing to reset, so the button stays still.
                  "aria-disabled:cursor-default aria-disabled:opacity-40 aria-disabled:hover:bg-transparent aria-disabled:hover:text-muted-foreground aria-disabled:active:scale-100",
                  "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                )}
              >
                <ArrowCounterClockwise
                  aria-hidden
                  className={cn(
                    "size-4 transition-transform duration-300 ease-out motion-reduce:transition-none",
                    // The arrow turns back on hover, so the button shows what it does.
                    "group-hover/reset:-rotate-[60deg] group-aria-disabled/reset:rotate-0",
                  )}
                />
              </button>
            </TooltipButton>
          )}
        </div>

        {!onPickModel && modelName ? (
          <span className="max-w-full truncate px-1.5 py-0 text-sm text-muted-foreground" dir="ltr">
            {modelName}
          </span>
        ) : null}

        <div
          hidden={!hasLevels}
          ref={(el) => {
            trackRef.current = el;
            if (typeof ref === "function") ref(el);
            else if (ref) ref.current = el;
          }}
          role="slider"
          tabIndex={onCommit ? -1 : 0}
          aria-label={msg("agent.model_menu.effort_label")}
          aria-valuemin={0}
          aria-valuemax={stops.length - 1}
          aria-valuenow={index}
          aria-valuetext={msg("agent.model_menu.effort_slider_value", {
            level: label,
            index: index + 1,
            count: stops.length,
          })}
          aria-describedby={hintId}
          onKeyDown={(e) => {
            const next = stepEffort(efforts, level, e.key, isRtl(e.currentTarget), withDefault);
            if (next === undefined) return;
            // Radix reads arrows as menu moves (Left closes the submenu).
            e.preventDefault();
            e.stopPropagation();
            if (next !== level) onChange(next);
          }}
          onPointerDown={(e) => {
            dragging.current = true;
            e.currentTarget.setPointerCapture(e.pointerId);
            pickAt(e.clientX);
          }}
          onPointerMove={(e) => {
            if (dragging.current) pickAt(e.clientX);
            else if (e.pointerType === "mouse") setHovered(stopAt(e.clientX));
          }}
          onPointerLeave={() => setHovered(null)}
          onPointerUp={(e) => {
            const pressed = dragging.current;
            dragging.current = false;
            if (!pressed || !onCommit) return;
            const at = stopAt(e.clientX);
            onCommit(at === null ? level : (stops[at] ?? null));
          }}
          onPointerCancel={() => {
            dragging.current = false;
          }}
          className={cn(
            "group relative mt-2 h-5 cursor-pointer touch-none rounded-full",
            "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
          )}
        >
          {/* The glow sits outside the track, which clips the fill to its pill. */}
          <span
            aria-hidden
            data-pulse={charge.pulse || undefined}
            className={cn(
              "effort-glow pointer-events-none absolute start-0 top-1/2 h-3.5 -translate-y-1/2 rounded-full transition-[width]",
              SPRING,
            )}
            style={{
              width: `calc(${TRACK_PX}px + (100% - ${TRACK_PX}px) * ${fill})`,
            }}
          />
          <div className="absolute inset-x-0 top-1/2 h-3.5 -translate-y-1/2 overflow-hidden rounded-full bg-muted shadow-[inset_0_1px_2px_rgb(0_0_0/0.08)] dark:bg-foreground/10">
            <div
              className={cn(
                "effort-fill absolute inset-y-0 start-0 overflow-hidden rounded-full shadow-[inset_0_1px_0_rgb(255_255_255/0.16)] transition-[width]",
                SPRING,
              )}
              style={{
                width: `calc(${TRACK_PX}px + (100% - ${TRACK_PX}px) * ${fill})`,
              }}
            >
              {charge.pulse &&
                charge.heat === 1 &&
                STREAKS.map((s) => (
                  <span
                    key={s.y}
                    aria-hidden
                    className="effort-streak"
                    style={
                      {
                        top: `calc(${s.y}% - 3px)`,
                        "--streak-t": `${s.t}s`,
                        "--streak-delay": `${s.delay}s`,
                      } as React.CSSProperties
                    }
                  >
                    <Streak />
                  </span>
                ))}
              {motion && charge.heat > 0 && (
                // Keyed by level so a new level starts its sweep from the start.
                <span
                  key={level ?? "default"}
                  aria-hidden
                  className="effort-sweep"
                  style={
                    {
                      "--sweep-seconds": `${motion.seconds}s`,
                      "--sweep-strength": motion.strength,
                    } as React.CSSProperties
                  }
                />
              )}
            </div>
          </div>
          {stops.map((stop, i) => (
            <span
              key={stop ?? "default"}
              aria-hidden
              className={cn(
                "pointer-events-none absolute top-1/2 size-1 -translate-x-1/2 -translate-y-1/2 rounded-full rtl:translate-x-1/2",
                "transition-[scale,background-color] duration-150 ease-out motion-reduce:transition-none",
                i <= index ? "bg-primary-foreground/60" : "bg-muted-foreground/45",
                hovered === i &&
                  i !== index &&
                  (i < index
                    ? "scale-[1.75] bg-primary-foreground"
                    : "scale-[1.75] bg-foreground/80"),
              )}
              style={{
                insetInlineStart: at(i / Math.max(1, stops.length - 1)),
              }}
            />
          ))}
          <span
            aria-hidden
            data-pulse={charge.pulse || undefined}
            className={cn(
              "effort-thumb-glow pointer-events-none absolute top-1/2 size-9 -translate-x-1/2 -translate-y-1/2 rounded-full rtl:translate-x-1/2",
              "transition-[inset-inline-start]",
              SPRING,
            )}
            style={{ insetInlineStart: at(fill) }}
          />
          <span
            aria-hidden
            className={cn(
              "effort-thumb absolute top-1/2 size-5 -translate-x-1/2 -translate-y-1/2 rounded-full rtl:translate-x-1/2",
              "bg-white ring-1 ring-black/[0.06]",
              "group-hover:scale-[1.06] group-active:scale-[1.12]",
              "transition-[inset-inline-start,scale]",
              SPRING,
            )}
            style={{ insetInlineStart: at(fill) }}
          />
          {/* A zero-size anchor on the thumb's center; mirrored in RTL so the
              bolts fly toward the top level there too. */}
          <span
            aria-hidden
            className={cn(
              "pointer-events-none absolute top-1/2 size-0 rtl:-scale-x-100",
              "transition-[inset-inline-start]",
              SPRING,
            )}
            style={{ insetInlineStart: at(fill) }}
          >
            {SPARKS.slice(0, charge.sparks).map((s) => (
              <span
                key={s.a}
                className="effort-spark"
                onAnimationIteration={rejumpSpark}
                style={
                  {
                    "--spark-a": `${s.a}deg`,
                    "--spark-t": `${s.t}s`,
                    "--spark-delay": `${s.delay}s`,
                  } as React.CSSProperties
                }
              >
                <Bolt />
              </span>
            ))}
            {seen.burst > 0 && charge.spray > 0 && (
              <span key={seen.burst}>
                <span
                  className="effort-flash"
                  style={
                    {
                      "--flash-o": 0.45 + charge.heat * 0.55,
                    } as React.CSSProperties
                  }
                />
                {Array.from({ length: charge.spray }, (_, i) => (
                  <span
                    key={i}
                    className="effort-spray"
                    style={
                      {
                        "--spark-a": `${-160 + (110 * (i + 0.5)) / charge.spray}deg`,
                        "--spark-delay": `${i * 18}ms`,
                      } as React.CSSProperties
                    }
                  >
                    <Bolt />
                  </span>
                ))}
              </span>
            )}
          </span>
        </div>
        <p id={hintId} className="sr-only">
          {hintFor(level)}
        </p>
      </div>
    );
  },
);

/** One bolt for Fast, two for Ultrafast. */
export function SpeedBolts({
  ultrafast,
  filled,
  className,
}: {
  ultrafast: boolean;
  filled: boolean;
  className?: string;
}) {
  const weight = filled ? "fill" : "bold";
  return (
    <span aria-hidden className={cn("flex items-center", className)}>
      <Lightning weight={weight} className="size-4" />
      {ultrafast && <Lightning weight={weight} className="-ms-2 size-4" />}
    </span>
  );
}
