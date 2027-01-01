"use client";

import { msg } from "@/shared/lib/messages";
import * as React from "react";

import { BackLink } from "@/shared/ui/back-link";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Play, Trash } from "@/shared/ui/icons";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { InlineWarningRow } from "@/shared/ui/inline-warning-row";
import { LazyCodeEditor } from "@/shared/ui/lazy-code-editor";
import { Button } from "@/shared/ui/primitives/button";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import type { FileActions, WorkflowFile } from "../types";
import { IconAction, Problems } from "./parts";

/** Text that is not saved, and the saved text it started from. */
export interface FileDraft {
  base: string;
  source: string;
}

/** Write one workflow file. The draft lives above, so it stays when the user opens another item. */
export function FileView({
  file,
  draft,
  setDraft,
  refused,
  actions,
  onStart,
  onBack,
}: {
  file: WorkflowFile;
  draft: FileDraft | undefined;
  setDraft: (draft: FileDraft | undefined) => void;
  /** Why the last save was refused. */
  refused: WorkflowFile["problems"];
  actions: FileActions;
  /** Starts a workflow of this file. */
  onStart: () => void;
  onBack: () => void;
}) {
  const [saving, setSaving] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const [deleting, setDeleting] = React.useState(false);
  const maySave = usePairedMay("POST /local/engine/v1/workflows/saveFile");
  const mayStart = usePairedMay("POST /local/engine/v1/workflows/start");
  const source = draft?.source ?? file.source;
  const dirty = draft !== undefined && draft.source !== file.source;
  const moved = dirty && draft.base !== file.source;

  // The user can write on while a save is on its way: that text stays a draft.
  const latest = React.useRef(source);
  React.useEffect(() => {
    latest.current = source;
  });
  const save = async () => {
    if (!dirty || saving) return;
    setSaving(true);
    setFailed(false);
    const saved = await actions.saveFile(file.name, source).catch(() => false);
    setSaving(false);
    setFailed(!saved);
    if (saved) {
      setDraft(latest.current === source ? undefined : { base: source, source: latest.current });
    }
  };

  const state = saving
    ? "saving"
    : dirty
      ? "unsaved"
      : file.problems.length
        ? "saved_broken"
        : "saved";
  return (
    <article className="flex min-h-0 min-w-0 flex-1 flex-col">
      <header className="flex flex-col gap-2 border-b border-border/60 px-4 pt-4 pb-3">
        <BackLink label={msg("workflows.back")} onClick={onBack} />
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          <h2 className="min-w-0 flex-1 text-lg! font-semibold break-all">
            <bdi dir="ltr">{file.name}</bdi>
          </h2>
          <div className="flex items-center gap-1">
            <IconAction
              label={msg("workflows.start_title")}
              icon={Play}
              // The engine runs the saved text, not the draft.
              disabled={dirty || saving || !file.workflows.length || !mayStart}
              onClick={onStart}
            />
            <IconAction
              label={msg("workflows.delete")}
              icon={Trash}
              disabled={saving || !maySave}
              onClick={() => setDeleting(true)}
            />
            <Button
              type="button"
              size="sm"
              className="max-lg:min-h-11"
              disabled={!dirty || saving || !maySave}
              onClick={() => void save()}
            >
              {msg("workflows.save")}
            </Button>
          </div>
        </div>
        <p role="status" className="text-xs text-muted-foreground">
          {msg(`workflows.${state}`)}
        </p>
      </header>
      <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
        {failed &&
          (refused.length ? (
            <InlineErrorRow
              title={msg("workflows.save_refused")}
              message={<Problems problems={refused} />}
            />
          ) : (
            <InlineErrorRow message={msg("workflows.save_failed")} />
          ))}
        {!dirty && file.problems.length > 0 && (
          <InlineErrorRow
            title={msg("workflows.problems")}
            message={<Problems problems={file.problems} />}
          />
        )}
        {moved && (
          <InlineWarningRow
            title={msg("workflows.moved")}
            message={
              <button
                type="button"
                className="cursor-pointer underline underline-offset-4 max-lg:min-h-11"
                onClick={() => setDraft(undefined)}
              >
                {msg("workflows.moved_load")}
              </button>
            }
          />
        )}
        <div
          dir="ltr"
          onKeyDown={(event) => {
            if (event.key.toLowerCase() !== "s" || !(event.metaKey || event.ctrlKey)) return;
            event.preventDefault();
            void save();
          }}
        >
          <LazyCodeEditor
            value={source}
            readOnly={!maySave}
            language="TypeScript"
            height="max(16rem, calc(100svh - 18rem))"
            onChange={(next) => {
              setFailed(false);
              if (next === file.source) setDraft(undefined);
              else setDraft({ base: draft?.base ?? file.source, source: next });
            }}
          />
        </div>
      </div>
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        variant="danger"
        title={msg("workflows.delete_ask")}
        description={msg("workflows.delete_more", { file: file.name })}
        confirmLabel={msg("workflows.delete")}
        cancelLabel={msg("workflows.keep")}
        onConfirm={() => {
          setDraft(undefined);
          actions.deleteFile(file.name);
          setDeleting(false);
        }}
      />
    </article>
  );
}
