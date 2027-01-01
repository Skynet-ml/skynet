"use client";

import * as React from "react";

import { listDatasetEntries, type DatasetSummary } from "@/shared/lib/api";
import { useSkeletonRows } from "@/shared/lib/layout-hint";
import { formatMsg, msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { cn } from "@/shared/lib/utils";
import { Table } from "@/shared/ui/icons";
import {
  LIST_ROW_ACTION_DIVIDER_CLASS,
  LIST_ROW_ACTIONS_CLASS,
  PANE_ROW_CLASS,
} from "@/shared/ui/list-row";
import { IconButtonBone, Skeleton } from "@/shared/ui/skeleton";
import { WaitProgress } from "@/shared/ui/wait-progress";

import type { DatasetsViewState } from "@/features/datasets";

import { titleDir } from "../components/ArtifactHeader";

import { CodeLoading, EmptyBones, EmptyState, TabLoadError, useCodeWait } from "./empty-state";
import { isDatasetId, openPaneTab, type TabProps, type TabRequest, type TabView } from "./registry";

// Loaded on first render: the datasets feature pulls in the connectors and their
// UI kit, which every importer of `@/features/artifacts` would otherwise load.
const DatasetsView = React.lazy(() =>
  import("@/features/datasets").then((m) => ({ default: m.DatasetsView })),
);
const DatasetEditorView = React.lazy(() =>
  import("@/features/datasets").then((m) => ({ default: m.DatasetEditorView })),
);

/** The `/chat` query parameter that opens one dataset's Data tab. */
const DATASET_PARAM = "dataset";

/**
 * Give the link that opens a dataset's Data tab, or the dataset list, in the chat.
 *
 * Args:
 *   id: The dataset; null gives the list.
 *
 * Returns:
 *   `/chat?dataset=<id>`, or `/chat?dataset=` for the list.
 */
export function datasetHref(id: string | null): string {
  return `/chat?${DATASET_PARAM}=${encodeURIComponent(id ?? "")}`;
}

/**
 * Open a dataset's Data tab, or the dataset list, in the pane on screen.
 *
 * Args:
 *   id: The dataset; null opens the list.
 *
 * Returns:
 *   False when no pane is on screen; the caller then follows `datasetHref`.
 */
export function openDatasetTab(id: string | null): boolean {
  return openPaneTab({ kind: "data", ref: id, preview: false });
}

/**
 * Handle a click on a `datasetHref` link: with a pane on screen, open the tab
 * there and stay on the page; otherwise let the link go to the chat.
 *
 * Args:
 *   event: The link's click. A modified click (new tab or window) is left alone.
 *   id: The dataset.
 */
export function clickDatasetLink(event: React.MouseEvent, id: string): void {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0)
    return;
  if (openDatasetTab(id)) event.preventDefault();
}

/**
 * Open the Data tab that a `/chat?dataset=<id>` link asks for (an empty id is the
 * list), once, and take the parameter out of the URL so a reload does not open
 * it again. The pane keeps it when the chat's saved tabs load later.
 *
 * Args:
 *   open: Opens the tab in this pane.
 */
export function useDatasetLink(open: (request: TabRequest) => void): void {
  React.useEffect(() => {
    const url = new URL(window.location.href);
    if (!url.searchParams.has(DATASET_PARAM)) return;
    const id = url.searchParams.get(DATASET_PARAM) || null;
    url.searchParams.delete(DATASET_PARAM);
    window.history.replaceState(window.history.state, "", url.pathname + url.search + url.hash);
    // The id goes into API paths; a link with anything but a dataset id opens nothing.
    if (id !== null && !isDatasetId(id)) return;
    open({ kind: "data", ref: id, preview: false });
  }, [open]);
}

// Tab labels show dataset names; one shared read of the library fills them.
const names = new Map<string, string>();
// Ids that a finished read did not find (a deleted dataset): no new read for them.
const missing = new Set<string>();
const asked = new Set<string>();
const listeners = new Set<() => void>();
// Changes with each name change, so a subscriber sees a new snapshot.
let version = 0;
let reading: Promise<void> | null = null;

function notify(): void {
  version += 1;
  for (const listener of listeners) listener();
}

/**
 * Read the library for the names of the asked ids. One read runs at a time.
 *
 * Args:
 *   id: An id to ask for; none starts a read for the ids already asked.
 */
function readNames(id?: string): void {
  if (id) asked.add(id);
  if (reading) return;
  // Only the ids asked before the request left can be missing from its answer.
  const batch = [...asked].filter((a) => !names.has(a) && !missing.has(a));
  asked.clear();
  if (batch.length === 0) return;
  let read = false;
  reading = listDatasetEntries()
    .then(
      (res) => {
        read = true;
        for (const d of res.datasets) names.set(d.id, d.name);
        for (const a of batch) if (!names.has(a)) missing.add(a);
        notify();
      },
      // A failed read retries on the next label mount, not in a loop.
      () => {
        for (const a of batch) asked.add(a);
      },
    )
    .finally(() => {
      reading = null;
      // Ids asked during this read get their own read.
      if (read) readNames();
    });
}

function rememberName(id: string, name: string): void {
  if (names.get(id) === name) return;
  names.set(id, name);
  notify();
}

function rememberNames(datasets: DatasetSummary[]): void {
  for (const d of datasets) rememberName(d.id, d.name);
}

function openDataset(dataset: DatasetSummary): void {
  rememberName(dataset.id, dataset.name);
  openDatasetTab(dataset.id);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function useDatasetName(id: string | null): string | null {
  const name = React.useSyncExternalStore(
    subscribe,
    () => (id ? (names.get(id) ?? null) : null),
    () => null,
  );
  React.useEffect(() => {
    if (id && !names.has(id) && !missing.has(id)) readNames(id);
  }, [id]);
  return name;
}

/**
 * Re-render the caller when a dataset name changes, so the text it builds with
 * `dataTab.name` (such as a close button's label) stays current.
 */
export function useDatasetNames(): void {
  React.useSyncExternalStore(
    subscribe,
    () => version,
    () => version,
  );
}

/**
 * Give a Data tab's label: "Data <name>" once the dataset's name is known,
 * "Data <short id>" while it is not, and "Data" for the dataset list.
 *
 * Args:
 *   ref: The dataset id, or null for the list.
 *
 * Returns:
 *   The label text.
 */
function dataLabel(ref: string | null): string {
  if (!ref) return msg("artifacts.data_tab");
  // The isolates keep a name in another script from reordering the label around it.
  return formatMsg("artifacts.data_tab.named", { ref: `\u2068${shownName(ref)}\u2069` });
}

/**
 * Give a dataset's shown name: its name, or its short id while the name is unknown.
 *
 * Args:
 *   ref: The dataset id.
 *
 * Returns:
 *   The name to show.
 */
function shownName(ref: string): string {
  return names.get(ref) ?? ref.slice(0, 8);
}

function DataLabel({ tab }: TabProps) {
  useDatasetName(tab.ref);
  if (!tab.ref) {
    return (
      <>
        <Table className="size-3.5 shrink-0" aria-hidden />
        <span className="min-w-0 truncate">{dataLabel(tab.ref)}</span>
      </>
    );
  }
  // The name truncates in its own span and direction (SKY-1157): in a Hebrew label one
  // span clipped the start of a Latin name, which is the part that tells datasets apart.
  // The spans keep the label's text, spaces and isolates, so its text equals `dataLabel`.
  const [before = "", after = ""] = msg("artifacts.data_tab.named").split("{ref}");
  const name = shownName(tab.ref);
  return (
    <>
      <Table className="size-3.5 shrink-0" aria-hidden />
      {before.trim() && <span className="shrink-0">{before}</span>}
      <span dir={titleDir(name)} className="min-w-0 truncate">
        {`\u2068${name}\u2069`}
      </span>
      {after.trim() && <span className="shrink-0">{after}</span>}
    </>
  );
}

// The dataset library remembers its count under this key. The feature does not export the key
// apart from the heavy view that this file loads late.
const DATASETS_LAYOUT_KEY = "datasets-count";

/** Show the bones of the compact dataset list: the search and its two buttons, then the rows. */
function DatasetsLoading() {
  const rows = useSkeletonRows(DATASETS_LAYOUT_KEY, 62, 3);
  return (
    <div role="status" className="flex flex-1 flex-col">
      <span data-loading className="sr-only">
        {msg("artifacts.loading")}
      </span>
      {rows === 0 ? (
        <EmptyBones text={formatMsg("artifacts.tab_empty", { tab: msg("artifacts.data_tab") })} />
      ) : (
        <div aria-hidden="true" className="p-3">
          <div className="flex h-7 items-center gap-2 any-pointer-coarse:h-[44px]">
            <Skeleton
              height="100%"
              borderRadius={0}
              containerClassName="block h-full flex-1 leading-none"
            />
            <Skeleton width={72} height={12} containerClassName="px-2 leading-none" />
            <Skeleton width={56} height={12} containerClassName="px-2 leading-none" />
          </div>
          {/* The list's drop zone has a clear 1 px border. */}
          <ul className="mt-3 flex flex-col gap-2 border border-transparent">
            {Array.from({ length: rows }, (_, row) => (
              <li key={row} className={cn("flex flex-wrap items-center gap-2 sm:flex-nowrap", PANE_ROW_CLASS)}>
                <Skeleton width={16} height={16} containerClassName="shrink-0 leading-none" />
                <div className="min-w-0 flex-1">
                  <p className="text-sm">
                    <Skeleton width={row % 2 ? "42%" : "58%"} />
                  </p>
                  <p className="mt-1 text-xs">
                    <Skeleton width="70%" />
                  </p>
                </div>
                {/* An owned dataset's actions: share (not in the Mac app), rename | delete. */}
                <div className={LIST_ROW_ACTIONS_CLASS}>
                  {!isLocalMode() && <IconButtonBone />}
                  <IconButtonBone />
                  <span className={LIST_ROW_ACTION_DIVIDER_CLASS} />
                  <IconButtonBone />
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** The list's bones while its code loads. The list itself draws its read's progress. */
function DatasetsCodeLoading() {
  const wait = useCodeWait();
  return (
    <div className="relative flex flex-1 flex-col">
      <DatasetsLoading />
      <WaitProgress floating wait={wait} label={msg("artifacts.loading")} />
    </div>
  );
}

/**
 * Draw the dataset list's loading, failed and empty states as the Tasks and Artifacts tabs
 * draw theirs.
 */
function dataState(state: DatasetsViewState): React.ReactNode {
  if (state.kind === "loading") return <DatasetsLoading />;
  if (state.kind === "error")
    return <TabLoadError text={msg("artifacts.data_tab.load_failed")} onRetry={state.retry} />;
  return (
    <EmptyState
      icon={Table}
      text={formatMsg("artifacts.tab_empty", { tab: msg("artifacts.data_tab") })}
    />
  );
}

function DataBody({ tab }: TabProps) {
  const ref = tab.ref;
  if (!ref) {
    return (
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        {/* The lazy view, and its read of the URL's search params, need a Suspense boundary. */}
        <React.Suspense fallback={<DatasetsCodeLoading />}>
          <DatasetsView
            onOpen={openDataset}
            onListed={rememberNames}
            renderState={dataState}
            className="p-3"
            compact
          />
        </React.Suspense>
      </div>
    );
  }
  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-3 pt-3">
      {/* The editor's own skeleton comes with its code, so its shape is not known before it. */}
      <React.Suspense fallback={<CodeLoading />}>
        <DatasetEditorView
          key={ref}
          datasetId={ref}
          onBack={() => openDatasetTab(null)}
          onEdit={() => openDatasetTab(ref)}
          onName={(name) => rememberName(ref, name)}
        />
      </React.Suspense>
    </div>
  );
}

/**
 * The Data tab (SKY-1153). With no ref (id `data`) it lists the datasets, with
 * Upload and Import; with a ref (id `data:<id>`) it is that dataset's editor at
 * the pane's width. An upload or an import opens the new dataset's tab.
 */
export const dataTab: TabView = {
  name: ({ tab }: TabProps) => dataLabel(tab.ref),
  Label: DataLabel,
  Body: DataBody,
};
