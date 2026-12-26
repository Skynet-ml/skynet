"use client";

/**
 * The kit's data table (SKY-1054): the filtered rows, one page at a time.
 * A click on a row makes it the current row.
 */

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { CaretLeft, CaretRight } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import type { KitState } from "./ComponentView";
import type { DataTableNode } from "./schema";

const CELL_CHARS = 120;

function cell(value: unknown): string {
  if (value === undefined || value === null) return "";
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > CELL_CHARS ? `${text.slice(0, CELL_CHARS)}…` : text;
}

/**
 * Show the rows in pages.
 *
 * Args:
 *   node: The table's description.
 *   kit: The view's state.
 */
export function DataTable({ node, kit }: { node: DataTableNode; kit: KitState }) {
  const columns = node.columns ?? kit.data.columns;
  const pages = Math.max(1, Math.ceil(kit.visible.length / node.page_size));
  const [page, setPage] = React.useState(0);
  // The page follows the current row, so a keyboard move never leaves the table behind,
  // also after the user turned to another page by hand.
  const currentPage = kit.position >= 0 ? Math.floor(kit.position / node.page_size) : 0;
  const currentId = kit.current?.id;
  React.useEffect(() => setPage(currentPage), [currentPage, currentId]);
  const shownPage = Math.min(page, pages - 1);
  const rows = kit.visible.slice(shownPage * node.page_size, (shownPage + 1) * node.page_size);
  const rtl = getActiveDir() === "rtl";
  const Prev = rtl ? CaretRight : CaretLeft;
  const Next = rtl ? CaretLeft : CaretRight;
  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-xs text-muted-foreground">
            <tr>
              {columns.map((column) => (
                <th key={column} scope="col" className="px-2 py-1.5 text-start font-medium">
                  <span dir="auto">{column}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const current = row.id === kit.current?.id;
              return (
                <tr
                  key={row.id}
                  aria-current={current || undefined}
                  className={cn("cursor-pointer border-t hover:bg-muted/40", current && "bg-accent")}
                  onClick={() => kit.select(row.id)}
                >
                  {columns.map((column, i) => (
                    // The cell aligns with the table; only its value takes its own direction.
                    <td key={column} className="max-w-64 truncate px-2 py-1.5 text-start">
                      {i === 0 ? (
                        <button
                          type="button"
                          dir="auto"
                          className="max-w-full truncate text-start underline-offset-2 hover:underline"
                          onClick={(event) => {
                            event.stopPropagation();
                            kit.select(row.id);
                          }}
                        >
                          {cell(kit.valueOf(row, column)) || formatMsg("artifacts.kit.table.row", { id: row.id + 1 })}
                        </button>
                      ) : (
                        <span dir="auto">{cell(kit.valueOf(row, column))}</span>
                      )}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="flex items-center justify-end gap-2 text-xs text-muted-foreground">
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={msg("artifacts.kit.table.previous_page")}
            // aria-disabled, not disabled: a disabled button drops the focus out of the view, and its keys stop.
            aria-disabled={shownPage === 0 || undefined}
            className="aria-disabled:opacity-50"
            onClick={() => shownPage > 0 && setPage(shownPage - 1)}
          >
            <Prev aria-hidden />
          </Button>
          <span className="tabular-nums">
            {formatMsg("artifacts.kit.table.page", { n: shownPage + 1, total: pages })}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            aria-label={msg("artifacts.kit.table.next_page")}
            aria-disabled={shownPage >= pages - 1 || undefined}
            className="aria-disabled:opacity-50"
            onClick={() => shownPage < pages - 1 && setPage(shownPage + 1)}
          >
            <Next aria-hidden />
          </Button>
        </div>
      )}
    </div>
  );
}
