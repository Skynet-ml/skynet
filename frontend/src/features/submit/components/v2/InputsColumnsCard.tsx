"use client";

import * as React from "react";

import { ColumnRoleRow } from "@/shared/ui/column-role-row";
import { Warning } from "@/shared/ui/icons";
import type { SplitFractions, SplitPlan } from "@/shared/types/api";

import type { InputsDataState } from "../../hooks/use-inputs-data";
import { splitSum, tooFewToHoldOut } from "../../lib/inputs-mode";
import { DEFAULT_UNIFIED_SPLIT, inputsRowCount, type InputsSlice } from "../../lib/wizard-v2";
import { SplitSection } from "../steps/SplitSection";
import { v2Msg } from "./ArtifactConfirmCard";

type MessageParams = Record<string, string | number>;

function sameSplit(a: SplitFractions, b: SplitFractions): boolean {
  return (
    Math.abs(a.train - b.train) < 1e-6 &&
    Math.abs(a.val - b.val) < 1e-6 &&
    Math.abs(a.test - b.test) < 1e-6
  );
}

/** One preview cell as text: strings as they are, other values as JSON. */
function cellText(value: unknown): string {
  if (value === null || value === undefined) return "";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * How the data is read, right under the source: each table column is an
 * Input, the Output or ignored (the last column preselected as the Output), then the
 * train / validation / test split. A typed input shows what will be sent.
 * There is no confirm: Continue opens once the roles are valid.
 */
export function InputsColumnsCard({
  inputs,
  data,
  patchInputs,
  issue,
  guided,
}: {
  inputs: InputsSlice;
  data: InputsDataState;
  patchInputs: (p: Partial<InputsSlice>) => void;
  /** An i18n key naming what keeps the step from being done, or null. */
  issue: string | null;
  guided: boolean;
}) {
  const t = (key: string, params?: MessageParams) => v2Msg(key, guided, params);
  const { heldOut } = data;
  const fromTable = inputs.datasetLabel !== null || !!inputs.sourceDatasetId;
  const total = inputsRowCount(inputs);
  // A reference dataset has no cases here; its first rows stand in as the preview.
  const preview = inputs.cases.length === 0 ? inputs.sampleRows : [];

  const suggested = DEFAULT_UNIFIED_SPLIT;
  const [manual, setManual] = React.useState(() => !sameSplit(inputs.split, suggested));
  const splitPlan: SplitPlan = {
    fractions: inputs.split,
    shuffle: inputs.shuffle,
    seed: 0,
    counts: { train: heldOut.train, val: heldOut.val, test: heldOut.test },
    engine: null,
    rationale: [],
  };
  const splitControls = {
    splitPlan,
    splitMode: manual ? ("manual" as const) : ("auto" as const),
    setSplitMode: (mode: "auto" | "manual") => {
      setManual(mode === "manual");
      if (mode === "auto") patchInputs({ split: { ...suggested } });
    },
    profileLoading: false,
    split: inputs.split,
    updateSplit: (field: keyof SplitFractions, value: string) => {
      const n = Number(value);
      if (Number.isFinite(n)) patchInputs({ split: { ...inputs.split, [field]: n } });
    },
    splitSum: splitSum(inputs.split),
  };

  return (
    <div className="flex flex-col gap-4">
      <section
        aria-labelledby="v2-inputs-columns-title"
        className="rounded-2xl border border-border/60 bg-background/70"
      >
        <div className="flex flex-col gap-1 border-b border-border/40 px-4 py-3">
          <h4 id="v2-inputs-columns-title" className="text-sm font-semibold text-foreground">
            {t("submit.v2.inputs.confirm.title")}
          </h4>
          <p className="text-xs text-muted-foreground" dir="auto" aria-live="polite">
            {inputs.rationale.trim() ||
              t(fromTable ? "submit.v2.inputs.roles.hint" : "submit.v2.inputs.single.preview_label")}
          </p>
        </div>

        <div className="flex flex-col gap-3 px-4 py-4">
          {fromTable
            ? inputs.columns.map((col) => (
                <ColumnRoleRow
                  key={col}
                  column={col}
                  role={data.roles[col] ?? "ignore"}
                  onChangeRole={(role) => data.setColumnRole(col, role)}
                />
              ))
            : inputs.cases[0] && (
                <pre
                  className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-xl border border-border bg-muted/30 px-3 py-2 font-mono text-xs"
                  dir="ltr"
                >
                  {JSON.stringify(inputs.cases[0].input, null, 2)}
                </pre>
              )}

          {fromTable && preview.length > 0 && (
            <div className="flex flex-col gap-1.5">
              <p className="text-xs text-muted-foreground">
                {t("submit.v2.inputs.preview.first_rows", { count: preview.length })}
              </p>
              <div className="max-h-48 overflow-auto rounded-xl border border-border bg-muted/30">
                <table data-preview="reference" className="w-full text-xs">
                  <thead>
                    <tr>
                      {inputs.columns.map((col) => (
                        <th key={col} dir="auto" className="px-2 py-1 text-start font-medium">
                          {col}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {preview.map((row, i) => (
                      <tr key={i} className="border-t border-border/40">
                        {inputs.columns.map((col) => (
                          <td
                            key={col}
                            dir="auto"
                            className="max-w-48 truncate px-2 py-1 font-mono text-start"
                          >
                            {cellText(row[col])}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {issue && (
            <p className="text-xs text-amber-700 dark:text-amber-400" aria-live="polite">
              {t(issue)}
            </p>
          )}
        </div>
      </section>

      {tooFewToHoldOut(total, inputs.mode) && (
        <p
          role="note"
          data-notice="not-held-out"
          className="flex items-start gap-2 rounded-xl border border-[var(--warning-border)] bg-[var(--warning-dim)] px-4 py-3 text-xs text-[var(--warning)]"
        >
          <Warning className="mt-px size-3.5 shrink-0" aria-hidden="true" />
          <span>{t("optimization.reward.not_held_out")}</span>
        </p>
      )}

      {inputs.mode === "pairs" && total > 0 && (
        <SplitSection w={splitControls} totalRows={total} />
      )}
    </div>
  );
}
