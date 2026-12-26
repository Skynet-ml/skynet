"use client";

import * as React from "react";

// The row that is lit now: Radix menus mark it with data-highlighted, the
// composer lists with aria-selected, and plain popover and checkbox rows by hover or focus.
const ACTIVE_ROW =
  '[data-highlighted], [role="option"][aria-selected="true"], .bui-menu-row:hover, .bui-menu-row:focus-visible, label:hover';

/**
 * One hover fill that glides to the lit row of its parent menu. The parent
 * must be `relative isolate`, so the fill sits under the rows' content.
 */
export function SlidingHighlight() {
  const ref = React.useRef<HTMLDivElement>(null);

  React.useLayoutEffect(() => {
    const pill = ref.current;
    const host = pill?.parentElement;
    if (!pill || !host) return;
    // A token, not cancelAnimationFrame: a stale frame only checks it, and test DOMs lack the cancel call.
    let token = 0;

    const place = () => {
      const row = host.querySelector<HTMLElement>(ACTIVE_ROW);
      // Offsets ignore the rows' entry translate, so the fill never lands a few pixels off.
      let x = 0;
      let y = 0;
      let el: HTMLElement | null = row;
      while (el && el !== host) {
        x += el.offsetLeft;
        y += el.offsetTop;
        el = el.offsetParent as HTMLElement | null;
      }
      // A row inside a scrolled list (the branch list) sits higher by that list's scroll.
      for (let box = row?.parentElement ?? null; box && box !== host; box = box.parentElement) {
        x -= box.scrollLeft;
        y -= box.scrollTop;
      }
      if (!row || el !== host) {
        pill.style.opacity = "0";
        pill.removeAttribute("data-live");
        token++;
        return;
      }
      // In Hebrew the scrollbar is on the left: offsetLeft counts it, but the fill starts after it.
      x -= pill.offsetLeft;
      pill.style.translate = `${x}px ${y}px`;
      pill.style.width = `${row.offsetWidth}px`;
      pill.style.height = `${row.offsetHeight}px`;
      pill.style.opacity = "1";
      // The first row appears in place; only later moves glide.
      if (!pill.hasAttribute("data-live")) {
        const mine = ++token;
        requestAnimationFrame(() => {
          if (mine === token) pill.setAttribute("data-live", "");
        });
      }
    };

    const observer = new MutationObserver(place);
    observer.observe(host, {
      subtree: true,
      // A search field adds and removes rows, which moves or drops the lit one.
      childList: true,
      attributes: true,
      attributeFilter: ["data-highlighted", "aria-selected"],
    });
    // A new window width or a scrollbar changes the row width without an event on the menu.
    const resize = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(place);
    resize?.observe(host);
    const events = ["pointerover", "pointerleave", "focusin", "focusout"] as const;
    for (const name of events) host.addEventListener(name, place);
    // Scroll does not bubble; capture it so the fill follows rows in a scrolled list.
    host.addEventListener("scroll", place, true);
    place();
    return () => {
      observer.disconnect();
      resize?.disconnect();
      token++;
      for (const name of events) host.removeEventListener(name, place);
      host.removeEventListener("scroll", place, true);
    };
  }, []);

  return <div ref={ref} aria-hidden data-slot="menu-highlight" className="bui-menu-highlight" />;
}
