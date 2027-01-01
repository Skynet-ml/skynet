"use client";

import * as React from "react";

/** A browser toolbar that hides or shows moves the height by less than this. */
const KEYBOARD_MIN_PX = 150;

const NO_KEYBOARD_TYPES = new Set(["button", "checkbox", "color", "file", "radio", "range", "submit"]);

export interface KeyboardViewport {
  /** The tallest visible height at the current width: the height with no keyboard. */
  fullHeight: number;
  /** `window.innerHeight`: the page's own height, which iOS keeps under the keyboard. */
  layoutHeight: number;
  /** `visualViewport.height`: what the user can see. */
  visibleHeight: number;
  /** `visualViewport.scale`: a pinch zoom also makes the visible part smaller. */
  scale: number;
  /** A text field has the focus, or the keyboard is open already. */
  typing: boolean;
}

/**
 * The part of the page the on-screen keyboard covers, in px, or null with no keyboard.
 * It is 0 where the browser makes the page itself shorter (Android).
 */
export function keyboardInset(v: KeyboardViewport): number | null {
  if (!v.typing || v.scale > 1.01) return null;
  if (v.fullHeight - v.visibleHeight < KEYBOARD_MIN_PX) return null;
  return Math.max(0, Math.round(v.layoutHeight - v.visibleHeight));
}

function isTyping(el: Element | null): boolean {
  if (!(el instanceof HTMLElement)) return false;
  if (el instanceof HTMLInputElement) return !NO_KEYBOARD_TYPES.has(el.type);
  return el instanceof HTMLTextAreaElement || el.isContentEditable;
}

/** Follow the on-screen keyboard; see {@link keyboardInset}. */
export function useKeyboardInset(): number | null {
  const [inset, setInset] = React.useState<number | null>(null);

  React.useEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    let width = window.innerWidth;
    let fullHeight = Math.max(window.innerHeight, viewport.height);
    // A tap on Send takes the focus before the keyboard closes. Only the height closes it here,
    // or the button moves away from under the finger.
    let open = false;

    const update = () => {
      // A turned phone has a new full height.
      if (window.innerWidth !== width) {
        width = window.innerWidth;
        fullHeight = 0;
      }
      fullHeight = Math.max(fullHeight, window.innerHeight, viewport.height);
      const next = keyboardInset({
        fullHeight,
        layoutHeight: window.innerHeight,
        visibleHeight: viewport.height,
        scale: viewport.scale,
        typing: open || isTyping(document.activeElement),
      });
      open = next !== null;
      setInset(next);
    };

    viewport.addEventListener("resize", update);
    document.addEventListener("focusin", update);
    return () => {
      viewport.removeEventListener("resize", update);
      document.removeEventListener("focusin", update);
    };
  }, []);

  // iOS moves the page up to show the field before the page gets its new height, and leaves it
  // there. A page that now fits the screen (the chat) goes back to the top.
  React.useEffect(() => {
    if (!inset) return;
    if (document.documentElement.scrollHeight <= window.innerHeight + 1) window.scrollTo(0, 0);
  }, [inset]);

  return inset;
}
