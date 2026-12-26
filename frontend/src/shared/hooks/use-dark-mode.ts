"use client";

import * as React from "react";

/** Whether the app shows its dark theme; follows the `dark` class on <html>. */
export function useDarkMode(): boolean {
  return React.useSyncExternalStore(
    (notify) => {
      // Test DOMs and old WebViews can lack MutationObserver; the theme then reads once.
      if (typeof MutationObserver === "undefined") return () => {};
      const observer = new MutationObserver(notify);
      observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
      return () => observer.disconnect();
    },
    () => document.documentElement.classList.contains("dark"),
    () => false,
  );
}
