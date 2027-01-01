import type { KeyboardEvent } from "react";

export const COMPACT_POPOVER_PANEL_CLASS =
  "bui-menu relative isolate z-50 min-w-40 rounded-none max-w-[min(13rem,90vw)] border border-border/60 bg-background/95 p-1.5 shadow-[var(--shadow-float)] backdrop-blur-xl";

export const COMPACT_POPOVER_ITEM_CLASS =
  "bui-menu-row flex w-full cursor-pointer items-center gap-2 px-2.5 py-2 text-start text-sm text-foreground focus-visible:outline-none";

/** A row of an action that can be off. */
export const COMPACT_POPOVER_ACTION_CLASS = `${COMPACT_POPOVER_ITEM_CLASS} disabled:pointer-events-none disabled:opacity-50`;

export const COMPACT_POPOVER_ICON_CLASS = "size-4 shrink-0 text-muted-foreground";

/**
 * Up, Down, Home and End move the focus between the rows of a compact menu, as
 * in the dropdown and context menus. They never run a row. Keys from a search
 * field in the menu, and from a dialog that a row opened, pass through.
 */
export function moveByMenuKeys(event: KeyboardEvent<HTMLElement>): void {
  if (event.defaultPrevented || event.nativeEvent.isComposing) return;
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
  const menu = event.currentTarget;
  const target = event.target as HTMLElement;
  if (!menu.contains(target) || target.matches("input, textarea, [contenteditable]")) return;
  const rows = [...menu.querySelectorAll<HTMLElement>(".bui-menu-row")].filter(
    (row) => !row.matches(':disabled, [aria-disabled="true"]'),
  );
  if (rows.length === 0) return;
  event.preventDefault();
  const last = rows.length - 1;
  const index = rows.indexOf(target);
  let next = event.key === "Home" ? 0 : last;
  if (event.key === "ArrowDown") next = index >= last ? 0 : index + 1;
  else if (event.key === "ArrowUp") next = index <= 0 ? last : index - 1;
  rows[next]?.focus();
}
