/**
 * The way from a chat link to the built-in browser. The pane that owns the browser
 * registers itself here, so shared chat code needs no import from that feature.
 */

import type { MouseEvent } from "react";

import { readDevicePrefs } from "./device-prefs";
import { linkedCommit, pullBase } from "./pull-links";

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

const pullOpeners = new Set<(url: string) => boolean>();

/** Let a local chat show the pull requests and the commits of its links. Returns a function that takes it out again. */
export function registerPullOpener(open: (url: string) => boolean): () => void {
  pullOpeners.add(open);
  return () => {
    pullOpeners.delete(open);
  };
}

/** What a card over a link to a pull request shows. */
export interface LinkedPull {
  repository: string;
  number: number;
  title: string;
  state: "open" | "draft" | "closed" | "merged";
  author: string;
  createdAt: string;
  /** The comment or the commit that the link names. */
  subject:
    | { kind: "comment"; author: string; createdAt: string; review: string | null; text: string }
    | { kind: "commit"; oid: string; title: string; author: string | null; createdAt: string }
    | null;
}

const pullReaders = new Set<(url: string) => Promise<LinkedPull>>();

/** Let a local chat read the pull requests of its links. Returns a function that takes it out again. */
export function registerPullReader(read: (url: string) => Promise<LinkedPull>): () => void {
  pullReaders.add(read);
  return () => {
    pullReaders.delete(read);
  };
}

/** True while a chat on the page can read pull requests. */
export const canReadPull = (): boolean => pullReaders.size > 0;

/** Read the pull request of a link with the chat on the page. */
export async function readPull(url: string): Promise<LinkedPull> {
  const [read] = pullReaders;
  if (!read) throw new Error("No chat on the page reads pull requests.");
  return read(url);
}

/**
 * Send a clicked chat link to the pull request pane or to the built-in browser when the user chose that in Settings.
 * A click with a modifier key, a link that is not a web page, and a page with no browser pane
 * keep the normal way.
 */
export function openInApp(event: MouseEvent, href: string | undefined): void {
  if (!href || !/^https?:\/\//i.test(href)) return;
  if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)
    return;
  const { pullLinksInApp } = readDevicePrefs();
  if (
    pullLinksInApp &&
    (pullBase(href) || linkedCommit(href)) &&
    [...pullOpeners].some((open) => open(href))
  )
    return event.preventDefault();
  if (openInBuiltIn(href)) event.preventDefault();
}

/** Open a web address in the built-in browser when the user chose it for links. False: it did not open. */
export function openInBuiltIn(url: string): boolean {
  return readDevicePrefs().linkTarget === "app" && [...openers].some((open) => open(url));
}

/** Open a web address that the user asked for: in the built-in browser, else in the user's own browser. */
export function openAddress(url: string): void {
  if (![...openers].some((open) => open(url))) window.open(url, "_blank", "noopener,noreferrer");
}

/** True in the Mac app versions that have a built-in browser. */
export function hasBuiltInBrowser(): boolean {
  if (typeof window === "undefined") return false;
  return Boolean((window as { skynetDesktop?: { browser?: unknown } }).skynetDesktop?.browser);
}
