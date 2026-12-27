"use client";

import { Ghost, Skeleton } from "@/shared/ui/skeleton";

export const SIDEBAR_RUNS_LAYOUT_KEY = "sidebar-runs";

// The sidebar shows roughly this many rows before it scrolls; rows past it are
// never seen while the first page loads.
const MAX_HINTED_ROWS = 30;

/** Group sizes trimmed to the rows one screen of the sidebar can show. */
export function sidebarRunGroups(sizes: number[]): number[] {
  const out: number[] = [];
  let left = MAX_HINTED_ROWS;
  for (const size of sizes) {
    if (left <= 0) break;
    const take = Math.min(Math.max(0, Math.floor(size)), left);
    if (take > 0) out.push(take);
    left -= take;
  }
  return out;
}

const ROW_WIDTHS = ["100%", "80%", "60%"];

// Mirrors JobRow (sidebar-row.ts): the name link takes a 44px floor below lg
// and 32px with a 2px gap from lg, and grows to 44px on any coarse pointer (globals.css), so
// the bones reserve those heights and appended rows don't grow on arrival.
// The menu button overlays the status dot, so it reserves no width of its own.
export function SidebarMoreSkeleton({ rows = ROW_WIDTHS.length }: { rows?: number }) {
  return (
    <ul aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => ROW_WIDTHS[i % ROW_WIDTHS.length]).map((width, i) => (
        <li key={i} className="flex min-h-[44px] items-center rounded-lg lg:mb-0.5 lg:min-h-8">
          <span className="flex min-h-[44px] min-w-0 flex-1 items-center gap-2 py-1.5 ps-2.5 pe-3.5 lg:min-h-8 any-pointer-coarse:min-h-[44px] any-pointer-coarse:pe-12">
            <Skeleton height={13} width={width} containerClassName="flex-1 leading-none" />
            <span className="inline-flex any-pointer-coarse:hidden">
              <Skeleton circle width={8} height={8} containerClassName="leading-none" />
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The run list while its first page loads: the date groups and row counts it
 * last showed (see `sidebarRunGroups`), or one generic group on a cold visit.
 * An empty list that is remembered draws nothing.
 */
export function SidebarRunsSkeleton({ groups }: { groups?: number[] }) {
  const sizes = Array.isArray(groups) ? sidebarRunGroups(groups) : [3];
  return (
    <div aria-hidden="true">
      {sizes.map((rows, i) => (
        <div key={i} className="mb-2">
          {/* Same type as the group heading, so the bone takes its line height. */}
          <p className="flex items-center gap-1.5 text-[0.625rem] font-semibold uppercase tracking-[0.12em] ps-2.5 pe-2 py-1.5">
            <Ghost>
              <span className="rounded-sm">00/00/0000</span>
            </Ghost>
          </p>
          <SidebarMoreSkeleton rows={rows} />
        </div>
      ))}
    </div>
  );
}
