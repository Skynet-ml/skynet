"use client";

import * as React from "react";

import { reachesControl } from "@/shared/ui/agent/composer-keys";

/** A place that takes text or holds its own Escape. */
const OWNS_ESCAPE =
  'input, textarea, select, [contenteditable="true"], [role="dialog"], [role="alertdialog"], [role="menu"], [role="listbox"]';
const OPEN_DIALOG =
  '[role="dialog"][data-state="open"], [role="alertdialog"][data-state="open"]';

/**
 * Stop the running reply with Escape while the focus is outside the composer. The composer has its
 * own Escape, and an open menu or dialog closes first.
 *
 * Args:
 *   stop: Stops the reply; undefined while nothing runs.
 *   composer: The composer of the chat. A hidden or covered one stops nothing.
 */
export function useEscapeStop(
  stop: (() => void) | undefined,
  composer: React.RefObject<HTMLElement | null>,
): void {
  const onKeyDown = React.useEffectEvent((event: KeyboardEvent) => {
    if (event.key !== "Escape" || event.isComposing) return;
    if (!stop || !reachesControl(event, composer.current)) return;
    if (event.target instanceof Element && event.target.closest(OWNS_ESCAPE)) return;
    if (document.querySelector(OPEN_DIALOG)) return;
    event.preventDefault();
    stop();
  });
  const runs = stop !== undefined;
  React.useEffect(() => {
    if (!runs) return;
    const listener = (event: KeyboardEvent) => onKeyDown(event);
    window.addEventListener("keydown", listener);
    return () => window.removeEventListener("keydown", listener);
  }, [runs]);
}
