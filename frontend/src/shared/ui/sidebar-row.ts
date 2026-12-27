import type { KeyboardEvent, MouseEvent, PointerEvent } from "react";

/**
 * Make a sidebar context menu trigger ignore a press that is not its own. React also sends it
 * the presses in menus and dialogs opened from inside it, and in a trigger nested in it.
 * Set it as the trigger's `onContextMenu` and `onPointerDown`.
 */
export function ignoreForeignPress(event: MouseEvent) {
  const nearest = (event.target as Element).closest('[data-slot="context-menu-trigger"]');
  // Radix skips its handler when this flag is set. preventDefault() would also set it, but it
  // would block the browser's own menu, which has Paste for a dialog's text field.
  if (nearest !== event.currentTarget) event.defaultPrevented = true;
}

/**
 * Keep a touch or pen press on a chat row from the list around it. The list's context menu
 * opens after a long press, so without this it opens over the row's own menu.
 */
export function keepLongPress(event: PointerEvent) {
  if (event.pointerType !== "mouse") event.stopPropagation();
}

/**
 * Open the focused element's right-click menu with Shift+F10 or the menu key.
 * macOS sends no contextmenu event for these keys, so this sends one.
 *
 * Args:
 *   e: The key press; one that comes from a child, such as a row, is ignored.
 */
export function openMenuByKey(e: KeyboardEvent<HTMLElement>) {
  if (e.target !== e.currentTarget) return;
  if (e.key !== "ContextMenu" && !(e.shiftKey && e.key === "F10")) return;
  e.preventDefault();
  const box = e.currentTarget.getBoundingClientRect();
  e.currentTarget.dispatchEvent(
    new window.MouseEvent("contextmenu", {
      bubbles: true,
      cancelable: true,
      clientX: box.left + box.width / 2,
      // A scrolled list starts above the window.
      clientY: Math.max(box.top, 0) + 16,
    }),
  );
}

// One look for the optimization rows and the chat rows in the sidebar.
// The row's first child is its main link or button: the press, the focus ring
// and the inline-start edge bar follow it. The menu button sits over the
// trailing slot (status dot or age) and takes its place on hover, on focus and
// while the menu is open. Coarse pointers have no hover, so there the menu
// button always shows and the trailing slot gives it the room.
export const SIDEBAR_ROW_CLASS =
  "group/row relative flex min-h-[44px] items-center rounded-lg text-[0.8125rem] transition-[background-color,color,scale] duration-150 ease-out motion-reduce:transition-none lg:mb-0.5 lg:min-h-8 lg:text-sm before:pointer-events-none before:absolute before:inset-y-2.5 before:start-0 before:w-[3px] before:rounded-full before:transition-all before:duration-150 motion-reduce:before:transition-none [&:has(>:first-child:active)]:scale-[0.98] motion-reduce:[&:has(>:first-child:active)]:scale-100 [&:has(>:first-child:active)]:before:inset-y-3 [&:has(>:first-child:active)]:before:bg-primary [&:has(>:first-child:focus-visible)]:ring-2 [&:has(>:first-child:focus-visible)]:ring-ring [&:has(>:first-child:focus-visible)]:ring-inset";

export const SIDEBAR_ROW_ACTIVE_CLASS =
  "bg-sidebar-accent text-sidebar-accent-foreground before:inset-y-[7px] before:bg-primary";

export const SIDEBAR_ROW_IDLE_CLASS =
  "hover:bg-sidebar-accent/50 hover:text-foreground hover:before:bg-input";

export const SIDEBAR_ROW_OPEN_CLASS = "bg-sidebar-accent/50 text-foreground before:bg-input";

export const SIDEBAR_ROW_HIT_CLASS =
  "flex min-h-[44px] min-w-0 flex-1 items-center gap-2 self-stretch overflow-hidden rounded-[inherit] py-1.5 ps-2.5 pe-3.5 text-start lg:min-h-8 any-pointer-coarse:pe-12";

// The rename field stands in for a row, so it takes the row's own height and gap.
export const SIDEBAR_ROW_RENAME_CLASS =
  "flex min-h-[44px] items-center px-2 lg:mb-0.5 lg:min-h-8 any-pointer-coarse:min-h-[44px]";

export const SIDEBAR_ROW_TRAILING_CLASS =
  "flex shrink-0 items-center transition-[opacity,scale] duration-150 motion-reduce:transition-none group-hover/row:scale-40 group-hover/row:opacity-0 group-focus-within/row:scale-40 group-focus-within/row:opacity-0 any-pointer-coarse:hidden";

export const SIDEBAR_ROW_TRAILING_HIDDEN_CLASS = "scale-40 opacity-0";

export const SIDEBAR_ROW_MENU_CLASS =
  "absolute end-1 top-1/2 -translate-y-1/2 scale-85 text-muted-foreground opacity-0 transition-[opacity,scale,background-color,color] duration-150 motion-reduce:transition-none hover:bg-foreground/8 hover:text-foreground group-hover/row:scale-100 group-hover/row:opacity-100 group-focus-within/row:scale-100 group-focus-within/row:opacity-100 data-[state=open]:scale-100 data-[state=open]:bg-foreground/8 data-[state=open]:text-foreground data-[state=open]:opacity-100 any-pointer-coarse:scale-100 any-pointer-coarse:opacity-100";
