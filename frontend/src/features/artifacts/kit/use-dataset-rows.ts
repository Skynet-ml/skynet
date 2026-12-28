"use client";

/**
 * The rows of an artifact's dataset for the kit (SKY-1054), through the
 * bridge's Data block (`data.read`, `data.write_columns`, SKY-1049). Each
 * save goes out at once, one at a time for the dataset, with the row's latest
 * revision. A failed save keeps the user's values for a retry. The rows read
 * again when the window gets focus and on each data notification, so a write
 * by the agent or a job shows with no page reload.
 *
 * The rows, the unsaved values and the typed text live in a store for each
 * artifact, outside the view. A view that closes and opens again, or a save
 * that fails after the view closed, still shows every value that did not save.
 */

import * as React from "react";

import { bridgeApi } from "../lib/api";
import { bridgeError, type BridgeApi } from "../lib/bridge-host";
import type { BridgeErrorCode, BridgeRowWrite } from "../lib/bridge-protocol";
import type { BridgeDataPage, BridgeWriteResult } from "../lib/types";

/**
 * The window event that says an artifact's dataset changed outside the view.
 * Its detail is `{ artifactId?: string }`; no id means every view reads again.
 * A job notification (SKY-1053) dispatches it.
 */
export const ARTIFACT_DATA_EVENT = "skynet:artifact-data-changed";

// The bridge reads at most 500 rows in one call. A larger dataset shows its first rows only.
const PAGE_ROWS = 500;
const MAX_ROWS = 5_000;
// The dataset lock refuses a second writer at once (NOWAIT, SKY-1072); another tab or a job can hold it.
const BUSY_RETRY_MS = [250, 500, 1_000];

export interface DatasetRow {
  id: number;
  rev: string;
  values: Record<string, unknown>;
}

/** A row's values that are not saved yet, and why. */
export interface RowSave {
  values: Record<string, unknown>;
  status: "saving" | "error";
  code?: BridgeErrorCode;
}

/** The typed text of each row's text and number controls, by row and column. */
export type RowDrafts = Record<number, Record<string, string>>;

export type RowsLoad = "loading" | "ready" | "no_dataset" | "unavailable" | "error";

export interface DatasetRows {
  load: RowsLoad;
  rows: readonly DatasetRow[];
  columns: readonly string[];
  /** The dataset's row count; more than `rows.length` when the view shows the first rows only. */
  total: number;
  /** The rows the first read has so far and the rows it will read; null before its first page. */
  progress: { done: number; total: number } | null;
  saves: Readonly<Record<number, RowSave>>;
  save: (rowId: number, values: Record<string, unknown>) => void;
  /** Send the row's unsaved values again; after a conflict, they write over the other change. */
  retry: (rowId: number) => void;
  /** Drop the row's unsaved values and keep the saved ones; conflict values that wait come back. */
  discard: (rowId: number) => void;
  reload: () => void;
  /** The typed text that a closed view left, for the view that opens next. */
  drafts: RowDrafts;
  /** Keep typed text for the view that opens next. */
  keepDrafts: (drafts: RowDrafts) => void;
  /** Note that the user starts to type on a row, so its saves send the revision the user saw. */
  startDraft: (rowId: number) => void;
  /** Forget the seen revision of each row with no typed text left. */
  keepBases: (rowIds: readonly number[]) => void;
}

type DataApi = Pick<BridgeApi, "dataRead" | "writeColumns">;

interface Snapshot {
  rows: DatasetRow[];
  columns: string[];
  total: number;
  progress: DatasetRows["progress"];
  saves: Record<number, RowSave>;
}

interface Store {
  key: string;
  all: Map<string, Store>;
  loaded: boolean;
  snapshot: Snapshot;
  pending: Map<number, Record<string, unknown>>;
  codes: Map<number, BridgeErrorCode>;
  // The user's conflict values that wait for a choice while a new edit on the row saves.
  held: Map<number, Record<string, unknown>>;
  // One write at a time for the dataset: the lock refuses a second writer (SKY-1072).
  chain: Promise<void>;
  // Row ids are positions, so a read can put another record under the row the user types on.
  // The typed text saves with the revision the user saw; a changed row then gives a conflict.
  bases: Map<number, string>;
  // The revision for the row's next write, when it is not the row's latest one.
  // A base lives while the row has typed text, so text on another column keeps it.
  writeRevs: Map<number, string>;
  drafts: RowDrafts;
  /** The saves queued or on the way. */
  busy: number;
  reads: number;
  writes: number;
  // The write count at each row's last save, so a read keeps rows saved after it began.
  written: Map<number, number>;
  listeners: Set<() => void>;
}

// One map for each bridge, so a test's fake bridge never shares a store with another.
const STORES = new WeakMap<DataApi, Map<string, Store>>();

const EMPTY: Snapshot = { rows: [], columns: [], total: 0, progress: null, saves: {} };

/**
 * Find or make the store of an artifact.
 *
 * Args:
 *   api: The bridge routes.
 *   artifactId: The artifact.
 *
 * Returns:
 *   The store.
 */
function storeFor(api: DataApi, artifactId: string): Store {
  let all = STORES.get(api);
  if (!all) STORES.set(api, (all = new Map()));
  let store = all.get(artifactId);
  if (!store) {
    store = {
      key: artifactId,
      all,
      loaded: false,
      snapshot: EMPTY,
      pending: new Map(),
      codes: new Map(),
      held: new Map(),
      chain: Promise.resolve(),
      bases: new Map(),
      writeRevs: new Map(),
      drafts: {},
      busy: 0,
      reads: 0,
      writes: 0,
      written: new Map(),
      listeners: new Set(),
    };
    all.set(artifactId, store);
  }
  return store;
}

/**
 * Keep the store while a view shows it or it holds values that did not save; drop it after.
 *
 * Args:
 *   store: The store.
 */
function keepOrDrop(store: Store): void {
  const needed =
    store.listeners.size > 0 || store.busy > 0 || store.pending.size > 0 || store.held.size > 0 || Object.keys(store.drafts).length > 0;
  const held = store.all.get(store.key);
  if (needed && !held) store.all.set(store.key, store);
  else if (!needed && held === store) store.all.delete(store.key);
}

/**
 * Publish the store's state to its views.
 *
 * Args:
 *   store: The store.
 *   change: The new rows, columns or saves.
 */
function emit(store: Store, change: Partial<Snapshot>): void {
  store.snapshot = { ...store.snapshot, ...change };
  keepOrDrop(store);
  for (const listener of store.listeners) listener();
}

function setRows(store: Store, update: (rows: DatasetRow[]) => DatasetRow[]): void {
  emit(store, { rows: update(store.snapshot.rows) });
}

function showSave(store: Store, rowId: number): void {
  const values = store.pending.get(rowId);
  const code = store.codes.get(rowId);
  const saves = { ...store.snapshot.saves };
  if (!values || Object.keys(values).length === 0) delete saves[rowId];
  else saves[rowId] = code ? { values, status: "error", code } : { values, status: "saving" };
  emit(store, { saves });
}

/**
 * Read every page of the dataset, up to the view's row limit.
 *
 * Args:
 *   api: The bridge routes.
 *   artifactId: The artifact.
 *   onPage: Gets the rows read so far and the rows to read, after each page.
 *
 * Returns:
 *   The rows, the columns and the dataset's row count.
 */
async function readAll(
  api: DataApi,
  artifactId: string,
  onPage: (done: number, total: number) => void,
): Promise<{ rows: DatasetRow[]; columns: string[]; total: number }> {
  const rows: DatasetRow[] = [];
  let columns: string[] = [];
  let total = 0;
  do {
    const page = (await api.dataRead(artifactId, { limit: PAGE_ROWS, offset: rows.length })) as BridgeDataPage;
    if (rows.length === 0) columns = page.columns;
    total = page.total;
    rows.push(...page.rows);
    onPage(rows.length, Math.min(total, MAX_ROWS));
    if (page.rows.length === 0) break;
  } while (rows.length < total && rows.length < MAX_ROWS);
  return { rows: rows.slice(0, MAX_ROWS), columns, total };
}

/**
 * Write rows, and try again a few times while another writer holds the dataset.
 *
 * Args:
 *   api: The bridge routes.
 *   store: The artifact's store.
 *   writes: The rows to write.
 *
 * Returns:
 *   The write result.
 */
async function writeRows(api: DataApi, store: Store, writes: BridgeRowWrite[]): Promise<BridgeWriteResult> {
  for (let attempt = 0; ; attempt += 1) {
    try {
      return (await api.writeColumns(store.key, writes)) as BridgeWriteResult;
    } catch (error) {
      const wait = BUSY_RETRY_MS[attempt];
      if (wait === undefined || bridgeError(error).code !== "rate_limited") throw error;
      await new Promise((resolve) => setTimeout(resolve, wait));
    }
  }
}

/**
 * Send a row's unsaved values, unless an earlier save of the row failed.
 *
 * Args:
 *   api: The bridge routes.
 *   store: The artifact's store.
 *   rowId: The row.
 */
async function flush(api: DataApi, store: Store, rowId: number): Promise<void> {
  const sent = store.pending.get(rowId);
  const row = store.snapshot.rows.find((r) => r.id === rowId);
  if (!sent || Object.keys(sent).length === 0) return;
  // A save queued before the last one failed waits: after a conflict, only the
  // user's choice may write over the other change.
  if (store.codes.has(rowId)) return;
  const seen = store.writeRevs.get(rowId);
  const rev = seen ?? row?.rev;
  store.writeRevs.delete(rowId);
  if (!row || rev === undefined) {
    store.codes.set(rowId, "not_found");
    return showSave(store, rowId);
  }
  try {
    const result = await writeRows(api, store, [{ id: rowId, rev, values: sent }]);
    store.writes += 1;
    store.written.set(rowId, store.writes);
    const next = result.revs[String(rowId)];
    // Text typed during the save saw this row, so the row's own write moves its base on.
    if (next && store.bases.get(rowId) === rev) store.bases.set(rowId, next);
    if (next && store.writeRevs.get(rowId) === rev) store.writeRevs.set(rowId, next);
    setRows(store, (rows) =>
      rows.map((r) =>
        r.id === rowId ? { ...r, rev: result.revs[String(rowId)] ?? r.rev, values: { ...r.values, ...sent } } : r,
      ),
    );
    // A value the user changed during the save stays for the next save in the queue.
    const now = store.pending.get(rowId) ?? {};
    const left = Object.fromEntries(Object.entries(now).filter(([key, value]) => sent[key] !== value));
    if (Object.keys(left).length) store.pending.set(rowId, left);
    else store.pending.delete(rowId);
    store.codes.delete(rowId);
    if (!store.pending.has(rowId)) restoreHeld(store, rowId);
  } catch (error) {
    const mapped = bridgeError(error);
    // A conflict with no revision means the row is gone; a retry cannot help.
    const gone = mapped.code === "conflict" && typeof mapped.rev !== "string";
    store.codes.set(rowId, gone ? "not_found" : mapped.code);
    // A retry after another error still sends the revision the user saw.
    if (seen !== undefined && !store.writeRevs.has(rowId)) store.writeRevs.set(rowId, seen);
    // A row that changed elsewhere takes its new value and revision, so the view
    // shows the other change. The user's values stay until the user chooses.
    if (mapped.code === "conflict" && typeof mapped.rev === "string") {
      // The user's choice after a conflict writes over the latest change, not the seen revision.
      const current = mapped.current;
      const rev = mapped.rev;
      store.writeRevs.delete(rowId);
      setRows(store, (rows) =>
        rows.map((r) =>
          r.id === rowId
            ? { ...r, rev, values: current && typeof current === "object" ? (current as Record<string, unknown>) : r.values }
            : r,
        ),
      );
    }
  }
  showSave(store, rowId);
}

/**
 * Bring back the conflict values that waited while a new edit on the row saved.
 *
 * Args:
 *   store: The artifact's store.
 *   rowId: The row.
 */
function restoreHeld(store: Store, rowId: number): void {
  const waiting = store.held.get(rowId);
  if (!waiting) return;
  store.held.delete(rowId);
  store.pending.set(rowId, waiting);
  store.codes.set(rowId, "conflict");
}

function enqueue(api: DataApi, store: Store, rowId: number): void {
  store.busy += 1;
  const done = () => {
    store.busy -= 1;
    keepOrDrop(store);
  };
  // No check for unmount: a save queued before the view closed still goes out.
  store.chain = store.chain.then(() => flush(api, store, rowId)).then(done, done);
}

/**
 * Read the rows again and publish them.
 *
 * Args:
 *   api: The bridge routes.
 *   store: The artifact's store.
 *
 * Returns:
 *   "ready" after the rows publish, "stale" when a newer read started, or the read's error.
 */
async function refresh(api: DataApi, store: Store): Promise<"ready" | "stale" | { error: unknown }> {
  const id = ++store.reads;
  const writesBefore = store.writes;
  let result: Awaited<ReturnType<typeof readAll>>;
  try {
    result = await readAll(api, store.key, (done, total) => {
      // A later read keeps the rows on screen, so only the first one shows its progress.
      if (id === store.reads && !store.loaded) emit(store, { progress: { done, total } });
    });
  } catch (error) {
    if (id === store.reads && store.snapshot.progress) emit(store, { progress: null });
    return id === store.reads ? { error } : "stale";
  }
  if (id !== store.reads) return "stale";
  // A row saved during the read, or with values still to save, keeps its local
  // copy. A conflict row takes the read: the user's choice writes over the latest change.
  const local = new Map(store.snapshot.rows.map((row) => [row.id, row]));
  const rows = result.rows.map((row) => {
    const kept = local.get(row.id);
    const unsaved = store.codes.get(row.id) !== "conflict" && (store.pending.has(row.id) || store.held.has(row.id));
    const fresh = (store.written.get(row.id) ?? 0) > writesBefore || unsaved;
    return kept && fresh ? kept : row;
  });
  // A row that is gone from the dataset drops its failed save or conflict: nothing can save it.
  const ids = new Set(rows.map((row) => row.id));
  const saves = { ...store.snapshot.saves };
  for (const rowId of store.codes.keys()) {
    if (ids.has(rowId)) continue;
    store.codes.delete(rowId);
    store.pending.delete(rowId);
    store.held.delete(rowId);
    delete saves[rowId];
  }
  for (const rowId of [...store.bases.keys(), ...store.writeRevs.keys()]) {
    if (ids.has(rowId)) continue;
    store.bases.delete(rowId);
    store.writeRevs.delete(rowId);
  }
  store.loaded = true;
  emit(store, { ...result, rows, saves, progress: null });
  return "ready";
}

/**
 * Queue a save of new values on a row.
 *
 * Args:
 *   api: The bridge routes.
 *   store: The artifact's store.
 *   rowId: The row.
 *   values: The new values, by column.
 */
function saveRow(api: DataApi, store: Store, rowId: number, values: Record<string, unknown>): void {
  const others = (record: Record<string, unknown>) =>
    Object.fromEntries(Object.entries(record).filter(([column]) => !Object.hasOwn(values, column)));
  const base = store.bases.get(rowId);
  if (base !== undefined) store.writeRevs.set(rowId, base);
  if (store.codes.get(rowId) === "conflict") {
    // A new edit on a conflict row sends only its own columns. The user's other conflict
    // values wait for the user's choice, and an edit of the same column is that choice.
    const waiting = { ...others(store.held.get(rowId) ?? {}), ...others(store.pending.get(rowId) ?? {}) };
    if (Object.keys(waiting).length) store.held.set(rowId, waiting);
    store.pending.set(rowId, { ...values });
  } else {
    store.pending.set(rowId, { ...store.pending.get(rowId), ...values });
    const waiting = others(store.held.get(rowId) ?? {});
    if (Object.keys(waiting).length) store.held.set(rowId, waiting);
    else store.held.delete(rowId);
  }
  store.codes.delete(rowId);
  showSave(store, rowId);
  enqueue(api, store, rowId);
}

/**
 * After the user's choice on a conflict, the typed text on the row counts as typed on the latest change.
 *
 * Args:
 *   store: The artifact's store.
 *   rowId: The row.
 */
function seeConflict(store: Store, rowId: number): void {
  const row = store.snapshot.rows.find((r) => r.id === rowId);
  if (row && store.codes.get(rowId) === "conflict" && store.bases.has(rowId)) store.bases.set(rowId, row.rev);
}

function retryRow(api: DataApi, store: Store, rowId: number): void {
  seeConflict(store, rowId);
  store.codes.delete(rowId);
  showSave(store, rowId);
  enqueue(api, store, rowId);
}

function discardRow(store: Store, rowId: number): void {
  const gone = store.codes.get(rowId) === "not_found";
  seeConflict(store, rowId);
  store.writeRevs.delete(rowId);
  store.pending.delete(rowId);
  store.codes.delete(rowId);
  if (gone) store.held.delete(rowId);
  else restoreHeld(store, rowId);
  showSave(store, rowId);
}

/**
 * Replace the typed text that the store keeps for the next view.
 *
 * Args:
 *   store: The artifact's store.
 *   drafts: The typed text to keep; empty to clear it.
 */
function setDrafts(store: Store, drafts: RowDrafts): void {
  store.drafts = drafts;
  keepOrDrop(store);
}

/**
 * Keep the revision of a row when the user starts to type on it.
 *
 * Args:
 *   store: The artifact's store.
 *   rowId: The row.
 */
function startRowDraft(store: Store, rowId: number): void {
  if (store.bases.has(rowId)) return;
  const row = store.snapshot.rows.find((r) => r.id === rowId);
  if (row) store.bases.set(rowId, row.rev);
}

/**
 * Forget the seen revision of each row that has no typed text left.
 *
 * Args:
 *   store: The artifact's store.
 *   rowIds: The rows with typed text.
 */
function keepRowBases(store: Store, rowIds: readonly number[]): void {
  const typed = new Set(rowIds);
  for (const rowId of store.bases.keys()) if (!typed.has(rowId)) store.bases.delete(rowId);
}

const NO_DRAFTS: RowDrafts = {};

/**
 * Read and write the rows of an artifact's dataset.
 *
 * Args:
 *   artifactId: The saved artifact, or null for a draft, which has no dataset.
 *   api: The bridge routes; tests pass a fake.
 *
 * Returns:
 *   The load state, the rows, the unsaved values of each row and the actions.
 */
export function useDatasetRows(artifactId: string | null, api: DataApi = bridgeApi): DatasetRows {
  const store = React.useMemo(() => (artifactId ? storeFor(api, artifactId) : null), [api, artifactId]);
  const subscribe = React.useCallback(
    (listener: () => void) => {
      if (!store) return () => {};
      store.listeners.add(listener);
      keepOrDrop(store);
      return () => {
        store.listeners.delete(listener);
        keepOrDrop(store);
      };
    },
    [store],
  );
  const read = React.useCallback(() => store?.snapshot ?? EMPTY, [store]);
  const snapshot = React.useSyncExternalStore(subscribe, read, read);
  // A store that a closed view left starts with its rows on screen.
  const [load, setLoad] = React.useState<RowsLoad>(!artifactId ? "unavailable" : store?.loaded ? "ready" : "loading");
  // The typed text a closed view left; the view that opens next takes it, and
  // gives back what is left when it closes.
  const [drafts] = React.useState<RowDrafts>(() => store?.drafts ?? NO_DRAFTS);
  React.useEffect(() => {
    if (store) setDrafts(store, {});
  }, [store]);
  const live = React.useRef(true);

  const reload = React.useCallback(() => {
    if (!store) return;
    void refresh(api, store).then((outcome) => {
      if (!live.current || outcome === "stale") return;
      if (outcome === "ready") return setLoad("ready");
      const code = bridgeError(outcome.error).code;
      if (code === "no_dataset") setLoad("no_dataset");
      // A failed refresh keeps the rows on screen.
      else setLoad((current) => (current === "ready" ? current : "error"));
    });
  }, [api, store]);

  React.useEffect(() => {
    live.current = true;
    reload();
    const onFocus = () => reload();
    const onVisible = () => {
      if (document.visibilityState === "visible") reload();
    };
    const onData = (event: Event) => {
      const id = (event as CustomEvent<{ artifactId?: unknown } | null>).detail?.artifactId;
      if (id === undefined || id === artifactId) reload();
    };
    window.addEventListener("focus", onFocus);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener(ARTIFACT_DATA_EVENT, onData);
    return () => {
      live.current = false;
      window.removeEventListener("focus", onFocus);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener(ARTIFACT_DATA_EVENT, onData);
    };
  }, [artifactId, reload]);

  const save = React.useCallback(
    (rowId: number, values: Record<string, unknown>) => {
      if (store) saveRow(api, store, rowId, values);
    },
    [api, store],
  );

  const retry = React.useCallback(
    (rowId: number) => {
      if (store) retryRow(api, store, rowId);
    },
    [api, store],
  );

  const discard = React.useCallback(
    (rowId: number) => {
      if (store) discardRow(store, rowId);
    },
    [store],
  );

  const keepDrafts = React.useCallback(
    (kept: RowDrafts) => {
      if (store) setDrafts(store, kept);
    },
    [store],
  );

  const startDraft = React.useCallback(
    (rowId: number) => {
      if (store) startRowDraft(store, rowId);
    },
    [store],
  );

  const keepBases = React.useCallback(
    (rowIds: readonly number[]) => {
      if (store) keepRowBases(store, rowIds);
    },
    [store],
  );

  return {
    load,
    rows: snapshot.rows,
    columns: snapshot.columns,
    total: snapshot.total,
    progress: snapshot.progress,
    saves: snapshot.saves,
    save,
    retry,
    discard,
    reload,
    drafts,
    keepDrafts,
    startDraft,
    keepBases,
  };
}
