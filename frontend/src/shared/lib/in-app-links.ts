/**
 * The way from a chat link to the built-in browser. The pane that owns the browser
 * registers itself here, so shared chat code needs no import from that feature.
 */

import type { MouseEvent } from "react";

import { readDevicePrefs } from "./device-prefs";

const openers = new Set<(url: string) => boolean>();

/**
 * Let a pane open links in the built-in browser while it is on the page.
 *
 * Args:
 *   open: Opens a web address in a new browser tab. It returns false when its pane is not on screen.
 *
 * Returns:
 *   A function that takes the pane out again.
 */
export function registerLinkOpener(open: (url: string) => boolean): () => void {
  openers.add(open);
  return () => {
    openers.delete(open);
  };
}

/**
 * Send a clicked chat link to the built-in browser when the user chose that in Settings.
 * A click with a modifier key, a link that is not a web page, and a page with no browser pane
 * keep the normal way.
 */
export function openInApp(event: MouseEvent, href: string | undefined): void {
  if (!openers.size || !href || !/^https?:\/\//i.test(href)) return;
  if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
    return;
  if (readDevicePrefs().linkTarget !== "app") return;
  if ([...openers].some((open) => open(href))) event.preventDefault();
}

/** True in the Mac app versions that have a built-in browser. */
export function hasBuiltInBrowser(): boolean {
  if (typeof window === "undefined") return false;
  return Boolean((window as { skynetDesktop?: { browser?: unknown } }).skynetDesktop?.browser);
}
