"use client";

import { useParams } from "next/navigation";
import { AppSkeletonTheme, Skeleton } from "@/shared/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/shared/ui/primitives/table";
import { hintedCount, useLayoutHint } from "@/shared/lib/layout-hint";

/** Rows the editor shows per page. */
export const EDITOR_PAGE_SIZE = 100;

/** What the editor last rendered for a dataset: its columns, rows on the page, and pager. */
interface EditorLayout {
  cols: number;
  rows: number;
  pager: boolean;
}

export function editorLayoutKey(id: string): string {
  return `dataset-editor:${id}`;
}

// Touch targets (links, icon buttons, inputs) grow to 44px under a coarse
// pointer through the global rule, so the matching bones grow with them.
const COARSE_44 = "any-pointer-coarse:h-[44px]";

/**
 * Loading silhouette for /datasets/[id]/edit, in DatasetEditorView's order: the
 * back link, the title row with its icon actions, then the editable grid inside
 * the same horizontally scrolling card, with the header, cell and add-row
 * heights the real table renders. A revisit draws the dataset's own column
 * and row counts, and its pager, as the editor last showed them.
 *
 * Args:
 *   datasetId: The dataset; the route's id when left out (the chat pane's Data tab passes it).
 */
export function DatasetEditorSkeleton({ datasetId }: { datasetId?: string } = {}) {
  const params = useParams<{ id?: string }>();
  const id = datasetId ?? params?.id;
  const layout = useLayoutHint<EditorLayout>(id ? editorLayoutKey(id) : undefined);
  const COLUMNS = hintedCount(layout?.cols, 3, 12);
  const ROWS = hintedCount(layout?.rows, 8, EDITOR_PAGE_SIZE);
  return (
    <AppSkeletonTheme>
      <div className="flex flex-col gap-4 pb-12" aria-hidden="true">
        <div className={`flex h-7 items-center self-start ${COARSE_44}`}>
          <Skeleton width={110} height={12} containerClassName="flex leading-none" />
        </div>

        <div className="flex flex-wrap items-center gap-2 lg:gap-3">
          <div className="min-w-[min(100%,14rem)] flex-1">
            {/* The real tags: the global h2 size wins over the text-* classes. */}
            <h2 className="truncate text-lg sm:text-xl font-bold tracking-tight">
              <Skeleton width="40%" />
            </h2>
            <p className="text-xs">
              <Skeleton width={120} />
            </p>
          </div>
          <div className="flex items-center gap-2 lg:gap-3">
            {Array.from({ length: 4 }).map((_, i) => (
              <div
                key={i}
                className="flex size-8 items-center justify-center any-pointer-coarse:size-[44px]"
              >
                <Skeleton
                  width={16}
                  height={16}
                  borderRadius={4}
                  containerClassName="flex leading-none"
                />
              </div>
            ))}
          </div>
        </div>

        <div className="overflow-hidden rounded-2xl border border-border/40 bg-card/60">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-12">
                  <Skeleton width={10} height={10} containerClassName="flex leading-none" />
                </TableHead>
                {Array.from({ length: COLUMNS }).map((_, i) => (
                  <TableHead key={i} className="h-auto min-w-[10rem] px-1 py-1">
                    <div className={`flex h-[26px] items-center px-2 ${COARSE_44}`}>
                      <Skeleton height={10} width="55%" containerClassName="flex-1 leading-none" />
                    </div>
                  </TableHead>
                ))}
                <TableHead className="h-auto w-40 py-1">
                  <div className={`flex h-8 items-center ${COARSE_44}`}>
                    <Skeleton height={10} width={80} containerClassName="flex leading-none" />
                  </div>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {Array.from({ length: ROWS }).map((_, row) => (
                <TableRow key={row}>
                  <TableCell className="px-2 py-1">
                    <Skeleton width={12} height={10} containerClassName="flex leading-none" />
                  </TableCell>
                  {Array.from({ length: COLUMNS }).map((_, col) => (
                    <TableCell key={col} className="px-1 py-0.5 align-top">
                      {/* The cell input's own box: border, px-2 py-1, one text-sm line. */}
                      <div className="flex items-center rounded-md border border-transparent px-2 py-1 text-sm any-pointer-coarse:min-h-[44px]">
                        <Skeleton
                          width={`${45 + (((row + 1) * (col + 3) * 7) % 40)}%`}
                          containerClassName="flex-1"
                        />
                      </div>
                    </TableCell>
                  ))}
                  <TableCell />
                </TableRow>
              ))}
            </TableBody>
            <tfoot>
              <TableRow className="border-t">
                <TableCell colSpan={COLUMNS + 2} className="p-1">
                  <div className={`flex h-8 items-center px-3 ${COARSE_44}`}>
                    <Skeleton width={70} height={10} containerClassName="flex leading-none" />
                  </div>
                </TableCell>
              </TableRow>
            </tfoot>
          </Table>
        </div>

        {layout?.pager && (
          <div className="flex items-center justify-end gap-2">
            <span className="flex size-8 any-pointer-coarse:size-[44px]">
              <Skeleton containerClassName="flex flex-1" className="h-full" borderRadius={8} />
            </span>
            <span className="text-xs">
              <Skeleton width={96} />
            </span>
            <span className="flex size-8 any-pointer-coarse:size-[44px]">
              <Skeleton containerClassName="flex flex-1" className="h-full" borderRadius={8} />
            </span>
          </div>
        )}
      </div>
    </AppSkeletonTheme>
  );
}
