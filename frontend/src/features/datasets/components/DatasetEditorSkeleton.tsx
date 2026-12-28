"use client";

import { useParams } from "next/navigation";
import { ChartLineUp } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { EmptyState } from "@/shared/ui/empty-state";
import { AppSkeletonTheme, Skeleton, TextBone } from "@/shared/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/shared/ui/primitives/table";
import { hintedCount, useLayoutHint } from "@/shared/lib/layout-hint";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { DatasetRowsView } from "./DatasetRowsView";

/** Rows the editor shows per page. */
export const EDITOR_PAGE_SIZE = 100;

/** The line of the back link and the autosave state. It is higher than each of its texts. */
export const EDITOR_BACK_CLASS =
  "flex min-h-8 items-center justify-between gap-2 any-pointer-coarse:min-h-[44px]";

/**
 * The title row of the editor and of its skeleton. The width of the page decides if the actions go
 * below the title, not the width of the actions, which are wider on touch.
 */
export const EDITOR_HEADER_CLASS =
  "flex flex-wrap items-center gap-2 lg:gap-3 not-any-pointer-coarse:@min-[500px]:flex-nowrap any-pointer-coarse:@min-[580px]:flex-nowrap";
export const EDITOR_TITLE_CLASS =
  "min-w-0 basis-full not-any-pointer-coarse:@min-[500px]:flex-1 any-pointer-coarse:@min-[580px]:flex-1";
// The 44px touch boxes already hold the icons apart; without a gap the line fits a 320px phone.
export const EDITOR_ACTIONS_CLASS =
  "flex flex-wrap items-center gap-2 lg:gap-3 any-pointer-coarse:@max-[280px]:gap-x-0";
/**
 * Undo and redo. On the narrowest touch phones they have their own line. A wider page keeps one
 * line of actions; in languages with a long usage label the usage count can still wrap it.
 */
export const EDITOR_HISTORY_CLASS =
  "flex items-center gap-0.5 any-pointer-coarse:@max-[310px]:basis-full";

/** What the editor last rendered for a dataset: its columns, rows on the page, pager, and role. */
export interface EditorLayout {
  cols: number;
  rows: number;
  pager: boolean;
  /** True when the user can only read the dataset, so the page has no undo, redo or share. */
  viewer?: boolean;
  /** True when the user owns the dataset: only an owner has the share button. */
  owner?: boolean;
}

export function editorLayoutKey(id: string): string {
  return `dataset-editor:${id}`;
}

// Touch targets (links, icon buttons, inputs) grow to 44px under a coarse
// pointer through the global rule, so the matching bones grow with them.
const COARSE_44 = "any-pointer-coarse:h-[44px]";

const noop = () => {};

/** An icon button's box with its icon. */
function IconBone() {
  return (
    <div className="flex size-8 items-center justify-center any-pointer-coarse:size-[44px]">
      <Skeleton width={16} height={16} borderRadius={4} containerClassName="flex leading-none" />
    </div>
  );
}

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
      <div className="@container flex flex-col gap-4 pb-12" aria-hidden="true">
        <div className={EDITOR_BACK_CLASS}>
          <Skeleton width={110} height={12} containerClassName="flex leading-none" />
        </div>

        <div className={EDITOR_HEADER_CLASS}>
          <div className={EDITOR_TITLE_CLASS}>
            {/* The real tags: the global h2 size wins over the text-* classes. */}
            <h2 className="truncate text-lg sm:text-xl font-bold tracking-tight">
              <Skeleton width="40%" />
            </h2>
            <p className="text-xs">
              <Skeleton width={120} />
            </p>
          </div>
          <div className={EDITOR_ACTIONS_CLASS}>
            {!layout?.viewer && (
              <div className={EDITOR_HISTORY_CLASS}>
                <IconBone />
                <IconBone />
              </div>
            )}
            <div className="relative flex">
              {/* The usage button's own label, not visible, gives the bone its width in each language. */}
              <Button variant="ghost" size="sm" className="invisible gap-1.5">
                <ChartLineUp className="size-4" />
                {msg("datasets.detail.tab.usage")}
              </Button>
              <Skeleton
                height={12}
                containerClassName="absolute inset-x-2.5 inset-y-0 flex items-center leading-none"
                className="flex-1"
              />
            </div>
            {!layout?.viewer && (
              <>
                <IconBone />
                {layout?.owner !== false && !isLocalMode() && <IconBone />}
              </>
            )}
          </div>
        </div>

        {layout?.viewer ? (
          <div className="flex min-h-[60dvh] flex-col overflow-hidden rounded-2xl border border-border/40 bg-card/60">
            <DatasetRowsView
              rows={null}
              bones={{ columns: COLUMNS, rows: ROWS }}
              readerIndex={null}
              setReaderIndex={noop}
            />
          </div>
        ) : (
          <div className="overflow-hidden rounded-2xl border border-border/40 bg-card/60">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-12">
                    <Skeleton width={10} height={10} containerClassName="flex leading-none" />
                  </TableHead>
                  {Array.from({ length: COLUMNS }).map((_, i) => (
                    <TableHead key={i} className="h-auto min-w-[10rem] px-1 py-1">
                      <div className="flex items-center gap-1">
                        <div className={`flex h-[26px] flex-1 items-center px-2 ${COARSE_44}`}>
                          <Skeleton
                            height={10}
                            width="55%"
                            containerClassName="flex-1 leading-none"
                          />
                        </div>
                        <span className="flex size-7 shrink-0 items-center justify-center any-pointer-coarse:size-[44px]">
                          <Skeleton width={14} height={14} containerClassName="flex leading-none" />
                        </span>
                      </div>
                    </TableHead>
                  ))}
                  <TableHead className="h-auto w-40 py-1">
                    <div className={`flex h-8 items-center px-2.5 ${COARSE_44}`}>
                      <Skeleton height={10} width={80} containerClassName="flex leading-none" />
                    </div>
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {Array.from({ length: ROWS }).map((_, row) => (
                  <TableRow key={row}>
                    <TableCell className="px-2 py-1">
                      <div className="flex items-center gap-1">
                        <Skeleton width={12} height={10} containerClassName="flex leading-none" />
                        {/* The delete button sits beside the number on a phone, over the edge from sm. */}
                        <span className="flex size-7 items-center justify-center any-pointer-coarse:size-[44px] sm:hidden">
                          <Skeleton width={14} height={14} containerClassName="flex leading-none" />
                        </span>
                      </div>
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
                {ROWS === 0 && (
                  <TableRow>
                    <TableCell colSpan={COLUMNS + 2} className="p-0 whitespace-normal">
                      <EmptyState
                        variant="list"
                        title={<TextBone>{msg("datasets.editor.empty")}</TextBone>}
                      />
                    </TableCell>
                  </TableRow>
                )}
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
        )}

        {layout?.pager && !layout.viewer && (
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
