"use client";

import * as React from "react";
import Link from "next/link";
import {
  Database,
  FileText,
  ChatText,
  Trash,
  ArrowSquareOut,
  ChartLineUp,
  type Icon,
} from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import {
  LIST_ROW_ICON_CLASS,
  LIST_ROW_META_CLASS,
  LIST_ROW_META_DOT_CLASS,
  LIST_ROW_TITLE_CLASS,
} from "@/shared/ui/list-row";
import { SelectCheckbox } from "@/shared/ui/select-checkbox";
import { Bone, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { RemovableRow } from "@/shared/ui/list-motion";
import { cn } from "@/shared/lib/utils";
import { formatStorageSize } from "@/shared/lib/formatters";
import { msg, type MessageKey } from "@/shared/lib/messages";
import type { StorageItem } from "@/shared/lib/api";
import { clickDatasetLink, datasetHref } from "@/features/artifacts";

/** Per-type icon, in-app jump target, and label key for a ranked storage item. */
const TYPE_META: Record<
  StorageItem["type"],
  { icon: Icon; label: MessageKey; href: (id: string) => string | null }
> = {
  optimization: {
    icon: ChartLineUp,
    label: "storage.type.optimization",
    href: (id) => `/optimizations/${id}`,
  },
  dataset: {
    icon: Database,
    label: "storage.type.dataset",
    href: datasetHref,
  },
  chat: {
    icon: ChatText,
    label: "storage.type.chat",
    href: (id) => `/chat?chat=${encodeURIComponent(id)}`,
  },
  // Pending uploads are transient wizard rows with no page of their own.
  staged_upload: {
    icon: FileText,
    label: "storage.type.staged_upload",
    href: () => null,
  },
};

/** Inputs for one row in a storage cleanup list. */
interface StorageItemRowProps {
  item: StorageItem;
  /** Whether this row is in the multi-select set. */
  selected: boolean;
  /** Toggle this row's selection; ``shiftKey`` requests a contiguous range from
   *  the previously toggled row. The row body is otherwise inert. */
  onToggle: (item: StorageItem, shiftKey: boolean) => void;
  onDelete: (item: StorageItem) => void;
  /** Fired when the open link is followed, so a host drawer can close itself
   *  instead of staying in front of the destination it just navigated to. */
  onNavigate?: () => void;
}

/**
 * One ranked item: a leading select checkbox, a type glyph, the item's name and
 * kind, its size, an optional jump to where it lives, and an in-place delete.
 * Only the checkbox (and the open/delete controls) is interactive — the row body
 * is inert so selection is never triggered by a stray click.
 */
export function StorageItemRow({
  item,
  selected,
  onToggle,
  onDelete,
  onNavigate,
}: StorageItemRowProps) {
  const meta = TYPE_META[item.type];
  const Icon = meta.icon;
  const href = meta.href(item.id);

  return (
    <RemovableRow
      className={cn(
        "group flex items-center gap-3 rounded-lg px-2 py-2.5 transition-colors duration-150",
        selected ? "bg-primary-fill/[0.08] hover:bg-primary-fill/[0.12]" : "hover:bg-muted/50",
      )}
    >
      <SelectCheckbox
        checked={selected}
        onToggle={(shift) => onToggle(item, shift)}
        ariaLabel={msg("storage.select.item")}
      />
      <span className={LIST_ROW_ICON_CLASS}>
        <Icon className="size-4" />
      </span>
      <div className="min-w-0 flex-1">
        {/* The name's own direction puts the ellipsis at its end; the fit width keeps it by the icon. */}
        <p dir="auto" className={cn(LIST_ROW_TITLE_CLASS, "w-fit max-w-full")}>
          {item.name}
        </p>
        <p className={LIST_ROW_META_CLASS}>
          <span className="truncate">{msg(meta.label)}</span>
          <span aria-hidden="true" className={cn(LIST_ROW_META_DOT_CLASS, "sm:hidden")}>
            ·
          </span>
          <span className="shrink-0 sm:hidden">{formatStorageSize(item.bytes)}</span>
        </p>
      </div>
      <span className="hidden shrink-0 text-sm tabular-nums text-muted-foreground sm:inline">
        {formatStorageSize(item.bytes)}
      </span>
      <div className="flex shrink-0 items-center gap-0.5">
        {href && (
          <Button
            asChild
            variant="ghost"
            size="icon-sm"
            aria-label={msg("storage.item.open")}
            className="text-muted-foreground hover:text-foreground"
          >
            <Link
              href={href}
              onClick={(event) => {
                if (item.type === "dataset") clickDatasetLink(event, item.id);
                onNavigate?.();
              }}
            >
              <ArrowSquareOut className="size-4 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" />
            </Link>
          </Button>
        )}
        <Button
          variant="ghost"
          size="icon-sm"
          onClick={() => onDelete(item)}
          aria-label={msg("storage.item.delete")}
          className="text-muted-foreground hover:bg-destructive/10 hover:text-destructive"
        >
          <Trash className="size-4" />
        </Button>
      </div>
    </RemovableRow>
  );
}

const NAME_WIDTHS = ["58%", "42%", "66%", "50%"];

/** The rows of one category while they load. A staged upload has no page, so no open link. */
export function StorageItemsSkeleton({ rows, type }: { rows: number; type?: StorageItem["type"] }) {
  return (
    <SkeletonStatus label={msg("storage.items.loading")}>
      <div className="flex flex-col">
        {Array.from({ length: rows }, (_, row) => (
          <div key={row} className="flex items-center gap-3 px-2 py-2.5">
            <Bone className="size-5" />
            <Bone className="size-9 rounded-xl" />
            <div className="min-w-0 flex-1">
              <div className={LIST_ROW_TITLE_CLASS}>
                <Skeleton width={NAME_WIDTHS[row % NAME_WIDTHS.length]} />
              </div>
              <div className="mt-1 text-xs">
                <Skeleton width={72} />
              </div>
            </div>
            <Bone className="hidden h-3.5 w-14 sm:block" />
            <div className="flex shrink-0 items-center gap-0.5">
              {type !== "staged_upload" && <IconButtonBone />}
              <IconButtonBone />
            </div>
          </div>
        ))}
      </div>
    </SkeletonStatus>
  );
}
