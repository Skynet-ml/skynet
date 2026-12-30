"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import { RowsSkeleton, SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Skeleton } from "@/shared/ui/skeleton";
import { useStepSlide } from "@/shared/ui/use-step-slide";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { rememberLayout, useSkeletonRows } from "@/shared/lib/layout-hint";
import { Badge } from "@/shared/ui/primitives/badge";
import * as React from "react";
import HuggingFace from "@lobehub/icons/es/HuggingFace";
import { toast } from "react-toastify";
import {
  ArrowLeft,
  ArrowSquareOut,
  CaretRight,
  Check,
  DownloadSimple,
  Lock,
} from "@/shared/ui/icons";
import { Spinner } from "@/shared/ui/spinner";
import { Button } from "@/shared/ui/primitives/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/shared/ui/primitives/dialog";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import {
  getHuggingFaceSplits,
  importHuggingFaceDataset,
  previewHuggingFaceSplit,
  searchHuggingFaceDatasets,
  type DatasetSummary,
  type HubDataset,
  type HubPreview,
  type HubSplit,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { useSettingsActions } from "@/features/settings";
import { DatasetPreviewPanel } from "@/features/datasets";
import { useConnectors } from "../hooks/use-connectors";
import { BROWSE_CARET_CLASS, BROWSE_LIST_CLASS, BROWSE_ROW_CLASS } from "./browse-list";
import { ImportFailureNotice } from "./ConnectorImportDialog";
import { importFailure, type ImportFailure } from "./import-failure";
import { SearchInput } from "@/shared/ui/search-input";
import { TOUCH_FIELD } from "@/shared/ui/touch";

/** Props for {@link HuggingFaceImportDialog}. */
export interface HuggingFaceImportDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Called with the library record once the split has been saved (or deduplicated). */
  onImported?: (dataset: DatasetSummary) => void;
  /**
   * Choose the split instead of importing it: the dialog hands back the
   * ``repo_id/config/split`` ref and a name, and saves nothing to the library.
   */
  onPick?: (ref: string, name: string) => void;
}

const SEARCH_DEBOUNCE_MS = 300;

/** Turn a Hub repo id into a URL path, escaping each segment separately so the slash survives. */
function encodeRepoId(repoId: string) {
  return repoId.split("/").map(encodeURIComponent).join("/");
}

/** Compact "12.3k" style formatting for download counts. */
function formatCount(n: number) {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, "")}k`;
  return String(n);
}
/**
 * Two-step picker: search the Hugging Face Hub, then choose a split, glance at
 * the first rows, name it and import. Search works anonymously; the second
 * step uses the caller's linked account so gated and private datasets resolve
 * when they are entitled to them. Without a link, reaching for one of those
 * hands off to Settings → Connectors with Hugging Face's form open.
 */
export function HuggingFaceImportDialog({
  open,
  onOpenChange,
  onImported,
  onPick,
}: HuggingFaceImportDialogProps) {
  const { huggingFace, loading: connectorsLoading } = useConnectors(open);
  const settingsModal = useSettingsActions();

  const [query, setQuery] = React.useState("");
  const [results, setResults] = React.useState<HubDataset[]>([]);
  const [searching, setSearching] = React.useState(false);
  const [searchFailed, setSearchFailed] = React.useState(false);

  const [repoId, setRepoId] = React.useState<string | null>(null);
  const slide = useStepSlide(repoId === null ? 0 : 1, open);
  const [splits, setSplits] = React.useState<HubSplit[]>([]);
  const [splitsLoading, setSplitsLoading] = React.useState(false);
  const [splitKey, setSplitKey] = React.useState<string>("");
  const [preview, setPreview] = React.useState<HubPreview | null>(null);
  const [previewExpanded, setPreviewExpanded] = React.useState(false);
  const [name, setName] = React.useState("");
  // The split the user picked; null while the dialog shows its own first choice.
  const [pickedSplit, setPickedSplit] = React.useState<string | null>(null);
  const [importing, setImporting] = React.useState(false);
  // Kept from the start: the selection can change while the import runs.
  const [importSize, setImportSize] = React.useState<number | null>(null);
  // Only a finished import teaches the estimate; a failed or closed one does not.
  const [imported, setImported] = React.useState(false);
  // Counts the closes, so an import that ends after its dialog closed leaves the next one alone.
  const closes = React.useRef(0);
  // Tied to the repo and split that failed, so another choice clears it.
  const [failure, setFailure] = React.useState<(ImportFailure & { key: string }) | null>(null);
  const failureKey = `${repoId}/${splitKey}`;

  const connected = huggingFace?.connected ?? false;
  const trimmedQuery = query.trim();
  const looksLikeRepo = /^[\w.-]+\/[\w.-]+$/.test(trimmedQuery);
  const showOpenRepo = looksLikeRepo && !results.some((d) => d.id === trimmedQuery);

  React.useEffect(() => {
    if (!open) {
      setQuery("");
      setResults([]);
      setSearchFailed(false);
      setRepoId(null);
      setSplits([]);
      setSplitKey("");
      setPreview(null);
      setPreviewExpanded(false);
      setName("");
      setImporting(false);
      setFailure(null);
    }
    return () => {
      closes.current += 1;
    };
  }, [open]);

  React.useEffect(() => {
    if (!open || repoId) return;
    let cancelled = false;
    setSearching(true);
    setSearchFailed(false);
    const handle = window.setTimeout(() => {
      searchHuggingFaceDatasets(trimmedQuery)
        .then((res) => {
          if (cancelled) return;
          setResults(res.datasets);
          // The dialog opens with an empty search, so only that answer helps its skeleton.
          if (!trimmedQuery && res.datasets.length > 0) {
            rememberLayout("hf-search", res.datasets.length);
          }
        })
        .catch(() => {
          if (!cancelled) setSearchFailed(true);
        })
        .finally(() => {
          if (!cancelled) setSearching(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(handle);
    };
  }, [open, repoId, trimmedQuery]);

  const selectedSplit = React.useMemo(
    () => splits.find((s) => `${s.config}\u0000${s.split}` === splitKey) ?? null,
    [splits, splitKey],
  );
  const previewLoading = splitsLoading || (selectedSplit !== null && preview === null);
  const previewRows = React.useMemo(
    () =>
      previewLoading
        ? null
        : { columns: preview?.columns.map((c) => c.name) ?? [], rows: preview?.rows ?? [] },
    [preview, previewLoading],
  );

  const searchWait = useWait({
    key: "hf:search",
    subject: trimmedQuery,
    active: open && repoId === null && searching,
    failed: !open || repoId !== null || searchFailed,
    typicalMs: 1500,
  });
  const previewWait = useWait({
    // The first preview also waits for the list of splits, so another split's takes less time.
    key: pickedSplit === null ? "hf:preview" : "hf:preview:split",
    subject: pickedSplit ?? repoId,
    active: repoId !== null && previewLoading,
    failed: repoId === null || !preview?.columns.length,
    typicalMs: 3000,
  });
  const importWait = useWait({
    key: "hf:import",
    active: importing,
    failed: !imported,
    size: importSize,
    typicalMs: 10_000,
  });
  const boneRows = Math.min(useSkeletonRows("hf-search", 48, 8), 12);

  React.useEffect(() => {
    if (!repoId) return;
    let cancelled = false;
    setSplitsLoading(true);
    setSplits([]);
    setSplitKey("");
    setPickedSplit(null);
    setPreview(null);
    setPreviewExpanded(false);
    getHuggingFaceSplits(encodeRepoId(repoId))
      .then((res) => {
        if (cancelled) return;
        setSplits(res.splits);
        const preferred =
          res.splits.find((s) => s.split === "train") ??
          res.splits.find((s) => s.split === "test") ??
          res.splits[0];
        if (preferred) setSplitKey(`${preferred.config}\u0000${preferred.split}`);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        // The Hub answers "not found" for private and gated repos alike, so an
        // unlinked caller is sent to link an account rather than shown a dead end.
        if (!connectorsLoading && !connected) {
          openConnectors();
          return;
        }
        toast.error(userErrorMessage(err, msg("hf_import.splits_error")));
        setRepoId(null);
      })
      .finally(() => {
        if (!cancelled) setSplitsLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // Link state is read at failure time; it must not refetch the splits.
  }, [repoId]);

  React.useEffect(() => {
    if (!repoId || !selectedSplit) return;
    let cancelled = false;
    setPreview(null);
    setName(`${repoId} · ${selectedSplit.split}`);
    previewHuggingFaceSplit(encodeRepoId(repoId), selectedSplit.config, selectedSplit.split)
      .then((res) => {
        if (!cancelled) setPreview(res);
      })
      .catch(() => {
        if (!cancelled) setPreview({ columns: [], rows: [], num_rows_total: null });
      });
    return () => {
      cancelled = true;
    };
  }, [repoId, selectedSplit]);

  const handleImport = async () => {
    if (!repoId || !selectedSplit || importing) return;
    if (onPick) {
      onPick(`${repoId}/${selectedSplit.config}/${selectedSplit.split}`, name.trim() || repoId);
      onOpenChange(false);
      return;
    }
    const opened = closes.current;
    setImporting(true);
    setImportSize(selectedSplit.num_bytes ?? null);
    setImported(false);
    setFailure(null);
    try {
      const res = await importHuggingFaceDataset({
        repo_id: repoId,
        config: selectedSplit.config,
        split: selectedSplit.split,
        name: name.trim() || undefined,
      });
      toast.success(
        res.deduplicated ? msg("hf_import.toast.deduplicated") : msg("hf_import.toast.imported"),
      );
      onImported?.(res.dataset);
      if (opened !== closes.current) return;
      setImported(true);
      onOpenChange(false);
    } catch (err) {
      const shown = importFailure(err, msg("hf_import.toast.failed"));
      if (!shown) return;
      if (opened === closes.current) setFailure({ ...shown, key: failureKey });
      else toast.error(shown.message);
    } finally {
      if (opened === closes.current) setImporting(false);
    }
  };

  function openConnectors() {
    onOpenChange(false);
    settingsModal.openTo("connectors", "huggingface");
  }

  const pickRepo = (dataset: HubDataset) => {
    if (dataset.gated && !connectorsLoading && !connected) openConnectors();
    else setRepoId(dataset.id);
  };

  const rowTotal = selectedSplit?.num_rows ?? preview?.num_rows_total ?? null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          "flex flex-col gap-0 overflow-hidden p-0 [--dialog-close-y:1.967rem] transition-[max-width,width] duration-200 ease-out motion-reduce:transition-none",
          // Same footprint as the dataset detail dialog so the two read as one family.
          previewExpanded
            ? "max-h-[85dvh] w-[96vw] max-w-[96vw] sm:max-w-[96vw]"
            : "max-h-[85dvh] w-[min(72rem,94vw)] max-w-[min(72rem,94vw)] sm:max-w-[min(72rem,94vw)]",
        )}
      >
        <DialogHeader className="shrink-0 px-5 pt-5">
          <div className="flex items-center gap-2.5">
            <HuggingFace.Avatar size={28} style={{ borderRadius: 0 }} />
            <div className="min-w-0">
              <DialogTitle className="text-base">
                {msg(onPick ? "hf_import.pick_title" : "hf_import.title")}
              </DialogTitle>
              <DialogDescription className="mt-0.5 text-xs">
                {msg(onPick ? "hf_import.pick_subtitle" : "hf_import.subtitle")}
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>

        {repoId === null ? (
          <div key="list" className={cn("flex min-h-0 flex-1 flex-col px-5 pb-5 pt-4", slide)}>
            <SearchInput
              onClear={() => setQuery("")}
              dir="ltr"
              autoFocus
              placeholder={msg("hf_import.search_placeholder")}
              aria-label={msg("hf_import.search_placeholder")}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && looksLikeRepo) setRepoId(trimmedQuery);
              }}
              busy={searching}
            />

            <div className="relative mt-3 flex min-h-0 flex-col">
              <WaitProgress floating wait={searchWait} label={msg("share.loading")} />
              <div className="max-h-[min(36rem,60vh)] min-h-0 overflow-y-auto">
                {searchFailed ? (
                  <p className="px-1 py-6 text-center text-sm text-muted-foreground">
                    {msg("hf_import.search_error")}
                  </p>
                ) : !searching && results.length === 0 && !showOpenRepo ? (
                  <EmptyState variant="list" title={msg("hf_import.search_empty")} />
                ) : results.length > 0 || showOpenRepo ? (
                  <ul
                    aria-busy={searching}
                    className={cn(
                      BROWSE_LIST_CLASS,
                      "transition-opacity duration-150 motion-reduce:transition-none",
                      // The rows answer the last search until the new ones come.
                      searching && results.length > 0 && "opacity-60",
                    )}
                  >
                    {showOpenRepo && (
                      <li>
                        <button
                          type="button"
                          onClick={() => setRepoId(trimmedQuery)}
                          className={BROWSE_ROW_CLASS}
                        >
                          <span
                            dir="ltr"
                            className="min-w-0 flex-1 truncate text-sm font-medium text-primary"
                          >
                            {formatMsg("hf_import.open_repo", { repo: trimmedQuery })}
                          </span>
                          <CaretRight className={BROWSE_CARET_CLASS} aria-hidden="true" />
                        </button>
                      </li>
                    )}
                    {results.map((d) => {
                      const slash = d.id.indexOf("/");
                      const owner = slash > 0 ? d.id.slice(0, slash + 1) : "";
                      const repoName = d.id.slice(owner.length);
                      return (
                        <li key={d.id}>
                          <button
                            type="button"
                            onClick={() => pickRepo(d)}
                            className={BROWSE_ROW_CLASS}
                          >
                            <span
                              dir="ltr"
                              className="flex min-w-0 flex-1 items-center gap-2 text-sm"
                            >
                              <span className="truncate">
                                <span className="text-muted-foreground">{owner}</span>
                                <span className="font-medium text-foreground">{repoName}</span>
                              </span>
                              {d.gated && (
                                <Badge variant="tint" size="sm">
                                  <Lock aria-hidden="true" />
                                  {msg("hf_import.gated")}
                                </Badge>
                              )}
                              {d.private && (
                                <Badge variant="secondary" size="sm">
                                  <Lock aria-hidden="true" />
                                  {msg("hf_import.private")}
                                </Badge>
                              )}
                            </span>
                            <span className="inline-flex shrink-0 items-center gap-1 text-xs text-muted-foreground tabular-nums">
                              <DownloadSimple className="size-3.5" aria-hidden="true" />
                              {formatMsg("hf_import.downloads", {
                                count: formatCount(d.downloads),
                              })}
                            </span>
                            <CaretRight className={BROWSE_CARET_CLASS} aria-hidden="true" />
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <RowsSkeleton
                    rows={boneRows}
                    className={BROWSE_LIST_CLASS}
                    rowClassName="min-h-[48px] px-3.5 py-2.5"
                    end={64}
                  />
                )}
              </div>
            </div>
          </div>
        ) : (
          <div key="preview" className={cn("flex min-h-0 flex-1 flex-col", slide)}>
            <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-5 pb-4 pt-4">
              <div className="flex items-center gap-2">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  onClick={() => setRepoId(null)}
                  aria-label={msg("hf_import.back")}
                  className="shrink-0"
                >
                  <ArrowLeft className="size-4 rtl:rotate-180" />
                </Button>
                <span
                  dir="ltr"
                  className="min-w-0 flex-1 truncate text-start text-sm font-medium text-foreground"
                >
                  {repoId}
                </span>
                <Button
                  asChild
                  variant="ghost"
                  size="icon-sm"
                  aria-label={msg("hf_import.view_on_hub")}
                  className="shrink-0 text-muted-foreground hover:text-foreground"
                >
                  <a
                    href={`https://huggingface.co/datasets/${repoId}`}
                    target="_blank"
                    rel="noreferrer noopener"
                  >
                    <ArrowSquareOut className="size-4 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" />
                  </a>
                </Button>
              </div>

              {splitsLoading ? (
                <SkeletonStatus>
                  <div className="grid gap-3">
                    {(onPick
                      ? ["hf_import.split_label" as const]
                      : ["hf_import.split_label" as const, "hf_import.name_label" as const]
                    ).map((label) => (
                      <div key={label} className="flex flex-col gap-1.5">
                        <Label className="text-xs">{msg(label)}</Label>
                        <div className={TOUCH_FIELD}>
                          <Skeleton
                            height="100%"
                            borderRadius={0}
                            containerClassName="block h-full leading-none"
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                </SkeletonStatus>
              ) : (
                <div className="grid gap-3">
                  <div className="flex flex-col gap-1.5">
                    <Label htmlFor="hf-split" className="text-xs">
                      {msg("hf_import.split_label")}
                    </Label>
                    <Select
                      value={splitKey}
                      onValueChange={(key) => {
                        setSplitKey(key);
                        setPickedSplit(key);
                      }}
                    >
                      <SelectTrigger id="hf-split" dir="ltr" className={cn(TOUCH_FIELD, "w-full")}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {splits.map((s) => (
                          <SelectItem
                            key={`${s.config}\u0000${s.split}`}
                            value={`${s.config}\u0000${s.split}`}
                          >
                            <span dir="ltr" className="flex items-center gap-2">
                              {formatMsg("hf_import.split_option", {
                                config: s.config,
                                split: s.split,
                              })}
                              {s.num_rows != null && (
                                <span className="text-[0.6875rem] text-muted-foreground tabular-nums">
                                  {formatMsg("hf_import.rows_total", {
                                    count: s.num_rows.toLocaleString(),
                                  })}
                                </span>
                              )}
                            </span>
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>
                  {!onPick && (
                    <div className="flex flex-col gap-1.5">
                      <Label htmlFor="hf-name" className="text-xs">
                        {msg("hf_import.name_label")}
                      </Label>
                      <Input
                        id="hf-name"
                        dir="ltr"
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        className={TOUCH_FIELD}
                      />
                    </div>
                  )}
                </div>
              )}

              <div className="relative flex flex-col gap-1.5">
                <WaitProgress
                  floating
                  wait={importing ? importWait : previewWait}
                  label={msg(importing ? "hf_import.importing" : "share.loading")}
                />
                <div className="flex min-h-4 items-center justify-between gap-2">
                  <span className="min-w-0 truncate text-xs font-medium text-foreground">
                    {previewRows?.rows.length ? msg("datasets.detail.row_reader.hint") : null}
                  </span>
                  {rowTotal != null && (
                    <span className="shrink-0 whitespace-nowrap text-[0.6875rem] text-muted-foreground tabular-nums">
                      {formatMsg("hf_import.rows_total", { count: rowTotal.toLocaleString() })}
                    </span>
                  )}
                </div>
                <DatasetPreviewPanel
                  rows={previewRows}
                  emptyTitle={msg("hf_import.preview_empty")}
                  expanded={previewExpanded}
                  onExpandedChange={setPreviewExpanded}
                  className="h-80"
                  expandedClassName="h-80"
                />
              </div>
            </div>

            {!splitsLoading && failure && failure.key === failureKey && (
              <ImportFailureNotice failure={failure} onReconnect={openConnectors} />
            )}
            <DialogFooter className="mx-0 mt-0 mb-0 shrink-0 px-5">
              <Button variant="outline" onClick={() => onOpenChange(false)}>
                {msg("hf_import.cancel")}
              </Button>
              <Button onClick={handleImport} disabled={!selectedSplit || importing}>
                {importing ? (
                  <Spinner name="hugging-face-import" idle={onPick ? <Check className="size-4" /> : <DownloadSimple className="size-4" />} />
                ) : onPick ? (
                  <Check className="size-4" />
                ) : (
                  <DownloadSimple className="size-4" />
                )}
                {importing
                  ? msg("hf_import.importing")
                  : msg(onPick ? "connector_import.use_source" : "hf_import.import")}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
