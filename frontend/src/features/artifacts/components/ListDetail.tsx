"use client";

import * as React from "react";

import { cn } from "@/shared/lib/utils";

const FILL = "flex min-h-0 flex-1 flex-col";
const ENTER = "animate-in fade-in-0 duration-200 ease-(--ease-snappy)";
// A detail comes from the end side and the list comes back from the start side.
const FORWARD = "motion-safe:ltr:slide-in-from-right-4 motion-safe:rtl:slide-in-from-left-4";
const BACK = "motion-safe:ltr:slide-in-from-left-4 motion-safe:rtl:slide-in-from-right-4";

/**
 * Show a list, or the detail of one of its rows in the same place.
 *
 * The detail slides in one way and the list the other way. Back shows the list at its old scroll
 * place. The keyboard focus, which goes away with the pressed button, moves to the Back button of
 * the detail and then to the row that opened it. A detail that the agent opens takes no focus.
 *
 * Args:
 *   id: The row whose detail shows, or null for the list.
 *   children: The list or the detail. The scroll box of the list has `data-list-scroll`, the
 *     button of a row has `data-opens` with the row's id, and the Back button has `data-back`.
 */
export function ListDetail({ id, children }: { id: string | null; children: React.ReactNode }) {
  const frame = React.useRef<HTMLDivElement>(null);
  const top = React.useRef(0);
  const last = React.useRef(id);
  const [view, setView] = React.useState({ id, moved: false });
  if (view.id !== id) setView({ id, moved: true });

  React.useLayoutEffect(() => {
    const from = last.current;
    last.current = id;
    const box = frame.current;
    if (from === id || !box) return;
    const list = box.querySelector("[data-list-scroll]");
    if (list) list.scrollTop = top.current;
    // The focus went to the page with the button that is gone. A focus elsewhere stays there.
    const focused = document.activeElement;
    if (focused && focused !== document.body) return;
    const target = id
      ? box.querySelector<HTMLElement>("[data-back]")
      : [...box.querySelectorAll<HTMLElement>("[data-opens]")].find(
          (b) => b.dataset.opens === from,
        );
    target?.focus({ preventScroll: true });
  }, [id]);

  return (
    <div
      ref={frame}
      className={cn(FILL, "overflow-x-clip")}
      onScrollCapture={(e) => {
        const box = e.target as HTMLElement;
        if (box.dataset.listScroll !== undefined) top.current = box.scrollTop;
      }}
    >
      <div key={id ?? "list"} className={cn(FILL, view.moved && [ENTER, id ? FORWARD : BACK])}>
        {children}
      </div>
    </div>
  );
}
