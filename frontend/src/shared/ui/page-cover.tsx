"use client";

import { useLayoutEffect } from "react";

import { announcePageCover, PAGE_COVER } from "@/shared/lib/page-visible";

/**
 * Put this in a full-screen cover while it hides the page: the waits under it then do not count
 * that time. A cover with waits of its own wraps them in `OnPageCover`.
 */
export function PageCover() {
  useLayoutEffect(() => {
    announcePageCover();
    // React removes the mark after this cleanup.
    return () => queueMicrotask(announcePageCover);
  }, []);
  return <span hidden {...{ [PAGE_COVER]: "" }} />;
}
