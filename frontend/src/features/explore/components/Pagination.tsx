"use client";

import * as React from "react";
import { CaretLeft, CaretRight } from "@/shared/ui/icons";
import { msg, formatMsg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";

interface PaginationProps {
  page: number;
  size: number;
  total: number;
  onPageChange: (next: number) => void;
  /** The next page is on its way: no second click until it lands. The buttons keep the focus. */
  busy?: boolean;
}

/**
 * Bottom-of-results pager: numbered pages + prev/next, centered.
 * Hidden entirely when all results fit on a single page.
 */
export function Pagination({ page, size, total, onPageChange, busy = false }: PaginationProps) {
  const totalPages = Math.max(1, Math.ceil(total / size));
  const pages = React.useMemo(() => pageList(page, totalPages), [page, totalPages]);

  const compactPages = React.useMemo(() => compactPageList(page, totalPages), [page, totalPages]);

  const rtl = getActiveDir() === "rtl";
  const PrevIcon = rtl ? CaretRight : CaretLeft;
  const NextIcon = rtl ? CaretLeft : CaretRight;

  if (totalPages <= 1) return null;

  return (
    <div className="flex flex-wrap items-center justify-center gap-4 pt-2">
      {/* Below lg the buttons shrink before the pager breaks into two lines. */}
      <nav
        aria-label={msg("explore.page.indicator")}
        className="flex min-w-0 max-w-full items-center justify-center gap-1 lg:flex-wrap"
      >
        <PageNavButton
          disabled={page <= 1}
          busy={busy}
          onClick={() => onPageChange(page - 1)}
          aria="prev"
        >
          <PrevIcon className="size-4" aria-hidden="true" />
          <span className="max-lg:hidden">{msg("explore.page.prev")}</span>
        </PageNavButton>
        <PageNumbers
          entries={compactPages}
          page={page}
          busy={busy}
          onPageChange={onPageChange}
          className="contents lg:hidden"
        />
        <PageNumbers
          entries={pages}
          page={page}
          busy={busy}
          onPageChange={onPageChange}
          className="hidden lg:contents"
        />
        <PageNavButton
          disabled={page >= totalPages}
          busy={busy}
          onClick={() => onPageChange(page + 1)}
          aria="next"
        >
          <span className="max-lg:hidden">{msg("explore.page.next")}</span>
          <NextIcon className="size-4" aria-hidden="true" />
        </PageNavButton>
      </nav>
    </div>
  );
}

function PageNumbers({
  entries,
  page,
  busy,
  onPageChange,
  className,
}: {
  entries: Array<number | "ellipsis">;
  page: number;
  busy: boolean;
  onPageChange: (next: number) => void;
  className: string;
}) {
  return (
    <div className={className}>
      {entries.map((entry, idx) =>
        entry === "ellipsis" ? (
          <span
            key={`gap-${idx}`}
            className="px-1 text-muted-foreground tabular-nums"
            aria-hidden="true"
          >
            …
          </span>
        ) : (
          <PageNumber
            key={entry}
            value={entry}
            active={entry === page}
            busy={busy}
            onClick={() => onPageChange(entry)}
          />
        ),
      )}
    </div>
  );
}

function PageNumber({
  value,
  active,
  busy,
  onClick,
}: {
  value: number;
  active: boolean;
  busy: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={busy ? undefined : onClick}
      aria-disabled={busy || undefined}
      aria-label={formatMsg("explore.page.jump", { page: value })}
      aria-current={active ? "page" : undefined}
      className={`inline-flex size-[44px] max-lg:min-w-8! cursor-pointer items-center justify-center rounded-lg px-2 max-lg:px-0 text-[12.5px] tabular-nums transition-[background-color,color,scale] motion-safe:not-aria-disabled:active:scale-95 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring aria-disabled:cursor-default lg:size-auto lg:h-8 lg:min-w-8 ${
        active
          ? "bg-foreground text-background"
          : "text-foreground/65 not-aria-disabled:hover:bg-accent not-aria-disabled:hover:text-foreground"
      }`}
    >
      {value}
    </button>
  );
}

function PageNavButton({
  children,
  disabled,
  busy,
  onClick,
  aria,
}: {
  children: React.ReactNode;
  disabled: boolean;
  busy: boolean;
  onClick: () => void;
  aria: "prev" | "next";
}) {
  return (
    <button
      type="button"
      onClick={busy ? undefined : onClick}
      disabled={disabled}
      aria-disabled={busy || undefined}
      aria-label={msg(aria === "prev" ? "explore.page.prev" : "explore.page.next")}
      className="inline-flex h-[44px] items-center gap-1 rounded-lg px-2.5 text-[12.5px] text-foreground/65 transition-[background-color,color,opacity,scale] max-lg:w-[44px] max-lg:min-w-8! max-lg:justify-center max-lg:px-0 motion-safe:enabled:not-aria-disabled:active:scale-95 hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent disabled:hover:text-foreground/65 enabled:cursor-pointer aria-disabled:cursor-not-allowed aria-disabled:opacity-40 aria-disabled:hover:bg-transparent aria-disabled:hover:text-foreground/65 lg:h-8"
    >
      {children}
    </button>
  );
}

/**
 * Compact page-number list with ellipses around the current page.
 *
 * For ≤ 7 pages we render everything. Beyond that we always show the
 * first and last page, plus a tight window of ±1 around the current page,
 * collapsing the rest into ellipses.
 */
function pageList(current: number, total: number): Array<number | "ellipsis"> {
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1);
  const set = new Set<number>([1, total, current, current - 1, current + 1]);
  if (current <= 4) {
    set.add(2);
    set.add(3);
    set.add(4);
    set.add(5);
  }
  if (current >= total - 3) {
    set.add(total - 4);
    set.add(total - 3);
    set.add(total - 2);
    set.add(total - 1);
  }
  return withGaps(set, total);
}

/** The page numbers that fit on one line below lg: all up to 4, else first, current and last. */
export function compactPageList(current: number, total: number): Array<number | "ellipsis"> {
  if (total <= 4) return Array.from({ length: total }, (_, i) => i + 1);
  return withGaps(new Set([1, current, total]), total);
}

/** Sort the pages and put an ellipsis where numbers are missing. */
function withGaps(set: Set<number>, total: number): Array<number | "ellipsis"> {
  const sorted = Array.from(set)
    .filter((n) => n >= 1 && n <= total)
    .sort((a, b) => a - b);
  const out: Array<number | "ellipsis"> = [];
  let prev = 0;
  for (const n of sorted) {
    if (n - prev > 1) out.push("ellipsis");
    out.push(n);
    prev = n;
  }
  return out;
}
