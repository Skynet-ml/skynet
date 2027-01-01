"use client";

import * as React from "react";

import { DatasetPickerDialog } from "@/features/datasets";
import { ImportFromMenu } from "@/features/connectors";
import { Books, Trash, UploadSimple } from "@/shared/ui/icons";
import { Badge } from "@/shared/ui/primitives/badge";
import { Button } from "@/shared/ui/primitives/button";
import { SkeletonStatus } from "@/shared/ui/rows-skeleton";
import { Bone } from "@/shared/ui/skeleton";
import { Spinner } from "@/shared/ui/spinner";
import { DATASET_UPLOAD_ACCEPT } from "@/shared/lib/parse-dataset";
import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";
import { cn } from "@/shared/lib/utils";
import { WaitProgress } from "@/shared/ui/wait-progress";

import { useInputsData } from "../../hooks/use-inputs-data";
import { useWizardV2 } from "../../hooks/use-unified-wizard";
import { inputsRowCount } from "../../lib/wizard-v2";
import { AgentFieldLock } from "./AgentFieldLock";
import { v2Msg } from "./ArtifactConfirmCard";
import { InputsColumnsCard } from "./InputsColumnsCard";
import { StepFrame } from "./StepFrame";
import { WizardScreen } from "./WizardScreen";

type MessageParams = Record<string, string | number>;

// The wizard fields the setup agent writes on the roles and split card.
const INPUTS_FIELDS = [
  "data_mode",
  "split_fractions",
  "shuffle",
  "seed",
  "input_fields",
  "expected_field",
] as const;

/** The columns card while the table loads: its heading and a role for each column. */
function ColumnsCardBones() {
  return (
    <div className="rounded-2xl border border-border/60 bg-background/70">
      <div className="flex flex-col gap-2 border-b border-border/40 px-4 py-3">
        <Bone className="h-3.5 w-32" />
        <Bone className="h-3 w-56 max-w-full" />
      </div>
      <div className="flex flex-col gap-3 px-4 py-4">
        {["w-24", "w-32", "w-20"].map((width) => (
          <div key={width} className="flex items-center justify-between gap-3">
            <Bone className={cn("h-3.5", width)} />
            <Bone className="h-11 w-44 lg:h-8" />
          </div>
        ))}
      </div>
    </div>
  );
}

/**
 * Step 2, Inputs: bring a table (upload, library or connector import). Once
 * it is loaded, each column gets an Input / Output / Ignore role (the last
 * column preselected as the Output) and the split sits right below. The step is
 * done once the roles are valid. A single-answer task skips the step: its one
 * input is the question itself.
 */
export function InputsStep() {
  const ctx = useWizardV2();
  const { state, patchInputs, guided, stepIssue } = ctx;
  const inputs = state.inputs;
  const data = useInputsData(ctx);
  const t = (key: string, params?: MessageParams) => v2Msg(key, guided, params);
  const fmt = (n: number) => new Intl.NumberFormat(getActiveIntlLocale()).format(n);

  const hasData = inputsRowCount(inputs) > 0;
  const fromTable = inputs.datasetLabel !== null || !!inputs.sourceDatasetId;

  const uploadIcon = (
    <UploadSimple
      className="mx-auto mb-3 size-9 text-muted-foreground transition-colors duration-300 group-hover:text-primary/70"
      aria-hidden="true"
    />
  );

  return (
    <StepFrame title={t("submit.v2.inputs.title")}>
      <div className="flex flex-col gap-5 px-4 py-5 sm:px-6 sm:py-6">
        <WizardScreen active className="flex flex-col gap-4">
          <section
            aria-labelledby="v2-inputs-source-title"
            className="flex flex-col gap-4 rounded-2xl border border-border/60 bg-background/70 px-4 py-4"
          >
            <div className="flex items-center justify-between gap-3">
              <h4 id="v2-inputs-source-title" className="text-sm font-semibold text-foreground">
                {t("submit.v2.inputs.source.title")}
              </h4>
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  onClick={() => data.setLibraryOpen(true)}
                  aria-label={t("submit.v2.inputs.source.library")}
                  className="text-muted-foreground hover:text-foreground size-11 lg:size-8"
                >
                  <Books className="size-4" aria-hidden="true" />
                </Button>
                <ImportFromMenu
                  variant="ghost"
                  size="icon"
                  onImported={(dataset) => void data.handlePickDataset(dataset)}
                  className="size-11 lg:size-8"
                />
                {hasData && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    onClick={data.clear}
                    aria-label={t("submit.v2.inputs.source.clear")}
                    className="text-muted-foreground hover:text-foreground size-11 lg:size-8"
                  >
                    <Trash className="size-4" aria-hidden="true" />
                  </Button>
                )}
              </div>
            </div>

            <label
              className={cn(
                "group relative block cursor-pointer rounded-xl border-2 border-dashed text-center transition-colors duration-200 focus-within:ring-2 focus-within:ring-ring",
                fromTable ? "p-4" : "p-6 hover:border-primary-fill/50 hover:bg-muted/30 sm:p-8",
              )}
            >
              {data.loading ? (
                <Spinner
                  name="submit-inputs-file"
                  className="mx-auto mb-3 size-9 text-primary"
                  idle={uploadIcon}
                />
              ) : (
                uploadIcon
              )}
              <p
                className="max-w-full truncate px-4 text-sm font-medium"
                title={inputs.datasetLabel ?? undefined}
              >
                {inputs.datasetLabel ?? t("submit.v2.inputs.source.upload")}
              </p>
              {fromTable && (
                <Badge variant="secondary" size="sm" className="mt-2">
                  {t("submit.v2.inputs.source.loaded", {
                    rows: fmt(inputs.rowCount),
                    cols: fmt(inputs.columns.length),
                  })}
                </Badge>
              )}
              <input
                type="file"
                accept={DATASET_UPLOAD_ACCEPT}
                className="sr-only"
                onChange={data.handleFileUpload}
              />
            </label>
            <WaitProgress
              className="mx-auto"
              wait={data.wait}
              label={t("datasets.detail.rows_loading")}
            />
          </section>

          {data.loading && !hasData && data.wait === null && (
            <SkeletonStatus label={t("datasets.detail.rows_loading")}>
              <ColumnsCardBones />
            </SkeletonStatus>
          )}

          {hasData && (
            <AgentFieldLock fields={INPUTS_FIELDS}>
              <InputsColumnsCard
                inputs={inputs}
                data={data}
                patchInputs={patchInputs}
                issue={stepIssue("inputs")}
                guided={guided}
              />
            </AgentFieldLock>
          )}
        </WizardScreen>

        <DatasetPickerDialog
          open={data.libraryOpen}
          onOpenChange={data.setLibraryOpen}
          onPick={(dataset) => void data.handlePickDataset(dataset)}
        />
      </div>
    </StepFrame>
  );
}
