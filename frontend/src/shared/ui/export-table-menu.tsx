"use client";

import {
  BracketsCurly,
  Database,
  DownloadSimple,
  Feather,
  FileCsv,
  Stack,
  Table,
  type Icon,
} from "@/shared/ui/icons";
import { Popover as PopoverPrimitive } from "radix-ui";
import { toast } from "react-toastify";
import { Button } from "@/shared/ui/primitives/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/shared/ui/primitives/tooltip";
import { cn } from "@/shared/lib/utils";
import { SlidingHighlight } from "@/shared/ui/primitives/sliding-highlight";
import { formatMsg, msg } from "@/shared/lib/messages";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import {
  COMPACT_POPOVER_ICON_CLASS,
  COMPACT_POPOVER_ITEM_CLASS,
  COMPACT_POPOVER_PANEL_CLASS,
  moveByMenuKeys,
} from "@/shared/ui/compact-popover-menu";
import {
  COLUMNAR_FORMATS,
  EmptyTableExportError,
  exportTable,
  TABLE_EXPORT_FORMATS,
  type TableExportFormat,
  type TableExportOptions,
} from "@/shared/lib/export-table";

const FORMAT_META: Record<TableExportFormat, { label: string; ext: string; Icon: Icon }> = {
  csv: { label: "CSV", ext: ".csv", Icon: FileCsv },
  json: { label: "JSON", ext: ".json", Icon: BracketsCurly },
  xlsx: { label: "Excel", ext: ".xlsx", Icon: Table },
  parquet: { label: "Parquet", ext: ".parquet", Icon: Stack },
  feather: { label: "Feather", ext: ".feather", Icon: Feather },
};

export interface ExportTableMenuProps {
  /**
   * Produce the export payload lazily, at click time, so the download always
   * reflects the table's *current* filtered/sorted rows rather than a snapshot
   * from render.
   */
  getData: () => TableExportOptions;
  /** Render just the download icon (for tight table toolbars) instead of a labelled button. */
  iconOnly?: boolean;
  /** Disable the trigger (e.g. while the table is still loading). */
  disabled?: boolean;
  /** Popover edge alignment; defaults to the menu's end (RTL-aware via Radix). */
  align?: "start" | "center" | "end";
  className?: string;
}

/**
 * Download control for any data table: a small trigger that opens a format
 * picker (CSV, JSON, Excel, plus columnar Parquet/Feather) and writes the file
 * client-side via {@link exportTable}. Drop it into a table's header and hand it
 * a `getData` thunk that returns the rows currently on screen.
 */
export function ExportTableMenu({
  getData,
  iconOnly = true,
  disabled = false,
  align = "end",
  className,
}: ExportTableMenuProps) {
  async function handle(format: TableExportFormat) {
    try {
      const data = getData();
      await exportTable(data, format);
      const count = data.rows.length.toLocaleString(getActiveIntlLocale());
      toast.success(formatMsg("export.table.done", { count }));
    } catch (err) {
      if (err instanceof EmptyTableExportError) {
        toast.info(msg("export.table.empty"));
        return;
      }
      toast.error(msg("export.table.failed"));
    }
  }

  // The muted color is 4.3:1 on the dark lit row.
  const extCls =
    "ms-auto font-mono text-[0.625rem] text-muted-foreground in-[.bui-menu-row:is(:hover,:focus-visible)]:text-foreground/70";

  return (
    <PopoverPrimitive.Root>
      {iconOnly ? (
        <Tooltip>
          <TooltipTrigger asChild>
            <PopoverPrimitive.Trigger asChild>
              <Button
                variant="ghost"
                size="icon-sm"
                disabled={disabled}
                aria-label={msg("export.table.aria")}
                className={className}
              >
                <DownloadSimple className="size-[1.05rem] text-primary dark:text-white" aria-hidden="true" />
              </Button>
            </PopoverPrimitive.Trigger>
          </TooltipTrigger>
          <TooltipContent>{msg("export.table.aria")}</TooltipContent>
        </Tooltip>
      ) : (
        <PopoverPrimitive.Trigger asChild>
          <Button
            variant="outline"
            size="sm"
            disabled={disabled}
            aria-label={msg("export.table.aria")}
            className={cn("gap-1.5", className)}
          >
            <DownloadSimple className="size-[1.05rem] text-primary dark:text-white" aria-hidden="true" />
            {msg("export.table.button")}
          </Button>
        </PopoverPrimitive.Trigger>
      )}
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          align={align}
          side="bottom"
          sideOffset={6}
          className={COMPACT_POPOVER_PANEL_CLASS}
          onKeyDown={moveByMenuKeys}
        >
          <SlidingHighlight />
          {TABLE_EXPORT_FORMATS.map((fmt) => {
            const { label, ext, Icon } = FORMAT_META[fmt];
            // A labelled divider introduces the columnar group so the analytics
            // formats read as a distinct, purposeful choice.
            const startsColumnar = fmt === "parquet";
            return (
              <div key={fmt}>
                {startsColumnar && (
                  <div className="mx-3.5 mt-1.5 mb-1 border-t border-border/40 pt-1.5 text-[0.625rem] font-medium uppercase tracking-wide text-muted-foreground">
                    {msg("export.table.columnar")}
                  </div>
                )}
                <PopoverPrimitive.Close asChild>
                  <button
                    type="button"
                    onClick={() => handle(fmt)}
                    className={COMPACT_POPOVER_ITEM_CLASS}
                  >
                    <Icon className={COMPACT_POPOVER_ICON_CLASS} />
                    <span className="flex-1 text-start">{label}</span>
                    <span className={extCls}>{ext}</span>
                  </button>
                </PopoverPrimitive.Close>
              </div>
            );
          })}
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  );
}
