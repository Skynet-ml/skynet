import type { KeyboardEvent } from "react";

/** Return the next radio in reading order, or leave unrelated keys alone. */
export function radioNavigationIndex(
  key: string,
  index: number,
  count: number,
  rtl: boolean,
): number | null {
  if (count < 1) return null;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(key)) return null;
  const backward = key === "ArrowUp" || key === (rtl ? "ArrowRight" : "ArrowLeft");
  return (index + (backward ? -1 : 1) + count) % count;
}

const GROUP = '[role="tablist"], [role="radiogroup"]';
const SEGMENTS = '[role="tab"], [role="radio"]';

/**
 * Arrow, Home and End keys for a hand-built tab list or radio group. Put it on
 * the group or on each item, and give only the chosen item ``tabIndex={0}``. It focuses the next
 * enabled item and clicks it, so the item's own ``onClick`` makes the choice.
 * Keys from anything else in the group (a text field, a buy button) pass through.
 */
export function moveByArrowKeys(event: KeyboardEvent<HTMLElement>): void {
  if (event.defaultPrevented || event.nativeEvent.isComposing) return;
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  const group = event.currentTarget.closest<HTMLElement>(GROUP);
  if (!group) return;
  const items = [...group.querySelectorAll<HTMLElement>(SEGMENTS)].filter(
    (item) => !item.matches(':disabled, [aria-disabled="true"]'),
  );
  const index = items.indexOf(event.target as HTMLElement);
  const item = items[index];
  if (!item) return;
  // A row of tabs leaves Up and Down to the page scroll.
  const vertical = event.key === "ArrowUp" || event.key === "ArrowDown";
  if (vertical && item.getAttribute("role") === "tab") return;
  const rtl = getComputedStyle(group).direction === "rtl";
  const next = radioNavigationIndex(event.key, index, items.length, rtl);
  if (next === null) return;
  event.preventDefault();
  if (next === index) return;
  items[next]?.focus();
  items[next]?.click();
}
