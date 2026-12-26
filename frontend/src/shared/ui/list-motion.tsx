"use client";

import * as React from "react";
import {
  AnimatePresence,
  PresenceContext,
  Reorder,
  usePresence,
  usePresenceData,
  useReducedMotion,
} from "motion/react";
import { cn } from "@/shared/lib/utils";

/**
 * The one version of how list rows come, move and go. A removed row fades, then
 * its gap closes; the rows of a first load come in one after the other.
 */

const EASE = [0.2, 0.8, 0.2, 1] as const;
const CSS_EASE = `cubic-bezier(${EASE.join(", ")})`;
const FADE_MS = 150;
const CLOSE_MS = 200;
const ENTER_MS = 300;
const STEP_MS = 30;
const MAX_STEPS = 12;

/**
 * For lists that sort and filter in place: rows keep their identity, so a sort
 * glides each row to its new place and a filter fades the dropped rows out.
 */
export const ROW_MOTION = {
  initial: { opacity: 0, y: 4 },
  animate: { opacity: 1, y: 0 },
  exit: { opacity: 0, transition: { duration: FADE_MS / 1000, ease: EASE } },
};

/** Layout glide plus an entrance staggered by position, capped at 12 rows. */
export function rowTransition(idx: number) {
  const enter = {
    duration: ENTER_MS / 1000,
    ease: EASE,
    delay: (Math.min(idx, MAX_STEPS) * STEP_MS) / 1000,
  };
  return { layout: { duration: 0.3, ease: EASE }, opacity: enter, y: enter };
}

/** Tells if the row with this id was removed. Any other exit, such as a filter, is instant. */
type Gone = (rowId: string | undefined) => boolean;
const ALWAYS: Gone = () => true;

/** Goes around `RemovableRow`s that have no list element of their own. */
export function RowPresence({
  children,
  gone = ALWAYS,
}: {
  children: React.ReactNode;
  gone?: Gone;
}) {
  return (
    <AnimatePresence initial={false} custom={gone}>
      {children}
    </AnimatePresence>
  );
}

/** A list element whose direct `RemovableRow`s fade and close their gap when they are removed. */
export function RowList({
  as = "ul",
  gone,
  children,
  ref,
  ...props
}: {
  as?: "ul" | "div";
  gone?: Gone;
  ref?: React.RefObject<HTMLElement | null>;
} & React.HTMLAttributes<HTMLElement>) {
  const Element = as as "div";
  return (
    <Element ref={ref as React.RefObject<HTMLDivElement> | undefined} {...props}>
      <RowPresence gone={gone}>{children}</RowPresence>
    </Element>
  );
}

/** A key for a value with no id, so that the row that fades is the one the user removed. */
export function rowKey(values: readonly string[], index: number): string {
  const value = values[index] ?? "";
  return `${values.slice(0, index).filter((v) => v === value).length}:${value}`;
}

const px = (value: string) => parseFloat(value) || 0;
const LEAVING = "data-leaving";

/** The nearest sibling on one side that stays in the list. */
function neighbor(row: Element, side: "previous" | "next"): HTMLElement | null {
  const step = (el: Element) =>
    side === "next" ? el.nextElementSibling : el.previousElementSibling;
  let el = step(row);
  while (el?.hasAttribute(LEAVING)) el = step(el);
  return el as HTMLElement | null;
}

const CONTROLS = "a[href], button, input, select, textarea, [tabindex]";

// The last control of a removable row that had the focus. A menu or a dialog that the
// row opened takes the focus from it.
let lastControl: Element | null = null;
const noteControl = (event: FocusEvent) => {
  lastControl = event.target as Element;
};

/** True when the focus is on no control: on the page, or on the box of a dialog. */
const focusIsLost = () =>
  !document.activeElement || document.activeElement.matches("body, [role=dialog]");

/** Move the focus from a row that leaves to the same control of the row that takes its place. */
function passFocus(row: HTMLElement, from = document.activeElement) {
  if (!row.contains(from)) return;
  const controls = (el: HTMLElement) => [...el.querySelectorAll<HTMLElement>(CONTROLS)];
  const at = controls(row).indexOf(from as HTMLElement);
  const free = (el: HTMLElement | undefined) => el && !el.matches(":disabled, [tabindex='-1']");
  for (const heir of [neighbor(row, "next"), neighbor(row, "previous")]) {
    const list = heir ? controls(heir) : [];
    const target = free(list[at]) ? list[at] : list.find(free);
    if (target) return target.focus({ preventScroll: true });
  }
}

/** The styles of a row at its full size, and with no size and no gap around it. */
function sizes(row: HTMLElement, axis: "x" | "y") {
  const style = getComputedStyle(row);
  const parent = row.parentElement ? getComputedStyle(row.parentElement) : null;
  const spaced = parent && /flex|grid/.test(parent.display);
  const previous = neighbor(row, "previous");
  const next = neighbor(row, "next");
  if (axis === "x") {
    const gap = spaced ? px(parent.columnGap) : 0;
    return {
      open: { width: style.width, marginInlineEnd: style.marginInlineEnd },
      shut: { width: "0px", marginInlineEnd: `${previous || next ? -gap : 0}px` },
    };
  }
  const gap = spaced && (previous || next) ? px(parent.rowGap) : 0;
  const above = (s: CSSStyleDeclaration) => px(s.marginTop) + px(s.borderTopWidth);
  const below = (s: CSSStyleDeclaration) => px(s.marginBottom) + px(s.borderBottomWidth);
  // Space and dividers often skip the first or last row, so the row that takes
  // that place loses them when this one unmounts. Close that part of the gap too.
  const lead = !previous && next ? above(getComputedStyle(next)) - above(style) : 0;
  const trail = !next && previous ? below(getComputedStyle(previous)) - below(style) : 0;
  // The margin of the last child leaves a plain row; the clip of the motion would keep it in.
  const child = row.lastElementChild;
  const plain =
    style.display === "block" && px(style.paddingBottom) + px(style.borderBottomWidth) === 0;
  const spill = child && plain ? px(getComputedStyle(child).marginBottom) : 0;
  return {
    open: {
      height: style.height,
      minHeight: "0px",
      paddingTop: style.paddingTop,
      paddingBottom: style.paddingBottom,
      borderTopWidth: style.borderTopWidth,
      borderBottomWidth: style.borderBottomWidth,
      marginTop: style.marginTop,
      marginBottom: spill ? `${Math.max(px(style.marginBottom), spill)}px` : style.marginBottom,
    },
    shut: {
      height: "0px",
      minHeight: "0px",
      paddingTop: "0px",
      paddingBottom: "0px",
      borderTopWidth: "0px",
      borderBottomWidth: "0px",
      marginTop: `${-Math.max(0, trail)}px`,
      marginBottom: `${-gap - Math.max(0, lead)}px`,
    },
  };
}

interface RowOptions {
  /** The id that `gone` of the list gets. */
  rowId?: string;
  /** "x" for a row of tiles, which closes its width. */
  axis?: "x" | "y";
  /** A row that comes into a list on screen opens its gap, then fades in. */
  opens?: boolean;
}

/** The motion of `RemovableRow` for an element that is already a motion component. */
export function useRowMotion(
  ref: React.RefObject<HTMLElement | null>,
  { rowId, axis = "y", opens = false }: RowOptions = {},
) {
  const gone = usePresenceData() as Gone | undefined;
  const presence = React.useContext(PresenceContext);
  // Only a `RowPresence` passes `gone`. Another AnimatePresence above must not wait for this row.
  const owned = typeof gone === "function";
  const [present, remove] = usePresence(owned);
  const reduce = useReducedMotion();
  const arrives = opens && owned && presence?.initial !== false && !reduce;

  React.useLayoutEffect(() => {
    const row = ref.current;
    if (!arrives || !row?.animate) return;
    const { open, shut } = sizes(row, axis);
    row.style.overflow = "hidden";
    const motion = row.animate(
      [
        { ...shut, opacity: 0 },
        { ...open, opacity: 1 },
      ],
      { duration: CLOSE_MS, easing: CSS_EASE },
    );
    const settle = () => row.style.removeProperty("overflow");
    motion.onfinish = settle;
    return () => {
      motion.cancel();
      settle();
    };
    // The row arrives one time, when it mounts.
  }, []);

  React.useEffect(() => {
    const row = ref.current;
    row?.addEventListener("focusin", noteControl);
    return () => row?.removeEventListener("focusin", noteControl);
  }, [ref]);

  React.useLayoutEffect(() => {
    if (present || !remove) return;
    const row = ref.current;
    if (!row) return remove();
    row.setAttribute(LEAVING, "");
    const hand = () => passFocus(row);
    let motion: Animation | undefined;
    let live = true;
    // The dialog that asked about the delete can close after the row, and then it leaves the
    // focus on nothing. Wait for it, at most 2s, with the row out of sight.
    const finish = (waits = 40) => {
      if (!live) return;
      row.style.display = "none";
      const asks = [...document.querySelectorAll("[role=dialog], [role=alertdialog]")].some(
        (dialog) => !dialog.contains(row),
      );
      if (waits && asks && row.contains(lastControl)) {
        setTimeout(finish, 50, waits - 1);
        return;
      }
      if (focusIsLost()) passFocus(row, lastControl);
      remove();
    };
    // After the other rows of the same delete are marked, and before the next frame.
    queueMicrotask(() => {
      if (!live) return;
      hand();
      if (!gone?.(rowId)) return remove();
      if (reduce || !row.animate) return finish();
      // A dialog that closes gives the focus back to the row that opened it.
      row.addEventListener("focusin", hand);
      row.setAttribute("aria-hidden", "true");
      row.style.pointerEvents = "none";
      row.style.overflow = "hidden";
      const { open, shut } = sizes(row, axis);
      motion = row.animate(
        [
          { ...open, opacity: getComputedStyle(row).opacity, easing: CSS_EASE },
          { ...open, opacity: 0, offset: FADE_MS / (FADE_MS + CLOSE_MS), easing: CSS_EASE },
          { ...shut, opacity: 0 },
        ],
        { duration: FADE_MS + CLOSE_MS, fill: "forwards" },
      );
      motion.onfinish = () => finish();
    });
    return () => {
      // The row came back, for example after a refused delete.
      live = false;
      motion?.cancel();
      row.removeEventListener("focusin", hand);
      row.removeAttribute(LEAVING);
      row.removeAttribute("aria-hidden");
      row.style.removeProperty("display");
      row.style.removeProperty("pointer-events");
      row.style.removeProperty("overflow");
    };
    // The exit reads the values of the render that removed the row.
  }, [present]);
}

type Tag = "li" | "div" | "ul" | "section";

/** One row of a `RowPresence` list: when it is removed it fades, then its gap closes. */
export function RemovableRow({
  as = "li",
  ref,
  rowId,
  axis,
  opens,
  ...props
}: { as?: Tag; ref?: React.RefObject<HTMLElement | null> } & RowOptions &
  Omit<React.HTMLAttributes<HTMLElement>, "ref">) {
  const own = React.useRef<HTMLElement>(null);
  const row = ref ?? own;
  useRowMotion(row, { rowId, axis, opens });
  const Element = as as "div";
  return <Element ref={row as React.RefObject<HTMLDivElement>} {...props} />;
}

// The surface is solid, so the text of the row below does not show through. The inner
// row keeps its size: its press style would make the lifted row smaller.
const DRAG_LIFT_CLASS =
  "rounded-lg transition-[scale,box-shadow] duration-(--duration-base) ease-(--ease-snappy) motion-reduce:transition-none data-dragging:cursor-grabbing data-dragging:bg-card data-dragging:shadow-[var(--shadow-float)] motion-safe:data-dragging:scale-[1.02] data-dragging:**:cursor-grabbing data-dragging:*:scale-100!";

/** A `RemovableRow` of a `Reorder.Group`: the row that the user drags lifts off the list. */
export function MovableRow({
  className,
  rowId,
  opens,
  onDragStart,
  onDragEnd,
  ...props
}: React.ComponentProps<typeof Reorder.Item<string>> & Pick<RowOptions, "rowId" | "opens">) {
  const row = React.useRef<HTMLLIElement>(null);
  const [lifted, setLifted] = React.useState(false);
  useRowMotion(row, { rowId, opens });
  return (
    <Reorder.Item
      {...props}
      ref={row}
      data-dragging={lifted || undefined}
      onDragStart={(...args) => {
        setLifted(true);
        onDragStart?.(...args);
      }}
      onDragEnd={(...args) => {
        setLifted(false);
        onDragEnd?.(...args);
      }}
      className={cn(DRAG_LIFT_CLASS, className)}
    />
  );
}

/**
 * The entrance of a list that replaces its skeleton: the rows rise 4px and fade in,
 * 30ms apart. It plays one time, on the first load. A sort, a filter, a new page or a
 * reload shows at once. Do not use it inside a block that already fades in.
 *
 * Args:
 *   ref: The element that holds the rows.
 *   loading: True while the skeleton shows.
 *   rows: The selector of the rows inside the element.
 */
export function useListEntrance(
  ref: React.RefObject<HTMLElement | null>,
  loading: boolean,
  rows = ":scope > *",
) {
  const reduce = useReducedMotion();
  const waited = React.useRef<boolean | null>(null);
  React.useLayoutEffect(() => {
    if (loading) {
      waited.current ??= true;
      return;
    }
    const shown = ref.current?.querySelectorAll(rows);
    // A list can end one load with no rows, and then start the load that brings them.
    if (waited.current !== false && !shown?.length) return;
    const first = waited.current;
    waited.current = false;
    if (!first || reduce) return;
    shown?.forEach((row, i) =>
      row.animate?.(
        [
          { opacity: 0, transform: "translateY(4px)" },
          { opacity: 1, transform: "none" },
        ],
        {
          duration: ENTER_MS,
          delay: Math.min(i, MAX_STEPS) * STEP_MS,
          easing: CSS_EASE,
          fill: "backwards",
        },
      ),
    );
  }, [ref, loading, rows, reduce]);
}
