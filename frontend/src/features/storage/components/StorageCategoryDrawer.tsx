"use client";

import { TaskProgress } from "@/shared/ui/task-progress";
import * as React from "react";
import { HardDrive, X } from "@/shared/ui/icons";
import { toast } from "react-toastify";
import {
  bulkDeleteStorageItems,
  deleteDataset,
  deleteJob,
  deleteStagedUpload,
  getStorageCategoryItems,
  STORAGE_CHANGED_EVENT,
  type StorageItem,
} from "@/shared/lib/api";
import { deleteConversation, useWorktreeQuestion } from "@/features/agent-panel";
import { EmptyState } from "@/shared/ui/empty-state";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { useRememberedCount, useSkeletonRows } from "@/shared/lib/layout-hint";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/shared/ui/primitives/dialog";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@/shared/ui/primitives/sheet";
import { formatStorageSize } from "@/shared/lib/formatters";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { getActiveDir } from "@/shared/lib/runtime-locale";
import { StorageItemRow, StorageItemsSkeleton } from "./StorageItemRow";
import { categoryMeta } from "../lib/categories";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { TooltipButton } from "@/shared/ui/tooltip-button";
import { RowList } from "@/shared/ui/list-motion";

/** Ids per bulk-delete request. The progress dialog advances one chunk at a time,
 *  and batches no larger than this delete in a single request (no progress bar). */
const CHUNK = 25;

/** Route the per-type single delete to the matching API call. Chats go through the worktree question. */
function deleteItem(item: StorageItem): Promise<unknown> {
  if (item.type === "optimization") return deleteJob(item.id);
  if (item.type === "dataset") return deleteDataset(item.id);
  return deleteStagedUpload(item.id);
}

interface StorageCategoryDrawerProps {
  /** The open category, or ``null`` when the drawer is closed. */
  category: string | null;
  /** Close the drawer (clear the selected category). */
  onClose: () => void;
  /** Fired after a successful delete so the page can refresh its usage gauge. */
  onChanged: () => void;
}

/**
 * A slide-over (matching the admin drawer) listing every item in one storage
 * category. Each row carries a leading checkbox for multi-select; a sticky
 * action bar, a summary confirm, and a determinate progress
 * dialog drive bulk deletion. A per-row trash still offers a quick single delete.
 * Loads the full set — not a top-N — so the user can clear a whole category here.
 */
export function StorageCategoryDrawer({
  category,
  onClose,
  onChanged,
}: StorageCategoryDrawerProps) {
  const isRtl = getActiveDir() === "rtl";
  const [items, setItems] = React.useState<StorageItem[] | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  // The category on screen: it stays while the closed drawer slides out, so the list does not
  // turn into another state on the way. Each opening drops the last items before the first paint.
  const [shown, setShown] = React.useState<string | null>(null);
  const [seen, setSeen] = React.useState<string | null>(null);
  if (category !== seen) {
    setSeen(category);
    if (category) {
      setShown(category);
      setItems(null);
      setFailed(false);
    }
  }
  const layoutKey = shown ? `storage-items:${shown}` : undefined;
  const wait = useWait({
    key: `storage-items:${category}`,
    active: category !== null && items === null && !failed,
    failed,
  });
  const boneRows = useSkeletonRows(layoutKey, 60, 6);
  useRememberedCount(layoutKey, items?.length ? items.length : null);
  const [pending, setPending] = React.useState<StorageItem | null>(null);
  const [deleting, setDeleting] = React.useState(false);
  const [selected, setSelected] = React.useState<Set<string>>(new Set());
  const [anchorIndex, setAnchorIndex] = React.useState<number | null>(null);
  const [bulkConfirm, setBulkConfirm] = React.useState(false);
  const [progress, setProgress] = React.useState<{ done: number; total: number } | null>(null);
  const { removeChat, question: worktreeQuestion } = useWorktreeQuestion();

  React.useEffect(() => {
    setSelected(new Set());
    setAnchorIndex(null);
    if (!category) return;
    let cancelled = false;
    getStorageCategoryItems(category)
      .then((res) => {
        if (!cancelled) setItems(res.items);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [category, attempt]);

  const confirmDelete = React.useCallback(async () => {
    if (!pending) return;
    setDeleting(true);
    try {
      if (pending.type === "chat") {
        // The worktree question takes the place of this one.
        setPending(null);
        if (!(await removeChat(pending.id, deleteConversation))) throw new Error();
      } else await deleteItem(pending);
      setItems(
        (prev) => prev?.filter((it) => !(it.id === pending.id && it.type === pending.type)) ?? null,
      );
      setSelected((prev) => {
        if (!prev.has(pending.id)) return prev;
        const next = new Set(prev);
        next.delete(pending.id);
        return next;
      });
      toast.success(msg("storage.delete.success"));
      onChanged();
      window.dispatchEvent(new Event(STORAGE_CHANGED_EVENT));
      setPending(null);
    } catch {
      toast.error(msg("storage.delete.failed"));
    } finally {
      setDeleting(false);
    }
  }, [pending, onChanged, removeChat]);

  const toggleItem = React.useCallback(
    (item: StorageItem, shiftKey: boolean) => {
      const current = items ?? [];
      const index = current.findIndex((it) => it.id === item.id);
      setSelected((prev) => {
        const next = new Set(prev);
        const willSelect = !prev.has(item.id);
        if (shiftKey && anchorIndex !== null && index !== -1) {
          const [lo, hi] = anchorIndex < index ? [anchorIndex, index] : [index, anchorIndex];
          for (let i = lo; i <= hi; i++) {
            const row = current[i];
            if (!row) continue;
            if (willSelect) next.add(row.id);
            else next.delete(row.id);
          }
        } else if (willSelect) {
          next.add(item.id);
        } else {
          next.delete(item.id);
        }
        return next;
      });
      setAnchorIndex(index);
    },
    [items, anchorIndex],
  );

  const clearSelection = React.useCallback(() => {
    setSelected(new Set());
    setAnchorIndex(null);
  }, []);

  const itemType = categoryMeta(shown)?.itemType;

  const runBulkDelete = React.useCallback(async () => {
    const targets = (items ?? []).filter((it) => selected.has(it.id));
    if (targets.length === 0 || !itemType) return;
    const ids = targets.map((it) => it.id);
    setBulkConfirm(false);
    setProgress({ done: 0, total: ids.length });
    const removed = new Set<string>();
    let skippedCount = 0;
    // One after the other: a shared worktree gets its question at the last chat that uses it.
    const oneByOne = itemType === "chat" && isLocalMode();
    const size = oneByOne ? 1 : CHUNK;
    for (let i = 0; i < ids.length; i += size) {
      const chunk = ids.slice(i, i + size);
      try {
        if (oneByOne) {
          if (await removeChat(chunk[0]!, deleteConversation)) removed.add(chunk[0]!);
          else skippedCount += 1;
        } else {
          const res = await bulkDeleteStorageItems(itemType, chunk);
          res.deleted.forEach((id) => removed.add(id));
          skippedCount += res.skipped.length;
        }
      } catch {
        skippedCount += chunk.length;
      }
      setProgress({ done: Math.min(i + size, ids.length), total: ids.length });
      setItems((prev) => prev?.filter((it) => !removed.has(it.id)) ?? null);
    }
    setSelected(new Set());
    setAnchorIndex(null);
    setProgress(null);
    onChanged();
    window.dispatchEvent(new Event(STORAGE_CHANGED_EVENT));
    const n = removed.size;
    if (skippedCount === 0) toast.success(formatMsg("storage.bulk.deleted", { n }));
    else if (n === 0) toast.error(msg("storage.bulk.failed"));
    else toast.warning(formatMsg("storage.bulk.partial", { n, skipped: skippedCount }));
  }, [items, selected, itemType, onChanged, removeChat]);

  const list = items ?? [];
  const selectedBytes = list.reduce((sum, it) => (selected.has(it.id) ? sum + it.bytes : sum), 0);
  const running = progress !== null;
  const busy = deleting || running;

  const meta = categoryMeta(shown);
  const labelKey = meta?.label;
  const descKey = meta?.description ?? "storage.category.subtitle";

  // Bold the item name in the delete prompt, like the dashboard delete dialogs.
  // ``msg`` returns a plain string, so split the template on its placeholders and
  // render name + size in their own ``<bdi>`` spans — bolding the name and
  // keeping the directional isolation ``formatTemplate`` would otherwise inject.
  const [deleteBefore, deleteRest = ""] = msg("storage.delete.body").split("{name}");
  const [deleteMid, deleteTail = ""] = deleteRest.split("{size}");
  // Same split for the bulk confirm so the count and freed size get the bold
  // emphasis the single-delete name does, instead of inlining into a flat string.
  const [bulkBefore, bulkRest = ""] = msg("storage.bulk.confirm.body").split("{n}");
  const [bulkMid, bulkTail = ""] = bulkRest.split("{size}");

  return (
    <>
      <Sheet open={category !== null} onOpenChange={(open) => !open && !busy && onClose()}>
        <SheetContent
          side={isRtl ? "left" : "right"}
          aria-describedby={undefined}
          className="w-full gap-0 p-0 sm:max-w-lg"
        >
          <SheetHeader className="shrink-0 border-b border-border/40 px-6 py-4">
            <div className="flex items-center gap-2">
              <HardDrive className="size-4 text-muted-foreground" aria-hidden="true" />
              <SheetTitle>{labelKey ? msg(labelKey) : ""}</SheetTitle>
            </div>
            <p className="text-xs text-muted-foreground">{msg(descKey)}</p>
          </SheetHeader>

          <div className="relative min-h-0 flex-1 overflow-y-auto px-3 py-3">
            <WaitProgress wait={wait} label={msg("storage.items.loading")} floating />
            {failed ? (
              <div className="py-6">
                <EmptyState
                  icon={HardDrive}
                  iconWrap="tile"
                  title={msg("storage.items.error")}
                  action={{
                    label: msg("settings.retry"),
                    onClick: () => {
                      setFailed(false);
                      setAttempt((n) => n + 1);
                    },
                  }}
                />
              </div>
            ) : items === null ? (
              <StorageItemsSkeleton rows={boneRows} type={itemType} />
            ) : list.length === 0 ? (
              <div className="py-6">
                <EmptyState icon={HardDrive} iconWrap="tile" title={msg("storage.items.empty")} />
              </div>
            ) : (
              <RowList className="flex flex-col">
                {list.map((item) => (
                  <StorageItemRow
                    key={`${item.type}:${item.id}`}
                    item={item}
                    selected={selected.has(item.id)}
                    onToggle={toggleItem}
                    onDelete={setPending}
                    onNavigate={onClose}
                  />
                ))}
              </RowList>
            )}
          </div>

          {selected.size > 0 && (
            <div className="shrink-0 flex items-center justify-between gap-3 border-t border-border/40 bg-background/95 px-4 py-3 backdrop-blur supports-[backdrop-filter]:bg-background/80">
              <div className="flex min-w-0 items-center gap-2">
                <TooltipButton tooltip={msg("storage.select.clear")}>
                  <button
                    type="button"
                    className="close-button shrink-0"
                    onClick={clearSelection}
                    disabled={busy}
                    aria-label={msg("storage.select.clear")}
                  >
                    <X />
                  </button>
                </TooltipButton>
                <span className="truncate text-sm tabular-nums text-foreground">
                  {formatMsg("storage.bulk.bar.summary", {
                    n: selected.size,
                    size: formatStorageSize(selectedBytes),
                  })}
                </span>
              </div>
              <Button variant="destructive" onClick={() => setBulkConfirm(true)} disabled={busy}>
                {formatMsg("storage.bulk.delete", { n: selected.size })}
              </Button>
            </div>
          )}
        </SheetContent>
      </Sheet>

      <ConfirmDialog
        open={pending !== null}
        onOpenChange={(next) => !next && setPending(null)}
        variant="danger"
        title={msg("storage.delete.title")}
        description={
          pending ? (
            <>
              {deleteBefore}
              <bdi className="font-semibold text-foreground">{pending.name}</bdi>
              {deleteMid}
              <bdi className="font-semibold text-foreground">
                {formatStorageSize(pending.bytes)}
              </bdi>
              {deleteTail}
            </>
          ) : (
            ""
          )
        }
        cancelLabel={msg("storage.delete.cancel")}
        confirmLabel={msg("storage.delete.confirm")}
        onConfirm={confirmDelete}
        pending={deleting}
      />

      <ConfirmDialog
        open={bulkConfirm}
        onOpenChange={(next) => !next && setBulkConfirm(false)}
        variant="danger"
        title={formatMsg("storage.bulk.confirm.title", { n: selected.size })}
        description={
          <>
            {bulkBefore}
            <bdi className="font-semibold text-foreground">{selected.size}</bdi>
            {bulkMid}
            <bdi className="font-semibold text-foreground">{formatStorageSize(selectedBytes)}</bdi>
            {bulkTail}
          </>
        }
        cancelLabel={msg("storage.delete.cancel")}
        confirmLabel={msg("storage.delete.confirm")}
        onConfirm={runBulkDelete}
        pending={running}
      />

      <Dialog open={running && (progress?.total ?? 0) > CHUNK}>
        <DialogContent
          aria-describedby={undefined}
          showCloseButton={false}
          className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
          onEscapeKeyDown={(event) => event.preventDefault()}
          onPointerDownOutside={(event) => event.preventDefault()}
          onInteractOutside={(event) => event.preventDefault()}
        >
          <DialogHeader>
            <DialogTitle>{msg("storage.bulk.progress.title")}</DialogTitle>
          </DialogHeader>
          <TaskProgress
            value={progress?.done ?? 0}
            max={progress?.total ?? 0}
            count={`${progress?.done ?? 0}/${progress?.total ?? 0}`}
            aria-label={formatMsg("storage.bulk.progress.count", {
              done: progress?.done ?? 0,
              total: progress?.total ?? 0,
            })}
          />
        </DialogContent>
      </Dialog>
      {worktreeQuestion}
    </>
  );
}
