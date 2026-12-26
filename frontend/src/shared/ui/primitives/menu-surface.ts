import { cn } from "@/shared/lib/utils";

/**
 * The one look of every menu: dropdown, right-click menu and select. Its
 * motion is `.bui-menu` in boardui.css, which reads the time tokens in
 * globals.css. Each primitive adds only the size variables that Radix names
 * after it. `isolate` keeps the sliding hover fill under the rows.
 */
export const menuSurfaceClass =
  "bui-menu relative border border-border bg-card shadow-[var(--shadow-float)] outline-none";

/** The column of rows inside a dropdown or right-click menu; a long one scrolls inside its panel. */
export const menuPanelClass = cn(
  menuSurfaceClass,
  "isolate flex flex-col gap-0.5 overflow-y-auto overscroll-contain p-1.5 [&>*]:shrink-0",
);

/** The line between two groups of a menu: as wide as the rows, so both share their start and end edges. */
export const menuSeparatorClass = "my-1 h-px bg-border/60";

/** One row of a menu. */
export const menuRowClass = cn(
  "flex min-h-[44px] w-full cursor-pointer select-none items-center gap-2 p-2 text-start text-sm text-foreground",
  "outline-none lg:min-h-0 any-pointer-coarse:min-h-[44px]",
  "data-[disabled]:pointer-events-none data-[disabled]:opacity-50",
);
