"use client";

import { cn } from "@/shared/lib/utils";
import { Ghost, Skeleton } from "@/shared/ui/skeleton";

export const SIDEBAR_RUNS_LAYOUT_KEY = "sidebar-runs";
/** The project view has its own headings, and a closed project shows no rows. */
export const SIDEBAR_PROJECT_RUNS_LAYOUT_KEY = "sidebar-runs:projects";

// The sidebar shows roughly this many rows before it scrolls; rows past it are
// never seen while the first page loads.
const MAX_HINTED_ROWS = 30;

/**
 * Group sizes trimmed to the rows one screen of the sidebar can show.
 * `keepClosed` keeps the groups of 0 rows: a closed project still shows its heading.
 */
export function sidebarRunGroups(sizes: number[], keepClosed = false): number[] {
  const out: number[] = [];
  let left = MAX_HINTED_ROWS;
  for (const size of sizes) {
    if (left <= 0) break;
    const take = Math.min(Math.max(0, Math.floor(size)), left);
    if (take === 0 && !keepClosed) continue;
    out.push(take);
    left -= Math.max(1, take);
  }
  return out;
}

const ROW_WIDTHS = ["100%", "80%", "60%"];

// Mirrors JobRow (sidebar-row.ts): the name link takes a 44px floor below lg
// and 32px with a 2px gap from lg, and grows to 44px on any coarse pointer (globals.css), so
// the bones reserve those heights and appended rows don't grow on arrival.
// The menu button overlays the status dot, so it reserves no width of its own.
// On a coarse pointer the dot leads the name, as in JobRow.
export function SidebarMoreSkeleton({ rows = ROW_WIDTHS.length }: { rows?: number }) {
  return (
    <ul aria-hidden="true">
      {Array.from({ length: rows }, (_, i) => ROW_WIDTHS[i % ROW_WIDTHS.length]).map((width, i) => (
        <li key={i} className="flex min-h-[44px] items-center rounded-lg lg:mb-0.5 lg:min-h-8">
          <span className="flex min-h-[44px] min-w-0 flex-1 items-center gap-2 py-1.5 ps-2.5 pe-3.5 lg:min-h-8 any-pointer-coarse:min-h-[44px] any-pointer-coarse:pe-12">
            <span className="hidden any-pointer-coarse:inline-flex">
              <Skeleton borderRadius={0} width={8} height={8} containerClassName="leading-none" />
            </span>
            <Skeleton height={13} width={width} containerClassName="flex-1 leading-none" />
            <span className="inline-flex any-pointer-coarse:hidden">
              <Skeleton borderRadius={0} width={8} height={8} containerClassName="leading-none" />
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The run list while its first page loads: the date or project groups and row counts it
 * last showed (see `sidebarRunGroups`), or one generic group on a cold visit.
 * A remembered empty list gets the generic group too: the wait must never look blank.
 */
export function SidebarRunsSkeleton({
  groups,
  byProject = false,
}: {
  groups?: number[];
  byProject?: boolean;
}) {
  const known = Array.isArray(groups) ? sidebarRunGroups(groups, byProject) : [];
  const sizes = known.length > 0 ? known : [3];
  if (byProject)
    return (
      <div aria-hidden="true" className="pt-1">
        {sizes.map((rows, i) => (
          <div key={i} className={cn("-mt-1 flow-root", rows > 0 && "pb-0.5")}>
            {/* WorkspaceGroupHeader's box. */}
            <div className="mt-5 mb-1 flex h-8 items-center gap-1.5 ps-2.5 pe-1">
              <Skeleton width={16} height={16} borderRadius={0} />
              <Skeleton width={104} height={13} />
            </div>
            {rows > 0 && <SidebarMoreSkeleton rows={rows} />}
          </div>
        ))}
      </div>
    );
  return (
    <div aria-hidden="true">
      {sizes.map((rows, i) => (
        <div key={i} className="mb-2">
          {/* Same type as the group heading, so the bone takes its line height. */}
          <p className="flex items-center gap-1.5 text-[0.625rem] font-semibold uppercase tracking-[0.12em] ps-2.5 pe-2 py-1.5">
            <Ghost>
              <span className="rounded-sm">00/00/0000</span>
              <span className="rounded-sm font-normal">0</span>
            </Ghost>
          </p>
          <SidebarMoreSkeleton rows={rows} />
        </div>
      ))}
    </div>
  );
}
