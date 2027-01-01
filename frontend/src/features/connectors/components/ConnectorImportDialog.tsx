"use client";

import { EmptyState } from "@/shared/ui/empty-state";
import { RowsSkeleton } from "@/shared/ui/rows-skeleton";
import { Bone, IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { useStepSlide } from "@/shared/ui/use-step-slide";
import { WaitProgress } from "@/shared/ui/wait-progress";
import { useWait } from "@/shared/hooks/use-wait";
import { rememberLayout, useSkeletonRows } from "@/shared/lib/layout-hint";
import * as React from "react";
import { toast } from "react-toastify";
import {
  ArrowLeft,
  ArrowSquareOut,
  CaretRight,
  Check,
  DotsThree,
  DownloadSimple,
  FileText,
  Folder,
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
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/shared/ui/primitives/dropdown-menu";
import { Input } from "@/shared/ui/primitives/input";
import { Label } from "@/shared/ui/primitives/label";
import {
  browseConnector,
  getConnectors,
  importConnectorRef,
  previewConnectorRef,
  type ConnectorEntry,
  type ConnectorProvider,
  type DatasetSummary,
  type HubPreview,
} from "@/shared/lib/api";
import { formatMsg, msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { cn } from "@/shared/lib/utils";
import { importFailure, type ImportFailure } from "./import-failure";
import { useSettingsActions } from "@/features/settings";
import { DatasetPreviewPanel } from "@/features/datasets";
import { BROWSE_CARET_CLASS, BROWSE_LIST_CLASS, BROWSE_ROW_CLASS } from "./browse-list";
import { providerMeta } from "./providers";
import { ReconnectIcon } from "@/shared/ui/reconnect-icon";
import { SearchInput } from "@/shared/ui/search-input";
import { TOUCH_FIELD } from "@/shared/ui/touch";
import { TooltipButton } from "@/shared/ui/tooltip-button";

/** Props for {@link ConnectorImportDialog}. */
export interface ConnectorImportDialogProps {
  provider: ConnectorProvider;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Called with the library record once the file has been saved (or deduplicated). */
  onImported?: (dataset: DatasetSummary) => void;
  /**
   * Choose the file instead of importing it: the dialog hands back its ref
   * and name, and saves nothing to the library.
   */
  onPick?: (ref: string, name: string) => void;
}

const SEARCH_DEBOUNCE_MS = 300;
/** A listing seen this recently is shown as is, without asking the server again. */
const LISTING_FRESH_MS = 30_000;
/** Hover this long on a folder before its listing is fetched ahead of the click. */
const PREFETCH_DELAY_MS = 120;

// Deeper paths keep the root and the last two folders visible and fold the
// middle into a menu, so the trail stays on one line.
const MAX_VISIBLE_CRUMBS = 3;
const CRUMB_CLASS =
  "max-w-[12rem] cursor-pointer truncate rounded-md px-1.5 py-1 hover:bg-accent hover:text-foreground";
const CURRENT_CRUMB_CLASS = "cursor-default font-medium text-foreground hover:bg-transparent";

type Listing = Awaited<ReturnType<typeof browseConnector>>;

interface CachedListing {
  listing: Listing;
  at: number;
}

/** Cache key for one listing: a provider's folder plus the root search it was asked with. */
function listingKey(provider: ConnectorProvider, location: string, search: string): string {
  return [provider, location, search].join("\u0000");
}

interface Crumb {
  ref: string;
  name: string;
}

/** "1.2 MB" style formatting for object sizes. */
function formatBytes(n: number) {
  if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(1)} GB`;
  if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

/** Secondary text of a listing row: the size of a file, or the date it changed. */
function entryDetail(entry: ConnectorEntry) {
  if (entry.kind === "file" && entry.size != null) return formatBytes(entry.size);
  if (entry.modified) {
    const date = new Date(entry.modified);
    if (!Number.isNaN(date.getTime())) return date.toLocaleDateString();
  }
  return null;
}

/**
 * The import error, in line above the dialog's buttons, with "Reconnect" when
 * the connector's link expired.
 *
 * Args:
 *   failure: The failure to show.
 *   onReconnect: Opens the connector's settings.
 */
export function ImportFailureNotice({
  failure,
  onReconnect,
}: {
  failure: ImportFailure;
  onReconnect: () => void;
}) {
  return (
    <div
      role="alert"
      className="mx-5 flex items-center gap-3 rounded-md border border-destructive/40 bg-destructive/5 px-3 py-2 text-sm text-destructive"
    >
      <span className="min-w-0 flex-1">{failure.message}</span>
      {failure.reconnect && (
        <Button size="sm" variant="outline" onClick={onReconnect}>
          <ReconnectIcon />
          {msg("connector_import.reconnect")}
        </Button>
      )}
    </div>
  );
}

/**
 * Two-step picker for the browse-style connectors: walk the account's
 * buckets, repositories or spreadsheets down to one file, then glance at its
 * first rows, name it and import it. Everything goes through the caller's
 * linked account, so when none is linked the dialog hands off to Settings →
 * Connectors with this provider's form open.
 */
export function ConnectorImportDialog({
  provider,
  open,
  onOpenChange,
  onImported,
  onPick,
}: ConnectorImportDialogProps) {
  const meta = providerMeta(provider);
  const { openTo } = useSettingsActions();
  // Checked fresh on every open (null until then), so a link made in Settings
  // since the last open is seen and a stale "unlinked" never bounces the user.
  const [connected, setConnected] = React.useState<boolean | null>(null);

  React.useEffect(() => {
    if (!open) {
      setConnected(null);
      return;
    }
    let cancelled = false;
    getConnectors()
      .then((res) => {
        if (cancelled) return;
        const status = res.connectors.find((c) => c.provider === provider);
        if (status?.connected) {
          setConnected(true);
        } else {
          // Nothing to browse without a link: go straight to its connect form.
          onOpenChange(false);
          openTo("connectors", provider);
        }
      })
      .catch(() => {
        // Let the browse call try and surface its own error.
        if (!cancelled) setConnected(true);
      });
    return () => {
      cancelled = true;
    };
    // onOpenChange is often an inline arrow; re-checking on each parent render would refetch.
  }, [open, provider, openTo]);

  const [path, setPath] = React.useState<Crumb[]>([]);
  const [entries, setEntries] = React.useState<ConnectorEntry[]>([]);
  const [locationUrl, setLocationUrl] = React.useState<string | null>(null);
  // True until the first listing: the list is not empty before the browse starts.
  const [browsing, setBrowsing] = React.useState(true);
  const [browseFailed, setBrowseFailed] = React.useState(false);
  // When the listing's request left, if a hover sent it before the folder opened.
  const [browseStartedAt, setBrowseStartedAt] = React.useState<number | null>(null);
  const [query, setQuery] = React.useState("");
  const [attempt, setAttempt] = React.useState(0);

  const [selected, setSelected] = React.useState<ConnectorEntry | null>(null);
  const slide = useStepSlide(selected === null ? 0 : 1, open);
  const [preview, setPreview] = React.useState<HubPreview | null>(null);
  const [previewLoading, setPreviewLoading] = React.useState(false);
  const [previewExpanded, setPreviewExpanded] = React.useState(false);
  const previewRows = React.useMemo(
    () =>
      previewLoading
        ? null
        : { columns: preview?.columns.map((c) => c.name) ?? [], rows: preview?.rows ?? [] },
    [preview, previewLoading],
  );
  const [name, setName] = React.useState("");
  const [importing, setImporting] = React.useState(false);
  // Kept from the start: the selection can change while the import runs.
  const [importSize, setImportSize] = React.useState<number | null>(null);
  // Only a finished import teaches the estimate; a failed or closed one does not.
  const [imported, setImported] = React.useState(false);
  // Counts the closes, so an import that ends after its dialog closed leaves the next one alone.
  const closes = React.useRef(0);
  // Tied to the entry that failed, so picking another entry clears it.
  const [failure, setFailure] = React.useState<(ImportFailure & { ref: string }) | null>(null);

  const location = path.at(-1)?.ref ?? "";
  const trimmedQuery = query.trim();
  // Only the root listing is searched server-side; inside a folder the
  // listing is small enough to filter locally, so the query is not resent.
  const serverQuery = location ? "" : trimmedQuery;

  const browseWait = useWait({
    key: `connector:browse:${provider}`,
    subject: `${location}\n${serverQuery}`,
    startedAt: browseStartedAt,
    active: open && selected === null && (!connected || browsing),
    failed: !open || selected !== null || browseFailed,
    typicalMs: 2000,
  });
  const previewWait = useWait({
    key: `connector:preview:${provider}`,
    subject: selected?.ref,
    active: selected !== null && previewLoading,
    failed: selected === null || !preview?.columns.length,
    typicalMs: 3000,
  });
  const importWait = useWait({
    key: `connector:import:${provider}`,
    active: importing,
    failed: !imported,
    size: importSize,
    typicalMs: 10_000,
  });

  // Listings are kept for the life of the dialog so going back, or into a
  // folder already hovered, shows its contents without waiting on the server.
  const listings = React.useRef(new Map<string, CachedListing>());
  const inflight = React.useRef(new Map<string, { request: Promise<Listing>; at: number }>());
  const prefetchTimer = React.useRef<number | undefined>(undefined);

  const loadListing = React.useCallback(
    (at: string, search: string): Promise<Listing> => {
      const key = listingKey(provider, at, search);
      const pending = inflight.current.get(key);
      if (pending) return pending.request;
      const request = browseConnector(provider, at, search)
        .then((listing) => {
          listings.current.set(key, { listing, at: Date.now() });
          return listing;
        })
        .finally(() => inflight.current.delete(key));
      inflight.current.set(key, { request, at: Date.now() });
      return request;
    },
    [provider],
  );

  const prefetchFolder = (entry: ConnectorEntry) => {
    if (entry.kind !== "folder" || listings.current.has(listingKey(provider, entry.ref, "")))
      return;
    window.clearTimeout(prefetchTimer.current);
    prefetchTimer.current = window.setTimeout(() => {
      // A failed prefetch is retried, visibly, when the folder is opened.
      loadListing(entry.ref, "").catch(() => undefined);
    }, PREFETCH_DELAY_MS);
  };

  const cancelPrefetch = () => window.clearTimeout(prefetchTimer.current);

  /** Show a folder's cached listing at once; clear the list when there is none. */
  const showCached = (at: string) => {
    const cached = listings.current.get(listingKey(provider, at, ""));
    setEntries(cached?.listing.entries ?? []);
    setLocationUrl(cached?.listing.location_url ?? null);
  };

  React.useEffect(() => {
    listings.current.clear();
    inflight.current.clear();
  }, [open, provider]);

  React.useEffect(() => () => window.clearTimeout(prefetchTimer.current), []);

  React.useEffect(() => {
    if (!open) {
      setPath([]);
      setEntries([]);
      setLocationUrl(null);
      setBrowsing(true);
      setBrowseFailed(false);
      setQuery("");
      setSelected(null);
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
    if (!open || !connected || selected) return;
    let cancelled = false;
    const listing = listingKey(provider, location, serverQuery);
    const cached = listings.current.get(listing);
    setBrowseFailed(false);
    if (cached) {
      setEntries(cached.listing.entries);
      setLocationUrl(cached.listing.location_url ?? null);
      setBrowsing(false);
      if (attempt === 0 && Date.now() - cached.at < LISTING_FRESH_MS) return;
    } else {
      setBrowsing(true);
      setBrowseStartedAt(inflight.current.get(listing)?.at ?? null);
    }
    const delay = location || cached ? 0 : SEARCH_DEBOUNCE_MS;
    const handle = window.setTimeout(() => {
      loadListing(location, serverQuery)
        .then((res) => {
          if (cancelled) return;
          setEntries(res.entries);
          setLocationUrl(res.location_url ?? null);
          // The dialog opens on the root with no search, so only that answer helps its skeleton.
          if (!location && !serverQuery && res.entries.length > 0) {
            rememberLayout(`connector-browse:${provider}`, res.entries.length);
          }
        })
        .catch(() => {
          // A stale listing on screen beats an error for a background refresh.
          if (!cancelled && !cached) setBrowseFailed(true);
        })
        .finally(() => {
          if (!cancelled) setBrowsing(false);
        });
    }, delay);
    return () => {
      cancelled = true;
      window.clearTimeout(handle);
    };
  }, [open, connected, selected, provider, location, serverQuery, attempt, loadListing]);

  React.useEffect(() => {
    if (!selected) return;
    let cancelled = false;
    setPreviewLoading(true);
    setPreview(null);
    setPreviewExpanded(false);
    setName(selected.name);
    previewConnectorRef(provider, selected.ref)
      .then((res) => {
        if (!cancelled) setPreview(res);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        toast.error(userErrorMessage(err, msg("connector_import.browse_error")));
        setPreview({ columns: [], rows: [], num_rows_total: null });
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [provider, selected]);

  const boneRows = Math.min(useSkeletonRows(`connector-browse:${provider}`, 48, 6), 8);
  const listBones = (
    <RowsSkeleton
      rows={boneRows}
      className={BROWSE_LIST_CLASS}
      rowClassName="min-h-[48px] px-3.5 py-2.5"
      icon={16}
      end={48}
    />
  );

  const visibleEntries = React.useMemo(() => {
    const needle = trimmedQuery.toLowerCase();
    const matches =
      needle && location ? entries.filter((e) => e.name.toLowerCase().includes(needle)) : entries;
    // Folders first, keeping the provider's own order within each group.
    return [...matches].sort((a, b) => Number(b.kind === "folder") - Number(a.kind === "folder"));
  }, [entries, location, trimmedQuery]);

  const openEntry = (entry: ConnectorEntry) => {
    if (entry.kind === "folder") {
      cancelPrefetch();
      setPath((prev) => [...prev, { ref: entry.ref, name: entry.name }]);
      setQuery("");
      showCached(entry.ref);
    } else {
      setSelected(entry);
    }
  };

  const jumpTo = (index: number) => {
    setPath((prev) => prev.slice(0, index));
    setQuery("");
    showCached(path[index - 1]?.ref ?? "");
  };

  const goUp = () => {
    if (path.length > 0) jumpTo(path.length - 1);
  };

  const collapsed = path.length > MAX_VISIBLE_CRUMBS;
  const hiddenCrumbs = collapsed ? path.slice(0, -2) : [];
  const shownCrumbs = collapsed ? path.slice(-2) : path;
  const shownOffset = path.length - shownCrumbs.length;

  const handleImport = async () => {
    if (!selected || importing) return;
    if (onPick) {
      onPick(selected.ref, selected.name);
      onOpenChange(false);
      return;
    }
    const opened = closes.current;
    setImporting(true);
    setImportSize(selected.size ?? null);
    setImported(false);
    setFailure(null);
    try {
      const res = await importConnectorRef(provider, selected.ref, name.trim() || undefined);
      toast.success(
        res.deduplicated
          ? msg("connector_import.toast.deduplicated")
          : msg("connector_import.toast.imported"),
      );
      onImported?.(res.dataset);
      if (opened !== closes.current) return;
      setImported(true);
      onOpenChange(false);
    } catch (err) {
      const shown = importFailure(err, msg("connector_import.toast.failed"));
      if (!shown) return;
      if (opened === closes.current) setFailure({ ...shown, ref: selected.ref });
      else toast.error(shown.message);
    } finally {
      if (opened === closes.current) setImporting(false);
    }
  };

  const rowTotal = preview?.num_rows_total ?? null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          "flex flex-col gap-0 overflow-hidden p-0 [--dialog-close-y:1.967rem] transition-[max-width,width] duration-200 ease-out motion-reduce:transition-none",
          previewExpanded
            ? "max-h-[85dvh] w-[96vw] max-w-[96vw] sm:max-w-[96vw]"
            : "max-h-[85dvh] w-[min(72rem,94vw)] max-w-[min(72rem,94vw)] sm:max-w-[min(72rem,94vw)]",
        )}
      >
        <DialogHeader className="shrink-0 px-5 pt-5">
          <div className="flex items-center gap-2.5">
            <meta.Avatar size={28} />
            <div className="min-w-0">
              <DialogTitle className="text-base">
                {formatMsg(onPick ? "connector_import.pick_title" : "connector_import.title", {
                  provider: meta.name,
                })}
              </DialogTitle>
              <DialogDescription className="mt-0.5 text-xs">
                {msg(onPick ? "connector_import.pick_subtitle" : "connector_import.subtitle")}
              </DialogDescription>
            </div>
          </div>
        </DialogHeader>

        {!connected ? (
          <div className="flex min-h-0 flex-1 flex-col px-5 pb-5 pt-4">
            <div className="mb-3 flex items-center gap-1.5 text-xs" aria-hidden="true">
              <IconButtonBone />
              <Skeleton width={110} containerClassName="ps-1.5 leading-none" />
            </div>
            <Bone className={cn(TOUCH_FIELD, "rounded-none")} />
            <div className="relative mt-3 flex min-h-0 flex-col">
              <WaitProgress floating wait={browseWait} label={msg("share.loading")} />
              <div className="max-h-[min(24rem,55vh)] overflow-hidden">{listBones}</div>
            </div>
          </div>
        ) : selected === null ? (
          <div key="list" className={cn("flex min-h-0 flex-1 flex-col px-5 pb-5 pt-4", slide)}>
            <div className="mb-3 flex min-w-0 items-center gap-1.5">
              <Button
                variant="ghost"
                size="icon-sm"
                onClick={goUp}
                disabled={path.length === 0}
                aria-label={msg("connector_import.up")}
                className="shrink-0 text-muted-foreground hover:text-foreground"
              >
                <ArrowLeft className="size-4 rtl:-scale-x-100" />
              </Button>
              <nav
                aria-label={msg("connector_import.breadcrumb")}
                className="flex min-w-0 flex-1 items-center gap-0.5 overflow-hidden text-xs text-muted-foreground"
              >
                <button
                  type="button"
                  onClick={() => jumpTo(0)}
                  disabled={path.length === 0}
                  aria-current={path.length === 0 ? "location" : undefined}
                  className={cn(CRUMB_CLASS, "shrink-0", path.length === 0 && CURRENT_CRUMB_CLASS)}
                >
                  {meta.name}
                </button>
                {collapsed && (
                  <>
                    <CaretRight className="size-3 shrink-0 rtl:-scale-x-100" />
                    <DropdownMenu>
                      <TooltipButton tooltip={msg("connector_import.more_folders")}>
                        <DropdownMenuTrigger asChild>
                          <button
                            type="button"
                            aria-label={msg("connector_import.more_folders")}
                            className="group/btn [&_svg]:transition-[translate,rotate,scale] [&_svg]:duration-200 [&_svg]:ease-out motion-reduce:[&_svg]:transition-none motion-safe:enabled:hover:[&_svg:not([class*='group-hover/btn']):not([class*='scale-x'])]:scale-110 inline-flex size-6 shrink-0 cursor-pointer items-center justify-center rounded-soft transition-colors duration-150 ease-out hover:bg-accent hover:text-foreground motion-reduce:transition-none"
                          >
                            <DotsThree className="size-4" />
                          </button>
                        </DropdownMenuTrigger>
                      </TooltipButton>
                      <DropdownMenuContent align="start" className="max-w-[18rem]">
                        {hiddenCrumbs.map((crumb, index) => (
                          <DropdownMenuItem
                            key={crumb.ref}
                            onSelect={() => jumpTo(index + 1)}
                            className="gap-2"
                          >
                            <Folder className="size-4 shrink-0 text-muted-foreground" />
                            <span dir="ltr" className="truncate">
                              {crumb.name}
                            </span>
                          </DropdownMenuItem>
                        ))}
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </>
                )}
                {shownCrumbs.map((crumb, index) => {
                  const depth = shownOffset + index + 1;
                  const last = depth === path.length;
                  return (
                    <React.Fragment key={crumb.ref}>
                      <CaretRight className="size-3 shrink-0 rtl:-scale-x-100" />
                      <button
                        type="button"
                        dir="ltr"
                        onClick={() => jumpTo(depth)}
                        disabled={last}
                        aria-current={last ? "location" : undefined}
                        title={crumb.name}
                        className={cn(CRUMB_CLASS, "min-w-0", last && CURRENT_CRUMB_CLASS)}
                      >
                        {crumb.name}
                      </button>
                    </React.Fragment>
                  );
                })}
              </nav>
              {locationUrl && (
                <Button
                  asChild
                  variant="ghost"
                  size="icon-sm"
                  aria-label={formatMsg("connector_import.open_location", {
                    provider: meta.name,
                  })}
                  className="shrink-0 text-muted-foreground hover:text-foreground"
                >
                  <a href={locationUrl} target="_blank" rel="noopener noreferrer">
                    <ArrowSquareOut className="size-4 rtl:-scale-x-100 group-hover/btn:translate-x-0.5 group-hover/btn:-translate-y-0.5 rtl:group-hover/btn:-translate-x-0.5" />
                  </a>
                </Button>
              )}
            </div>

            <SearchInput
              onClear={() => setQuery("")}
              dir="ltr"
              autoFocus
              placeholder={msg("connector_import.search_placeholder")}
              aria-label={msg("connector_import.search_placeholder")}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                // Backspace on an empty filter steps up a folder, like a file manager.
                if (e.key === "Backspace" && query === "" && path.length > 0) {
                  e.preventDefault();
                  goUp();
                }
              }}
              busy={browsing}
            />

            <div className="relative mt-3 flex min-h-0 flex-col">
              <WaitProgress floating wait={browseWait} label={msg("share.loading")} />
              <div className="max-h-[min(24rem,55vh)] min-h-0 overflow-y-auto">
                {browseFailed ? (
                  <div className="flex flex-col items-center gap-2 px-1 py-6 text-center text-sm text-muted-foreground">
                    {msg("connector_import.browse_error")}
                    <Button variant="outline" size="sm" onClick={() => setAttempt((n) => n + 1)}>
                      {msg("connectors.retry")}
                    </Button>
                  </div>
                ) : !browsing && visibleEntries.length === 0 ? (
                  <EmptyState variant="list" title={msg("connector_import.empty")} />
                ) : visibleEntries.length > 0 ? (
                  <ul
                    aria-busy={browsing}
                    className={cn(
                      BROWSE_LIST_CLASS,
                      "transition-opacity duration-150 motion-reduce:transition-none",
                      // The rows answer the last search until the new ones come.
                      browsing && "opacity-60",
                    )}
                  >
                    {visibleEntries.map((entry) => {
                      const detail = entryDetail(entry);
                      const EntryIcon = entry.kind === "folder" ? Folder : FileText;
                      return (
                        <li key={entry.ref}>
                          <button
                            type="button"
                            onClick={() => openEntry(entry)}
                            onPointerEnter={() => prefetchFolder(entry)}
                            onPointerLeave={cancelPrefetch}
                            onFocus={() => prefetchFolder(entry)}
                            className={BROWSE_ROW_CLASS}
                          >
                            <EntryIcon
                              className="size-4 shrink-0 text-muted-foreground"
                              aria-hidden="true"
                            />
                            <span
                              dir="ltr"
                              className="min-w-0 flex-1 truncate text-sm font-medium text-foreground"
                            >
                              {entry.name}
                            </span>
                            {detail && (
                              <span className="shrink-0 text-xs text-muted-foreground tabular-nums">
                                {detail}
                              </span>
                            )}
                            <CaretRight
                              className={cn(
                                BROWSE_CARET_CLASS,
                                entry.kind !== "folder" && "invisible",
                              )}
                              aria-hidden="true"
                            />
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  listBones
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
                  onClick={() => setSelected(null)}
                  aria-label={msg("connector_import.back")}
                  className="shrink-0 max-lg:size-[44px]"
                >
                  <ArrowLeft className="size-4 rtl:rotate-180" />
                </Button>
                <span dir="ltr" className="min-w-0 truncate text-sm font-medium text-foreground">
                  {selected.ref}
                </span>
              </div>

              {!onPick && (
                <div className="flex flex-col gap-1.5">
                  <Label htmlFor="connector-import-name" className="text-xs">
                    {msg("connector_import.name_label")}
                  </Label>
                  <Input
                    id="connector-import-name"
                    dir="ltr"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    className={TOUCH_FIELD}
                  />
                </div>
              )}

              <div className="relative flex flex-col gap-1.5">
                <WaitProgress
                  floating
                  wait={importing ? importWait : previewWait}
                  label={msg(importing ? "connector_import.importing" : "share.loading")}
                />
                <div className="flex min-h-4 items-center justify-between gap-2">
                  <span className="min-w-0 truncate text-xs font-medium text-foreground">
                    {previewRows?.rows.length ? msg("datasets.detail.row_reader.hint") : null}
                  </span>
                  {rowTotal != null && (
                    <span className="shrink-0 whitespace-nowrap text-[0.6875rem] text-muted-foreground tabular-nums">
                      {formatMsg("connector_import.size_rows", {
                        count: rowTotal.toLocaleString(),
                      })}
                    </span>
                  )}
                </div>
                <DatasetPreviewPanel
                  rows={previewRows}
                  emptyTitle={msg("connector_import.preview_empty")}
                  expanded={previewExpanded}
                  onExpandedChange={setPreviewExpanded}
                  className="h-80"
                  expandedClassName="h-80"
                />
              </div>
            </div>

            {failure && failure.ref === selected.ref && (
              <ImportFailureNotice
                failure={failure}
                onReconnect={() => {
                  onOpenChange(false);
                  openTo("connectors", provider);
                }}
              />
            )}
            <DialogFooter className="mx-0 mt-0 mb-0 shrink-0 px-5">
              <Button variant="outline" onClick={() => onOpenChange(false)}>
                {msg("connector_import.cancel")}
              </Button>
              <Button onClick={handleImport} disabled={importing}>
                {importing ? (
                  <Spinner name="connector-import" idle={onPick ? <Check className="size-4" /> : <DownloadSimple className="size-4" />} />
                ) : onPick ? (
                  <Check className="size-4" />
                ) : (
                  <DownloadSimple className="size-4" />
                )}
                {importing
                  ? msg("connector_import.importing")
                  : msg(onPick ? "connector_import.use_source" : "connector_import.import")}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
