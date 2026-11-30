"use client";

/**
 * The rows of an artifact's dataset for the kit (SKY-1054), through the
 * bridge's Data block (`data.read`, `data.write_columns`, SKY-1049). Each
 * save goes out at once, one at a time for each row, with the row's latest
 * revision. A failed save keeps the user's values for a retry. The rows read
 * again when the window gets focus and on each data notification, so a write
 * by the agent or a job shows with no page reload.
 */

import * as React from "react";

import { bridgeApi } from "../lib/api";
import { bridgeError, type BridgeApi } from "../lib/bridge-host";
import type { BridgeErrorCode } from "../lib/bridge-protocol";
import type { BridgeDataPage, BridgeWriteResult } from "../lib/types";

/**
 * The window event that says an artifact's dataset changed outside the view.
 * Its detail is `{ artifactId?: string }`; no id means every view reads again.
 * A job notification (SKY-1053) dispatches it.
 */
export const ARTIFACT_DATA_EVENT = "skynet:artifact-data-changed";

// The bridge reads at most 500 rows in one call. A larger dataset shows its first rows only.
const PAGE_ROWS = 500;
export const MAX_ROWS = 5_000;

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

export type RowsLoad = "loading" | "ready" | "no_dataset" | "unavailable" | "error";

export interface DatasetRows {
  load: RowsLoad;
  rows: readonly DatasetRow[];
  columns: readonly string[];
  /** The dataset's row count; more than `rows.length` when the view shows the first rows only. */
  total: number;
  saves: Readonly<Record<number, RowSave>>;
  save: (rowId: number, values: Record<string, unknown>) => void;
  retry: (rowId: number) => void;
  reload: () => void;
}

type DataApi = Pick<BridgeApi, "dataRead" | "writeColumns">;

/**
 * Read every page of the dataset, up to the view's row limit.
 *
 * Args:
 *   api: The bridge routes.
 *   artifactId: The artifact.
 *
 * Returns:
 *   The rows, the columns and the dataset's row count.
 */
async function readAll(api: DataApi, artifactId: string): Promise<{ rows: DatasetRow[]; columns: string[]; total: number }> {
  const rows: DatasetRow[] = [];
  let columns: string[] = [];
  let total = 0;
  do {
    const page = (await api.dataRead(artifactId, { limit: PAGE_ROWS, offset: rows.length })) as BridgeDataPage;
    if (rows.length === 0) columns = page.columns;
    total = page.total;
    rows.push(...page.rows);
    if (page.rows.length === 0) break;
  } while (rows.length < total && rows.length < MAX_ROWS);
  return { rows: rows.slice(0, MAX_ROWS), columns, total };
}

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
  const [load, setLoad] = React.useState<RowsLoad>(artifactId ? "loading" : "unavailable");
  const [data, setData] = React.useState<{ rows: DatasetRow[]; columns: string[]; total: number }>({
    rows: [],
    columns: [],
    total: 0,
  });
  const [saves, setSaves] = React.useState<Record<number, RowSave>>({});
  const rowsRef = React.useRef<DatasetRow[]>([]);
  const pending = React.useRef(new Map<number, Record<string, unknown>>());
  const chains = React.useRef(new Map<number, Promise<void>>());
  const codes = React.useRef(new Map<number, BridgeErrorCode>());
  const reads = React.useRef(0);
  const writes = React.useRef(0);
  // The write count at each row's last save, so a read keeps rows saved after it began.
  const written = React.useRef(new Map<number, number>());
  const live = React.useRef(true);

  const setRows = React.useCallback((update: (rows: DatasetRow[]) => DatasetRow[]) => {
    rowsRef.current = update(rowsRef.current);
    const rows = rowsRef.current;
    setData((d) => ({ ...d, rows }));
  }, []);

  const showSave = React.useCallback((rowId: number) => {
    const values = pending.current.get(rowId);
    const code = codes.current.get(rowId);
    setSaves((s) => {
      const next = { ...s };
      if (!values || Object.keys(values).length === 0) delete next[rowId];
      else next[rowId] = code ? { values, status: "error", code } : { values, status: "saving" };
      return next;
    });
  }, []);

  const reload = React.useCallback(() => {
    if (!artifactId) return;
    const read = ++reads.current;
    const writesBefore = writes.current;
    readAll(api, artifactId).then(
      (result) => {
        if (!live.current || read !== reads.current) return;
        // A row saved during the read, or with values still to save, keeps its
        // local copy. A retry then sends the revision the user edited, so a row
        // that changed elsewhere in the meantime gets a conflict, not an overwrite.
        const local = new Map(rowsRef.current.map((row) => [row.id, row]));
        const rows = result.rows.map((row) => {
          const kept = local.get(row.id);
          const fresh = (written.current.get(row.id) ?? 0) > writesBefore || pending.current.has(row.id);
          return kept && fresh ? kept : row;
        });
        rowsRef.current = rows;
        setData({ ...result, rows });
        setLoad("ready");
      },
      (error: unknown) => {
        if (!live.current || read !== reads.current) return;
        const code = bridgeError(error).code;
        if (code === "no_dataset") setLoad("no_dataset");
        // A failed refresh keeps the rows on screen.
        else setLoad((current) => (current === "ready" ? current : "error"));
      },
    );
  }, [api, artifactId]);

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

  const flush = React.useCallback(
    async (rowId: number) => {
      const sent = pending.current.get(rowId);
      const row = rowsRef.current.find((r) => r.id === rowId);
      // No check for unmount: a save queued before the view closed still goes out.
      if (!artifactId || !sent || Object.keys(sent).length === 0) return;
      // A save queued before the last one failed waits: after a conflict, only the
      // user's retry or next edit may write over the other change.
      if (codes.current.has(rowId)) return;
      if (!row) {
        codes.current.set(rowId, "not_found");
        return showSave(rowId);
      }
      try {
        const result = (await api.writeColumns(artifactId, [{ id: rowId, rev: row.rev, values: sent }])) as BridgeWriteResult;
        writes.current += 1;
        written.current.set(rowId, writes.current);
        setRows((rows) =>
          rows.map((r) =>
            r.id === rowId ? { ...r, rev: result.revs[String(rowId)] ?? r.rev, values: { ...r.values, ...sent } } : r,
          ),
        );
        // A value the user changed during the save stays for the next save in the queue.
        const now = pending.current.get(rowId) ?? {};
        const left = Object.fromEntries(Object.entries(now).filter(([key, value]) => sent[key] !== value));
        if (Object.keys(left).length) pending.current.set(rowId, left);
        else pending.current.delete(rowId);
        codes.current.delete(rowId);
      } catch (error) {
        const mapped = bridgeError(error);
        // A conflict with no revision means the row is gone; a retry cannot help.
        const gone = mapped.code === "conflict" && typeof mapped.rev !== "string";
        codes.current.set(rowId, gone ? "not_found" : mapped.code);
        // A row that changed elsewhere takes its new value and revision, so a retry
        // writes over the new revision with the user's values, which stay.
        if (mapped.code === "conflict" && typeof mapped.rev === "string") {
          const current = mapped.current;
          const rev = mapped.rev;
          setRows((rows) =>
            rows.map((r) =>
              r.id === rowId
                ? {
                    ...r,
                    rev,
                    values: current && typeof current === "object" ? (current as Record<string, unknown>) : r.values,
                  }
                : r,
            ),
          );
        }
      }
      showSave(rowId);
    },
    [api, artifactId, setRows, showSave],
  );

  const enqueue = React.useCallback(
    (rowId: number) => {
      const next = (chains.current.get(rowId) ?? Promise.resolve()).then(() => flush(rowId));
      chains.current.set(rowId, next);
    },
    [flush],
  );

  const save = React.useCallback(
    (rowId: number, values: Record<string, unknown>) => {
      pending.current.set(rowId, { ...pending.current.get(rowId), ...values });
      codes.current.delete(rowId);
      showSave(rowId);
      enqueue(rowId);
    },
    [enqueue, showSave],
  );

  const retry = React.useCallback(
    (rowId: number) => {
      codes.current.delete(rowId);
      showSave(rowId);
      enqueue(rowId);
    },
    [enqueue, showSave],
  );

  return { load, rows: data.rows, columns: data.columns, total: data.total, saves, save, retry, reload };
}
