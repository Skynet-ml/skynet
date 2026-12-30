"use client";

import * as React from "react";
import { useRouter, useSearchParams } from "next/navigation";
import {
  Database,
  MagnifyingGlass,
  PencilSimple,
  ShareNetwork,
  Table,
  UploadSimple,
} from "@/shared/ui/icons";
import { toast } from "react-toastify";
import { Button } from "@/shared/ui/primitives/button";
import { EmptyState } from "@/shared/ui/empty-state";
import { SearchField } from "@/shared/ui/search-field";
import { SelectionAction, SelectionBar } from "@/shared/ui/selection-bar";
import {
  bulkDeleteDatasets,
  isStorageQuotaError,
  saveDataset,
  type ConnectorProvider,
  type DatasetSummary,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { DATASET_UPLOAD_ACCEPT, parseDatasetFile } from "@/shared/lib/parse-dataset";
import { track, TelemetryEvent } from "@/shared/lib/telemetry";
import { cn } from "@/shared/lib/utils";
import {
  LIST_TOOLBAR_ACTIONS_CLASS,
  LIST_TOOLBAR_BUTTON_CLASS,
  LIST_TOOLBAR_CLASS,
  LIST_TOOLBAR_SEARCH_CLASS,
} from "@/shared/ui/list-page-skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { ImportFromMenu } from "@/features/connectors";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { useDatasets } from "../hooks/use-datasets";
import { DatasetCard } from "./DatasetCard";
import { DatasetRenameDialog } from "./DatasetRenameDialog";
import { DatasetShareDialog } from "./DatasetShareDialog";
import { DATASETS_LAYOUT_KEY, DatasetsSkeleton } from "./DatasetsSkeleton";
import { rememberLayout } from "@/shared/lib/layout-hint";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { SearchInput } from "@/shared/ui/search-input";
import { RemovableRow, RowList, useListEntrance } from "@/shared/ui/list-motion";

/** What the library shows while it has no datasets to list. */
export type DatasetsViewState =
  | { kind: "loading" }
  | { kind: "error"; retry: () => void }
  | { kind: "empty" };

/**
 * The personal dataset library: the /datasets page and the chat pane's Data tab.
 * Lists owned and shared-in datasets as searchable cards over a usage meter, with
 * a drag-in / click upload that parses CSV/JSON/XLSX and saves a new entry.
 * Clicking a card (or arriving with ``?open=<id>``) opens that dataset, where it
 * can be viewed, edited, exported, tagged and traced to the optimizations that
 * used it.
 *
 * Args:
 *   onOpen: Opens a dataset in place of its page (the Data tab, SKY-1153). An
 *     upload or an import then opens the new dataset too.
 *   onListed: Gets each loaded list, so the Data tab's labels follow renames.
 *   renderState: Draws the view while the library has no datasets to show (loading,
 *     a failed read, or empty), in place of the page's own states (the Data tab). A
 *     refetch with datasets on screen keeps the list.
 *   className: Added to the view's root.
 *   compact: Draws the header and the rows as the artifact pane's other list tabs draw
 *     theirs: xs controls, a small search field and plain bordered rows (the Data tab).
 */
export function DatasetsView({
  onOpen,
  onListed,
  renderState,
  className,
  compact = false,
}: {
  onOpen?: (dataset: DatasetSummary) => void;
  onListed?: (datasets: DatasetSummary[]) => void;
  renderState?: (state: DatasetsViewState) => React.ReactNode;
  className?: string;
  compact?: boolean;
} = {}) {
  const { datasets, loading, error, refetch } = useDatasets();
  React.useEffect(() => {
    if (datasets) onListed?.(datasets);
  }, [datasets, onListed]);
  const handleImported = (dataset: DatasetSummary, provider: ConnectorProvider) => {
    track(TelemetryEvent.DatasetCreated, { source: provider, rows: dataset.row_count });
    refetch();
    onOpen?.(dataset);
  };
  const searchParams = useSearchParams();
  const router = useRouter();
  const [search, setSearch] = React.useState("");
  const openDataset = React.useCallback(
    (dataset: DatasetSummary, replace = false) => {
      if (onOpen) {
        onOpen(dataset);
        return;
      }
      const href = `/datasets/${dataset.id}/edit?name=${encodeURIComponent(dataset.name)}`;
      if (replace) router.replace(href);
      else router.push(href);
    },
    [router, onOpen],
  );
  const [dragging, setDragging] = React.useState(false);
  const [upload, setUpload] = React.useState<{
    size: number;
    active: boolean;
    failed: boolean;
  } | null>(null);
  const uploading = upload?.active ?? false;
  // The save is one JSON request without upload events, so the file size drives an estimate.
  const uploadWait = useWait({
    key: "dataset-upload",
    active: uploading,
    failed: upload?.failed,
    size: upload?.size,
  });
  const [selectedIds, setSelectedIds] = React.useState<Set<string>>(new Set());
  // Last-toggled dataset id — the shift-click range anchor, kept as an id (not
  // an index) so it survives the search filter reordering the visible list.
  const [anchorId, setAnchorId] = React.useState<string | null>(null);
  const [bulkOpen, setBulkOpen] = React.useState(false);
  const [bulkDeleting, setBulkDeleting] = React.useState(false);
  const [shareOpen, setShareOpen] = React.useState(false);
  const [renameOpen, setRenameOpen] = React.useState(false);
  const fileInputRef = React.useRef<HTMLInputElement>(null);
  const deepLinkedRef = React.useRef(false);

  // Drop selections that stopped resolving to an owned dataset (deleted in
  // another tab, or ownership changed), so the bar never counts ghosts.
  React.useEffect(() => {
    setSelectedIds((prev) => {
      const next = new Set(
        [...prev].filter((id) => datasets.some((d) => d.id === id && d.role === "owner")),
      );
      return next.size === prev.size ? prev : next;
    });
  }, [datasets]);

  const confirmBulkDelete = async () => {
    if (bulkDeleting) return;
    setBulkDeleting(true);
    try {
      const res = await bulkDeleteDatasets([...selectedIds]);
      if (res.deleted.length > 0) {
        toast.success(formatMsg("datasets.toast.bulk_deleted", { count: res.deleted.length }));
      }
      if (res.skipped.length > 0) {
        toast.warning(formatMsg("shared.selection.delete_skipped", { count: res.skipped.length }));
      }
      setBulkOpen(false);
      setSelectedIds(new Set());
      setAnchorId(null);
      refetch();
    } catch (err) {
      toast.error(userErrorMessage(err, msg("datasets.toast.delete_failed")));
    } finally {
      setBulkDeleting(false);
    }
  };

  // Honour ?open=<id> once the list has loaded: go to that dataset's page (the
  // navigable link from an optimization's source-dataset row). Guarded so it
  // fires a single time. When the id resolves to nothing — the source dataset
  // was deleted or unshared — say so rather than dead-ending silently.
  React.useEffect(() => {
    if (deepLinkedRef.current || loading || error) return;
    const openId = searchParams.get("open");
    if (!openId) return;
    deepLinkedRef.current = true;
    const match = datasets.find((d) => d.id === openId);
    if (match) openDataset(match, true);
    else toast.info(msg("datasets.open.not_found"));
  }, [datasets, loading, error, searchParams, openDataset]);

  // Per-dataset actions only make sense with exactly one selected, as in the
  // dashboard jobs bar; selection is owner-only, so every one of them applies.
  const soleSelected =
    selectedIds.size === 1 ? (datasets.find((d) => selectedIds.has(d.id)) ?? null) : null;

  const filtered = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return datasets;
    return datasets.filter((d) => d.name.toLowerCase().includes(q));
  }, [datasets, search]);

  // Same mechanism as the storage cleanup drawer: plain click toggles one row,
  // shift-click applies the clicked row's new state to the whole visible range
  // between it and the previous toggle. Shared-in rows inside a range are
  // skipped — only owned datasets can be bulk-deleted.
  const toggleSelected = React.useCallback(
    (id: string, shiftKey: boolean) => {
      const visible = filtered;
      setSelectedIds((prev) => {
        const next = new Set(prev);
        const willSelect = !prev.has(id);
        const index = visible.findIndex((d) => d.id === id);
        const anchor = anchorId === null ? -1 : visible.findIndex((d) => d.id === anchorId);
        if (shiftKey && anchor !== -1 && index !== -1) {
          const [lo, hi] = anchor < index ? [anchor, index] : [index, anchor];
          for (let i = lo; i <= hi; i++) {
            const row = visible[i];
            if (!row || row.role !== "owner") continue;
            if (willSelect) next.add(row.id);
            else next.delete(row.id);
          }
        } else if (willSelect) {
          next.add(id);
        } else {
          next.delete(id);
        }
        return next;
      });
      setAnchorId(id);
    },
    [filtered, anchorId],
  );

  const handleFiles = React.useCallback(
    async (files: FileList | null) => {
      const file = files?.[0];
      if (!file || uploading) return;
      setUpload({ size: file.size, active: true, failed: false });
      let failed = false;
      try {
        const parsed = await parseDatasetFile(file);
        const name = file.name.replace(/\.[^.]+$/, "") || file.name;
        const saved = await saveDataset({
          name,
          source: "upload",
          dataset: parsed.rows,
          column_schema: { column_order: parsed.columns },
        });
        track(TelemetryEvent.DatasetCreated, { source: "upload", rows: parsed.rows.length });
        toast.success(msg("datasets.toast.uploaded"));
        refetch();
        onOpen?.(saved.dataset);
      } catch (err) {
        failed = true;
        // The storage-budget 409 opens the shared quota modal centrally, so
        // suppress the redundant toast here (and at the other save producers).
        if (!isStorageQuotaError(err)) {
          toast.error(userErrorMessage(err, msg("datasets.toast.upload_failed")));
        }
      } finally {
        setUpload({ size: file.size, active: false, failed });
      }
    },
    [uploading, refetch, onOpen],
  );

  const datasetCount = loading || error ? null : datasets.length;
  React.useEffect(() => {
    if (datasetCount != null) rememberLayout(DATASETS_LAYOUT_KEY, datasetCount);
  }, [datasetCount]);

  // A refetch, for example after a delete, keeps the list on screen.
  const bones = loading && datasets.length === 0;
  const wait = useWait({ key: "datasets", active: bones, failed: error });
  const listRef = React.useRef<HTMLElement>(null);
  useListEntrance(listRef, bones);

  if (renderState && datasets.length === 0) {
    if (loading)
      return (
        <div className="relative flex flex-1 flex-col" aria-busy="true">
          {renderState({ kind: "loading" })}
          <WaitProgress wait={wait} label={msg("datasets.detail.loading")} floating />
        </div>
      );
    if (error) return renderState({ kind: "error", retry: refetch });
    return renderState({ kind: "empty" });
  }

  if (bones && !renderState) {
    return (
      <div className={cn("relative pb-16", className)} aria-busy="true">
        <DatasetsSkeleton />
        <WaitProgress wait={wait} label={msg("datasets.detail.loading")} floating />
      </div>
    );
  }

  return (
    <div className={cn("pb-16", className)}>
      <input
        ref={fileInputRef}
        type="file"
        accept={DATASET_UPLOAD_ACCEPT}
        className="hidden"
        onChange={(e) => {
          void handleFiles(e.target.files);
          e.target.value = "";
        }}
      />

      {datasets.length > 0 && compact ? (
        <div className="flex items-center gap-2">
          <SearchInput
            size="sm"
            onClear={() => setSearch("")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape" && search) setSearch("");
            }}
            placeholder={msg("datasets.search.placeholder")}
            aria-label={msg("datasets.search.placeholder")}
            className="flex-1"
          />
          <ImportFromMenu
            variant="ghost"
            onImported={handleImported}
            data-telemetry="datasets-connector-import"
          />
          <Button
            variant="ghost"
            size="icon-sm"
            className="text-muted-foreground hover:text-foreground"
            onClick={() => fileInputRef.current?.click()}
            disabled={uploading}
            aria-busy={uploading || undefined}
            aria-label={msg("datasets.upload")}
            data-telemetry="datasets-upload"
          >
            {uploading ? (
              <Spinner
                name="dataset-upload"
                idle={<UploadSimple aria-hidden className="group-hover/btn:-translate-y-0.5" />}
              />
            ) : (
              <UploadSimple aria-hidden className="group-hover/btn:-translate-y-0.5" />
            )}
          </Button>
        </div>
      ) : datasets.length > 0 ? (
        <div className={LIST_TOOLBAR_CLASS}>
          <SearchField
            value={search}
            onValueChange={setSearch}
            placeholder={msg("datasets.search.placeholder")}
            className={LIST_TOOLBAR_SEARCH_CLASS}
          />
          <div className={LIST_TOOLBAR_ACTIONS_CLASS}>
            <ImportFromMenu
              onImported={handleImported}
              data-telemetry="datasets-connector-import"
              className={LIST_TOOLBAR_BUTTON_CLASS}
            />
            <Button
              variant="ghost"
              size="icon"
              onClick={() => fileInputRef.current?.click()}
              disabled={uploading}
              aria-busy={uploading || undefined}
              aria-label={msg("datasets.upload")}
              data-telemetry="datasets-upload"
              className={LIST_TOOLBAR_BUTTON_CLASS}
            >
              {uploading ? (
                <Spinner
                  name="dataset-upload"
                  idle={<UploadSimple className="size-4 group-hover/btn:-translate-y-0.5" />}
                />
              ) : (
                <UploadSimple className="size-4 group-hover/btn:-translate-y-0.5" />
              )}
            </Button>
          </div>
        </div>
      ) : null}

      <div
        aria-busy={uploading}
        onDragOver={(e) => {
          e.preventDefault();
          if (!dragging) setDragging(true);
        }}
        onDragLeave={(e) => {
          e.preventDefault();
          if (e.currentTarget === e.target) setDragging(false);
        }}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          void handleFiles(e.dataTransfer.files);
        }}
        className={cn(
          "relative rounded-soft border border-dashed transition-colors duration-150",
          compact ? "mt-3" : "mt-5",
          dragging ? "border-primary-fill/50 bg-primary-fill/[0.03]" : "border-transparent",
        )}
      >
        {/* The list stays usable during an upload, so the line sits above it. */}
        <WaitProgress
          wait={uploadWait}
          label={msg("datasets.upload.progress")}
          className="mx-auto px-4 py-3"
        />
        {error ? (
          <EmptyState
            icon={Database}
            title={msg("datasets.error")}
            action={{ label: msg("datasets.retry"), onClick: refetch }}
          />
        ) : datasets.length === 0 ? (
          <EmptyState
            icon={Database}
            iconWrap="tile"
            title={msg("datasets.empty.title")}
            description={msg("datasets.empty.body")}
            action={
              uploading
                ? undefined
                : { label: msg("datasets.upload"), onClick: () => fileInputRef.current?.click() }
            }
          >
            {uploading && (
              <Button variant="outline" size="sm" disabled>
                <Spinner name="dataset-upload" idle={<UploadSimple aria-hidden />} />
                {msg("datasets.upload")}
              </Button>
            )}
            <ImportFromMenu
              variant="ghost"
              onImported={handleImported}
              data-telemetry="datasets-connector-import"
            />
          </EmptyState>
        ) : filtered.length === 0 ? (
          <EmptyState icon={MagnifyingGlass} title={msg("datasets.search.empty")} />
        ) : (
          <RowList
            as="div"
            ref={listRef}
            // The search filter hides rows at once; only a deleted row fades out.
            gone={(id) => !datasets.some((d) => d.id === id)}
            className={cn("flex flex-col", compact ? "gap-2" : "gap-2.5 p-0.5")}
          >
            {dragging && (
              <p key="drop" className="pointer-events-none py-2 text-center text-sm font-medium text-primary/70">
                {msg("datasets.upload.drop")}
              </p>
            )}
            {filtered.map((dataset) => (
              <RemovableRow as="div" key={dataset.id} rowId={dataset.id}>
                <DatasetCard
                  dataset={dataset}
                  onOpen={openDataset}
                  onChanged={refetch}
                  compact={compact}
                  selected={selectedIds.has(dataset.id)}
                  onToggleSelect={(shiftKey) => toggleSelected(dataset.id, shiftKey)}
                />
              </RemovableRow>
            ))}
          </RowList>
        )}
      </div>

      <SelectionBar
        count={selectedIds.size}
        onClear={() => {
          setSelectedIds(new Set());
          setAnchorId(null);
        }}
        onDelete={() => setBulkOpen(true)}
      >
        {soleSelected && (
          <>
            <SelectionAction
              label={msg("datasets.action.edit")}
              onClick={() => openDataset(soleSelected)}
            >
              <Table className="size-4" />
            </SelectionAction>
            {!isLocalMode() && (
              <SelectionAction label={msg("share.button")} onClick={() => setShareOpen(true)}>
                <ShareNetwork className="size-4" />
              </SelectionAction>
            )}
            <SelectionAction
              label={msg("datasets.action.rename")}
              onClick={() => setRenameOpen(true)}
            >
              <PencilSimple className="size-4" />
            </SelectionAction>
          </>
        )}
      </SelectionBar>

      {soleSelected && (
        <>
          <DatasetShareDialog
            key={soleSelected.id}
            datasetId={soleSelected.id}
            open={shareOpen}
            onOpenChange={setShareOpen}
            hideTrigger
          />
          <DatasetRenameDialog
            dataset={soleSelected}
            open={renameOpen}
            onOpenChange={setRenameOpen}
            onRenamed={refetch}
          />
        </>
      )}

      <ConfirmDialog
        open={bulkOpen}
        onOpenChange={setBulkOpen}
        variant="danger"
        title={msg("datasets.delete.selected_title")}
        description={formatMsg("datasets.delete.selected_body", { count: selectedIds.size })}
        cancelLabel={msg("datasets.delete.cancel")}
        confirmLabel={msg("datasets.delete.confirm")}
        onConfirm={confirmBulkDelete}
        pending={bulkDeleting}
      />
    </div>
  );
}
