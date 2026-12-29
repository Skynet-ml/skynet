"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { getDatasetRows, getStagedDataset } from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { useWait, type Wait } from "@/shared/hooks/use-wait";
import { parseDatasetFile } from "@/shared/lib/parse-dataset";
import type { DatasetSummary } from "@/shared/lib/api";
import { defaultRoleFor, type ColumnRole } from "@/shared/ui/column-role-row";

import {
  casesToRows,
  columnRoles,
  heldOutCounts,
  inputsFromRoles,
  withColumnRole,
  type HeldOutCounts,
  type Row,
} from "../lib/inputs-mode";
import { inputsRowCount, type InputsSlice, type WizardV2Context } from "../lib/wizard-v2";

const SAMPLE_ROWS = 5;

interface LoadedData {
  rows: Row[];
  columns: string[];
  label: string | null;
}

// The full rows live outside the wizard state, which only keeps the cases
// built from them; they are cached here so returning to the step can still
// re-pick the input and expected columns. The wizard is single-instance.
let rowsCache: { key: string; rows: Row[] } | null = null;

function cacheKey(inputs: Pick<InputsSlice, "datasetLabel" | "rowCount" | "columns">): string {
  return JSON.stringify([inputs.datasetLabel, inputs.rowCount, inputs.columns]);
}

/**
 * The full table rows for these inputs, as far as the wizard still has them.
 * A library pick has none: the server loads its rows, and cases built here
 * would go in place of the pick.
 */
export function tableRows(inputs: InputsSlice): Row[] {
  if (inputs.sourceDatasetId) return [];
  return rowsCache && rowsCache.key === cacheKey(inputs) ? rowsCache.rows : casesToRows(inputs.cases);
}

/**
 * The rows and columns of a dataset the setup agent staged. An empty or failed
 * load shows an error toast, so the Data step does not just look empty.
 *
 * Args:
 *   stagedId: The staged dataset id.
 *   mounted: Whether the wizard is still on screen; no toast once it is gone.
 *
 * Returns:
 *   The rows and columns, or null when there are none.
 */
export async function loadStagedRows(
  stagedId: string,
  mounted: () => boolean,
): Promise<{ rows: Row[]; columns: string[] } | null> {
  try {
    const res = await getStagedDataset(stagedId);
    if (!mounted()) return null;
    if (res.rows.length > 0) {
      const rows = res.rows as Row[];
      return { rows, columns: res.columns.length > 0 ? res.columns : Object.keys(rows[0] ?? {}) };
    }
  } catch {
    // Falls through to the toast: the wizard keeps its own inputs.
  }
  if (mounted()) toast.error(msg("submit.v2.inputs.staged_error"));
  return null;
}

export interface InputsDataState {
  /** Rows to rebuild cases from when the user re-picks columns. */
  rows: Row[];
  loading: boolean;
  /** Progress of the running load; null when nothing loads. */
  wait: Wait | null;
  heldOut: HeldOutCounts;
  libraryOpen: boolean;
  setLibraryOpen: (open: boolean) => void;
  handleFileUpload: (e: React.ChangeEvent<HTMLInputElement>) => Promise<void>;
  handlePickDataset: (dataset: DatasetSummary) => Promise<void>;
  /** Each table column's Input / Output / Ignore role. */
  roles: Record<string, ColumnRole>;
  setColumnRole: (column: string, role: ColumnRole) => void;
  clear: () => void;
}

/**
 * Step 2's data flow: loads a table (upload, library or connector import)
 * and keeps the cases in the inputs slice in step with the column roles the
 * user (or the wizard's agent) picks.
 */
export function useInputsData(ctx: WizardV2Context): InputsDataState {
  const { state, patchInputs } = ctx;
  const { inputs } = state;

  const [rows, setRows] = React.useState<Row[]>(() => {
    if (rowsCache && rowsCache.key === cacheKey(inputs)) return rowsCache.rows;
    return casesToRows(inputs.cases);
  });
  // The load on screen; the kind and size give its time estimate, and each load has its own number.
  const [source, setSource] = React.useState<{
    kind: "upload" | "library";
    size?: number;
    seq: number;
  }>({ kind: "upload", seq: 0 });
  const [loading, setLoading] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const wait = useWait({
    key: `submit-inputs-${source.kind}`,
    active: loading,
    subject: source.seq,
    failed,
    size: source.size,
  });
  // Only the newest load may land: a slow first file must not replace the second.
  const loadSeq = React.useRef(0);
  const [libraryOpen, setLibraryOpen] = React.useState(false);

  // A fresh table replaces the cases outright and takes the classic default
  // roles (the last column the output), so the step is never empty.
  const load = React.useCallback(
    (data: LoadedData) => {
      const columns = data.columns;
      rowsCache = null;
      setRows(data.rows);
      const roles: Record<string, ColumnRole> = {};
      columns.forEach((c, idx) => {
        roles[c] = defaultRoleFor(idx, columns.length);
      });
      const slice: Partial<InputsSlice> = {
        datasetLabel: data.label,
        stagedDatasetId: null,
        sourceDatasetId: null,
        columns,
        sampleRows: data.rows.slice(0, SAMPLE_ROWS),
        rowCount: data.rows.length,
        rationale: "",
        ...inputsFromRoles(columns, roles, data.rows),
      };
      patchInputs(slice);
      rowsCache = { key: cacheKey(slice as InputsSlice), rows: data.rows };
    },
    [patchInputs],
  );

  const handleFileUpload = React.useCallback(
    async (e: React.ChangeEvent<HTMLInputElement>) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (!file) return;
      const seq = ++loadSeq.current;
      setSource({ kind: "upload", size: file.size, seq });
      setFailed(false);
      setLoading(true);
      try {
        const parsed = await parseDatasetFile(file);
        if (seq !== loadSeq.current) return;
        load({
          rows: parsed.rows as Row[],
          columns: parsed.columns,
          label: file.name,
        });
      } catch {
        if (seq !== loadSeq.current) return;
        setFailed(true);
        toast.error(msg("submit.dataset.file_error"));
      } finally {
        if (seq === loadSeq.current) setLoading(false);
      }
    },
    [load],
  );

  const handlePickDataset = React.useCallback(
    async (dataset: DatasetSummary) => {
      setLibraryOpen(false);
      const seq = ++loadSeq.current;
      setSource({ kind: "library", seq });
      setFailed(false);
      setLoading(true);
      try {
        const res = await getDatasetRows(dataset.id);
        if (seq !== loadSeq.current) return;
        const data = res.rows as Row[];
        load({
          rows: data,
          columns: res.columns.length > 0 ? res.columns : Object.keys(data[0] ?? {}),
          label: dataset.name,
        });
      } catch {
        if (seq !== loadSeq.current) return;
        setFailed(true);
        toast.error(msg("submit.dataset.file_error"));
      } finally {
        if (seq === loadSeq.current) setLoading(false);
      }
    },
    [load],
  );

  const roles = React.useMemo(
    () => columnRoles(inputs.columns, inputs.inputFields, inputs.expectedField),
    [inputs.columns, inputs.inputFields, inputs.expectedField],
  );

  const setColumnRole = React.useCallback(
    (column: string, role: ColumnRole) => {
      // The rows can still hold an earlier table after a library pick.
      const table = inputs.sourceDatasetId ? [] : rows;
      patchInputs(inputsFromRoles(inputs.columns, withColumnRole(roles, column, role), table));
    },
    [inputs.columns, inputs.sourceDatasetId, roles, rows, patchInputs],
  );

  const clear = React.useCallback(() => {
    // A load that still runs must not fill the table again.
    loadSeq.current++;
    setFailed(true);
    setLoading(false);
    rowsCache = null;
    setRows([]);
    patchInputs({
      mode: null,
      cases: [],
      stagedDatasetId: null,
      sourceDatasetId: null,
      datasetLabel: null,
      columns: [],
      sampleRows: [],
      rowCount: 0,
      inputFields: [],
      expectedField: null,
      rationale: "",
    });
  }, [patchInputs]);

  const total = inputsRowCount(inputs);
  const heldOut = React.useMemo(
    () => heldOutCounts(total, inputs.split, inputs.mode),
    [total, inputs.split, inputs.mode],
  );

  // A library pick lands as a reference with no rows; fetch its first rows
  // once so the step can preview them. A failed fetch leaves the columns only.
  const { sourceDatasetId, sampleRows } = inputs;
  const needsPreview = !!sourceDatasetId && sampleRows.length === 0;
  React.useEffect(() => {
    if (!needsPreview || !sourceDatasetId) return;
    let live = true;
    getDatasetRows(sourceDatasetId)
      .then((res) => {
        if (live && res.rows.length > 0)
          patchInputs({ sampleRows: (res.rows as Row[]).slice(0, SAMPLE_ROWS) });
      })
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [needsPreview, sourceDatasetId, patchInputs]);

  return {
    rows,
    loading,
    wait,
    heldOut,
    libraryOpen,
    setLibraryOpen,
    handleFileUpload,
    handlePickDataset,
    roles,
    setColumnRole,
    clear,
  };
}
