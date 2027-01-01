"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import {
  ArrowUp,
  ArrowDown,
  ArrowsDownUp,
  FunnelSimple,
  ArrowCounterClockwise,
  FunnelX,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/shared/ui/primitives/popover";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { CheckboxIndicator } from "@/shared/ui/select-checkbox";
import { formatMsg, msg } from "@/shared/lib/messages";
import { cn } from "@/shared/lib/utils";
import { clipText } from "@/shared/lib/clip-text";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { SearchInput } from "@/shared/ui/search-input";

import type { SortDir } from "@/shared/lib/table-sort";
import type { TableCollapse } from "@/shared/ui/primitives/table";
import { TooltipButton } from "@/shared/ui/tooltip-button";

// A free-text column can hold thousands of distinct values; mounting one
// checkbox each froze the dropdown, and search reaches the rest.
const OPTION_RENDER_CAP = 200;

// The rows are square and leave the hover fill to the sliding highlight. ``relative`` holds the
// hidden checkbox inside its row, so a scrolled list does not stretch the panel.
const FILTER_ROWS =
  "[&_label]:relative [&_label]:shrink-0 [&_label]:rounded-none [&_label:hover]:bg-transparent";

/** A column that folds away in a narrow table takes its buttons with it. */
const isHidden = (el: Element) => el.getClientRects().length === 0;

const isTouch = () => window.matchMedia?.("(pointer: coarse)").matches;

export type { SortDir };
export type Filters = Record<string, Set<string>>;

export function ColumnHeader<K extends string>({
  label,
  sortKey,
  currentSort,
  sortDir,
  onSort,
  filterCol,
  filterOptions,
  filters,
  onFilter,
  openFilter,
  setOpenFilter,
  width,
  onResize,
  collapse,
  primary = false,
  align = "center",
}: {
  label: string;
  sortKey: K;
  currentSort: K;
  sortDir: SortDir;
  /** Leave it out for a column without a value to sort by: it then shows only its label. */
  onSort?: (key: K) => void;
  filterCol?: string;
  filterOptions?: Array<{ value: string; label: string }>;
  filters?: Filters;
  onFilter?: (col: string, values: Set<string>) => void;
  openFilter?: string | null;
  setOpenFilter?: React.Dispatch<React.SetStateAction<string | null>>;
  width?: number;
  onResize?: (key: K, width: number) => void;
  /** Fold this column into the row's primary cell below this table width. */
  collapse?: TableCollapse;
  /** The row's primary cell, which takes in the collapsed columns' values. Once
   *  the table narrows that cell widens and its values start at the cell's
   *  edge, so the header moves to the start too instead of floating mid-column. */
  primary?: boolean;
  /** ``start`` puts the label on the line of start-aligned cells. */
  align?: "center" | "start";
}) {
  const sortActive = currentSort === sortKey;
  const hasFilter = filterCol && filterOptions && filters && onFilter && setOpenFilter;
  const filterActive = hasFilter && filters[filterCol] && filters[filterCol].size > 0;
  const isOpen = hasFilter && openFilter === filterCol;
  const filterIconRef = useRef<HTMLButtonElement>(null);
  const thRef = useRef<HTMLTableCellElement>(null);
  const resizeAbortRef = useRef<AbortController | null>(null);
  // A touch on another column's filter opens that one before this one closes,
  // so close only the filter that is still this column's.
  const closeFilter = useCallback(
    () => setOpenFilter?.((current) => (current === filterCol ? null : current)),
    [setOpenFilter, filterCol],
  );

  useEffect(() => {
    return () => {
      resizeAbortRef.current?.abort();
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    };
  }, []);

  const handleResizeStart = useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const th = thRef.current;
      if (!th) return;
      resizeAbortRef.current?.abort();
      const controller = new AbortController();
      resizeAbortRef.current = controller;
      const startX = e.clientX;
      const startW = th.offsetWidth;
      const onMove = (ev: MouseEvent) => {
        if (!thRef.current || controller.signal.aborted) return;
        const isRtl = getComputedStyle(thRef.current).direction === "rtl";
        const delta = isRtl ? startX - ev.clientX : ev.clientX - startX;
        const newW = Math.max(60, startW + delta);
        onResize?.(sortKey, newW);
      };
      const onUp = () => {
        controller.abort();
        resizeAbortRef.current = null;
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
      };
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
      document.addEventListener("mousemove", onMove, { signal: controller.signal });
      document.addEventListener("mouseup", onUp, { signal: controller.signal });
    },
    [sortKey, onResize],
  );

  const handleResizeDblClick = useCallback(
    (e: React.MouseEvent) => {
      e.preventDefault();
      e.stopPropagation();
      // Auto-fit: measure the widest natural content in this column (Excel-style)
      // Temporarily remove constraints to get true content width, then restore.
      const th = thRef.current;
      if (!th) return;
      const table = th.closest("table");
      if (!table) return;
      const colIdx = Array.from(th.parentElement?.children ?? []).indexOf(th);
      const PADDING = 14; // ~7px each side, matching Excel
      const MIN_W = 60;
      const MAX_W = 600;

      const cells: HTMLElement[] = [th];
      table.querySelectorAll("tbody tr").forEach((row) => {
        const cell = row.children[colIdx] as HTMLElement | undefined;
        if (cell) cells.push(cell);
      });

      // Temporarily remove overflow/truncation so scrollWidth reflects true content
      const saved = cells.map((cell) => ({
        el: cell,
        maxW: cell.style.maxWidth,
        w: cell.style.width,
        overflow: cell.style.overflow,
      }));
      for (const cell of cells) {
        cell.style.maxWidth = "none";
        cell.style.width = "auto";
        cell.style.overflow = "visible";
      }
      let widest = 0;
      for (const cell of cells) {
        widest = Math.max(widest, cell.scrollWidth);
      }
      for (const s of saved) {
        s.el.style.maxWidth = s.maxW;
        s.el.style.width = s.w;
        s.el.style.overflow = s.overflow;
      }

      const fitW = Math.max(MIN_W, Math.min(widest + PADDING, MAX_W));
      onResize?.(sortKey, fitW);
    },
    [sortKey, onResize],
  );

  return (
    <th
      ref={thRef}
      data-collapse={collapse}
      className={cn(
        "relative select-none ps-2 pe-4 py-3 text-center text-[0.75rem] font-semibold",
        align === "start" && "ps-2.5 pe-1 text-start",
        sortActive ? "text-foreground" : "text-muted-foreground",
        primary && "@max-[60rem]/table:text-start",
      )}
      style={width ? { width, minWidth: width, maxWidth: width } : undefined}
    >
      <div
        className={cn(
          "flex items-center justify-center gap-0.5",
          align === "start" && "justify-start gap-0",
          primary && "@max-[60rem]/table:justify-start",
        )}
      >
        {/* Both targets are 24px high; the negative margin keeps the row as low as its text. */}
        {onSort ? (
          <button
            type="button"
            onClick={() => onSort(sortKey)}
            className={cn(
              "-my-[2px] inline-flex min-h-[24px] min-w-0 cursor-pointer items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-accent/60 hover:text-foreground any-pointer-coarse:my-0",
              // The hover fill reaches into the cell padding, so the text itself is on the cell line.
              align === "start" && "-ms-1.5 gap-0.5 pe-1 text-start",
            )}
            aria-label={formatMsg("shared.excel_filter.sort_by", { label })}
          >
            {/* The label's own direction, so a long Latin name in a Hebrew page is cut at its end.
                Its lines still align with the page, not with that direction; Chrome only has the prefixed value. */}
            <span
              className="min-w-0 overflow-hidden text-ellipsis [text-align:-webkit-match-parent] [text-align:match-parent]"
              dir="auto"
              title={label}
            >
              {label}
            </span>
            {sortActive ? (
              sortDir === "asc" ? (
                <ArrowUp className="size-3 shrink-0" />
              ) : (
                <ArrowDown className="size-3 shrink-0" />
              )
            ) : (
              <ArrowsDownUp className="size-3 shrink-0" />
            )}
          </button>
        ) : (
          <span className="truncate" dir="auto" title={label}>
            {label}
          </span>
        )}
        {hasFilter ? (
          <Popover
            open={isOpen === true}
            onOpenChange={(open) => (open ? setOpenFilter(filterCol) : closeFilter())}
          >
            <TooltipButton tooltip={formatMsg("shared.excel_filter.filter_column", { label })}>
              <PopoverTrigger asChild>
                <button
                  type="button"
                  ref={filterIconRef}
                  className={`group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 -my-[2px] inline-flex size-[24px] shrink-0 items-center justify-center rounded-soft press duration-150 ease-out hover:bg-accent/60 hover:text-foreground motion-reduce:transition-none cursor-pointer any-pointer-coarse:my-0 ${filterActive ? "text-primary" : "text-muted-foreground"}`}
                  onClick={(e) => e.stopPropagation()}
                  aria-label={formatMsg("shared.excel_filter.filter_column", { label })}
                >
                  <FunnelSimple className="size-3" />
                </button>
              </PopoverTrigger>
            </TooltipButton>
            {/* A modal dialog closes on a click outside it; the modal-safe marker keeps it open
                for clicks here. The panel has the look of the shared menus. */}
            <PopoverContent
              data-modal-safe-portal=""
              aria-label={formatMsg("shared.excel_filter.filter_column", { label })}
              sideOffset={4}
              // A folded column has no place for the panel to leave from.
              hideWhenDetached={!isOpen}
              className={cn(
                "bui-menu relative isolate flex w-[min(90vw,320px)] flex-col rounded-none border-border bg-card p-1.5 text-start backdrop-blur-none",
                FILTER_ROWS,
              )}
              onClick={(e) => e.stopPropagation()}
              // On touch, focus in the search field would open the keyboard over the options.
              onOpenAutoFocus={(e) => {
                if (!isTouch()) return;
                e.preventDefault();
                (e.currentTarget as HTMLElement).focus();
              }}
              // This runs after the exit motion. By then the user can be in another control,
              // which keeps the focus, or can have scrolled, which the focus must not undo.
              onCloseAutoFocus={(e) => {
                e.preventDefault();
                if (document.activeElement && document.activeElement !== document.body) return;
                const row = thRef.current
                  ?.closest("tr")
                  ?.querySelectorAll<HTMLElement>("th button:not([role=checkbox])");
                [filterIconRef.current, ...(row ?? [])]
                  .find((el) => el && !isHidden(el))
                  ?.focus({ preventScroll: true });
              }}
            >
              <FilterPanel
                open={isOpen === true}
                options={filterOptions}
                selected={filters[filterCol]}
                onApply={(values) => {
                  onFilter(filterCol, values);
                  closeFilter();
                }}
                onClose={closeFilter}
                anchorRef={filterIconRef}
              />
            </PopoverContent>
          </Popover>
        ) : null}
      </div>
      {onResize && (
        <div
          className="absolute top-0 bottom-0 w-[5px] cursor-col-resize end-0 z-10 after:absolute after:inset-y-2 after:start-[2px] after:w-px after:bg-border/40 hover:after:bg-primary-fill/50 active:after:bg-primary-fill/70 after:transition-colors"
          onMouseDown={handleResizeStart}
          onDoubleClick={handleResizeDblClick}
        />
      )}
    </th>
  );
}

function FilterPanel({
  open,
  options: currentOptions,
  selected,
  onApply,
  onClose,
  anchorRef,
}: {
  open: boolean;
  options: Array<{ value: string; label: string }>;
  selected?: Set<string>;
  onApply: (values: Set<string>) => void;
  onClose: () => void;
  anchorRef: React.RefObject<HTMLElement | null>;
}) {
  // A table can drop a column's options when its filter closes; the panel keeps
  // its rows until its exit motion ends.
  const [options, setOptions] = useState(currentOptions);
  if (open && options !== currentOptions) setOptions(currentOptions);

  // ``null`` is "all", like the empty set of an applied filter: a value that
  // arrives while the panel is open then stays included.
  const applied = () => (selected?.size ? new Set(selected) : null);
  const [draft, setDraft] = useState<Set<string> | null>(applied);
  const [search, setSearch] = useState("");

  // A panel that opens again before its exit motion ends is still mounted.
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setDraft(applied());
      setSearch("");
    }
  }

  // Close when the table or the page moves under the panel. The panel's own list
  // does not hold the trigger. On touch, the keyboard of the search field scrolls
  // the page too, so there the panel follows its trigger instead.
  useEffect(() => {
    const onScroll = (e: Event) => {
      if (e.target === document && isTouch()) return;
      if (e.target instanceof Node && e.target.contains(anchorRef.current)) onClose();
    };
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => document.removeEventListener("scroll", onScroll, { capture: true });
  }, [anchorRef, onClose]);

  // A narrow table folds the column away, also without a window resize (the sidebar).
  useEffect(() => {
    const trigger = anchorRef.current;
    if (!trigger) return;
    const observer = new ResizeObserver(() => {
      // At once: one frame later the panel already stands in the window corner.
      if (isHidden(trigger)) flushSync(onClose);
    });
    observer.observe(trigger);
    return () => observer.disconnect();
  }, [anchorRef, onClose]);

  const allValues = new Set(options.map((o) => o.value));
  const localSelected = draft ?? allValues;
  const allSelected =
    allValues.size > 0 &&
    localSelected.size === allValues.size &&
    [...allValues].every((v) => localSelected.has(v));
  const someSelected = localSelected.size > 0;

  const visibleOptions = search.trim()
    ? options.filter((o) => o.label.toLowerCase().includes(search.trim().toLowerCase()))
    : options;

  function toggleValue(val: string) {
    const next = new Set(localSelected);
    if (next.has(val)) next.delete(val);
    else next.add(val);
    setDraft(next);
  }

  return (
    <>
      <SlidingHighlight />
      <div className="mb-1.5 shrink-0">
        <SearchInput
          size="sm"
          type="text"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          onClear={() => setSearch("")}
          placeholder={msg("shared.excel_filter.search_placeholder")}
          dir={getActiveDir()}
        />
      </div>

      <label className="group flex min-h-11 cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[0.75rem] font-semibold text-muted-foreground hover:bg-muted/70 lg:min-h-9 any-pointer-coarse:min-h-[44px]">
        <input
          type="checkbox"
          className="peer sr-only"
          checked={allSelected}
          ref={(el) => {
            if (el) el.indeterminate = someSelected && !allSelected;
          }}
          onChange={() => setDraft(allSelected ? new Set() : null)}
        />
        <CheckboxIndicator checked={allSelected} indeterminate={someSelected && !allSelected} />
        {msg("shared.excel_filter.select_all")}
      </label>

      <div role="separator" className="my-1 h-px shrink-0 bg-border/60" />

      {/* Shrinks when the window is low. */}
      <div className="max-h-[200px] min-h-9 overflow-y-auto overscroll-contain edge-fade-y">
        {visibleOptions.length === 0 ? (
          <p className="text-[0.6875rem] text-center py-2 text-muted-foreground">
            {msg("shared.excel_filter.no_results")}
          </p>
        ) : (
          visibleOptions.slice(0, OPTION_RENDER_CAP).map((opt) => (
            <label
              key={opt.value}
              className="group flex min-h-11 cursor-pointer items-center gap-2 rounded-xl px-2 py-1.5 text-[0.75rem] text-muted-foreground hover:bg-muted/70 lg:min-h-9 any-pointer-coarse:min-h-[44px]"
              title={clipText(opt.value)}
            >
              <input
                type="checkbox"
                className="peer sr-only"
                checked={localSelected.has(opt.value)}
                onChange={() => toggleValue(opt.value)}
              />
              <CheckboxIndicator checked={localSelected.has(opt.value)} />
              <span className="truncate" dir={/[\u0590-\u05FF]/.test(opt.label) ? "rtl" : "ltr"}>
                {opt.label}
              </span>
            </label>
          ))
        )}
        {visibleOptions.length > OPTION_RENDER_CAP && (
          <p className="px-2 py-1.5 text-[0.6875rem] text-muted-foreground">
            {formatMsg("shared.excel_filter.more_options", {
              shown: OPTION_RENDER_CAP,
              total: visibleOptions.length,
            })}
          </p>
        )}
      </div>

      <div role="separator" className="my-1 h-px shrink-0 bg-border/60" />

      <div className="flex shrink-0 items-center gap-1.5">
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="flex-1 rounded-none text-[0.6875rem] font-semibold"
          onClick={onClose}
        >
          {msg("shared.excel_filter.cancel")}
        </Button>
        <Button
          type="button"
          variant="default"
          size="sm"
          className="flex-1 rounded-none text-[0.6875rem] font-semibold"
          // All options selected is the same as no filter.
          onClick={() => onApply(allSelected ? new Set() : localSelected)}
        >
          {msg("shared.excel_filter.apply")}
        </Button>
      </div>
    </>
  );
}

export function useColumnFilters(initial?: Filters) {
  // `initial` seeds the first render only (e.g. the logs view opens pre-filtered
  // to its default verbosity), so callers can avoid an unfiltered first paint.
  const [filters, setFilters] = useState<Filters>(initial ?? {});
  const [openFilter, setOpenFilter] = useState<string | null>(null);

  const setColumnFilter = useCallback((col: string, values: Set<string>) => {
    setFilters((prev) => {
      const next = { ...prev };
      if (values.size === 0) {
        delete next[col];
      } else {
        next[col] = values;
      }
      return next;
    });
  }, []);

  const clearAll = useCallback(() => setFilters({}), []);

  const activeCount = Object.values(filters).filter((s) => s.size > 0).length;

  return { filters, setColumnFilter, openFilter, setOpenFilter, clearAll, activeCount };
}

export function useColumnResize() {
  const [widths, setWidths] = useState<Record<string, number>>({});

  const setColumnWidth = useCallback((col: string, width: number) => {
    setWidths((prev) => ({ ...prev, [col]: width }));
  }, []);

  const resetAll = useCallback(() => setWidths({}), []);

  const hasResized = Object.keys(widths).length > 0;

  return { widths, setColumnWidth, resetAll, hasResized };
}

export function ResetColumnsButton({
  resize,
}: {
  resize: { hasResized: boolean; resetAll: () => void };
}) {
  if (!resize.hasResized) return null;
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      type="button"
      onClick={resize.resetAll}
      aria-label={msg("shared.excel_filter.reset_width_title")}
    >
      <ArrowCounterClockwise className="size-4" aria-hidden="true" />
    </Button>
  );
}

export function ResetFiltersButton({
  filters,
}: {
  filters: { activeCount: number; clearAll: () => void };
}) {
  if (filters.activeCount === 0) return null;
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      type="button"
      onClick={filters.clearAll}
      aria-label={msg("shared.excel_filter.reset_filters_title")}
    >
      <FunnelX className="size-4" aria-hidden="true" />
    </Button>
  );
}
