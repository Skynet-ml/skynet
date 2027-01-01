import { createContext } from "react";

// Waiting time counts from the moment the user can see the wait. The browser says when the
// window is hidden, but not when a full-screen cover (the intro, the setup) hides the page under
// it. Each cover holds a `PageCover` mark, and these helpers answer for both.
export const PAGE_COVER = "data-page-cover";
const CHANGE = "skynet:page-cover";

/** True for the content of a cover, which the user sees while the page under it is hidden. */
export const OnPageCover = createContext(false);

/** Whether the user cannot see the page now. A part that is on a cover itself sets `onCover`. */
export function pageHidden(onCover: boolean): boolean {
  if (typeof document === "undefined") return false;
  if (document.visibilityState === "hidden") return true;
  return !onCover && document.querySelector(`[${PAGE_COVER}]`) !== null;
}

/** Call `listener` each time the page can come into view or leave it. */
export function onPageVisibility(listener: () => void): () => void {
  document.addEventListener("visibilitychange", listener);
  document.addEventListener(CHANGE, listener);
  return () => {
    document.removeEventListener("visibilitychange", listener);
    document.removeEventListener(CHANGE, listener);
  };
}

export function announcePageCover(): void {
  document.dispatchEvent(new window.Event(CHANGE));
}
