"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";

/** What a rewind with files changes on the disk. */
interface FileChanges {
  files: ReadonlyArray<{ path: string; kind: "changed" | "deleted" | "restored" }>;
  /** How many files change; `files` can hold only the first ones. */
  total: number;
  /** Files with edits that the chat did not make. */
  otherEdits: readonly string[];
}

const LIST_CLASS = "max-h-40 overflow-y-auto rounded-md border p-2 text-xs";

function ChangedFiles({ files, total, otherEdits }: FileChanges) {
  return (
    <div className="flex flex-col gap-3 text-sm">
      {total > 0 && (
        <div className="flex flex-col gap-1">
          <p>{formatMsg("local_engine.rewind.files", { count: total })}</p>
          <ul className={LIST_CLASS}>
            {files.map(({ path, kind }) => (
              <li key={path} className="flex items-baseline justify-between gap-3">
                <bdi dir="ltr" className="min-w-0 break-all font-mono">
                  {path}
                </bdi>
                <span className="shrink-0 text-muted-foreground">
                  {msg(`local_engine.rewind.${kind}`)}
                </span>
              </li>
            ))}
            {total > files.length && (
              <li className="text-muted-foreground">
                {formatMsg("local_engine.rewind.more", { count: total - files.length })}
              </li>
            )}
          </ul>
        </div>
      )}
      {otherEdits.length > 0 && (
        <div className="flex flex-col gap-1 text-destructive">
          <p>
            {formatMsg("local_engine.rewind.other_edits", { action: msg("agent.rewind.with_files") })}
          </p>
          <ul className={LIST_CLASS}>
            {otherEdits.map((path) => (
              <li key={path}>
                <bdi dir="ltr" className="break-all font-mono">
                  {path}
                </bdi>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/**
 * Asks before "Edit from here" takes turns out of the chat.
 *
 * Args:
 *   files: The rewind can undo the file changes too; false leaves that choice and its note out.
 *   changes: The files that change, when the chat can name them.
 *   again: The files changed after the user confirmed, so the dialog asks again.
 *   onConfirm: Runs the rewind; true also undoes the file changes.
 */
export function RewindDialog({
  open,
  files = false,
  changes,
  again = false,
  onConfirm,
  onClose,
}: {
  open: boolean;
  files?: boolean;
  changes?: FileChanges;
  again?: boolean;
  onConfirm: (restoreFiles: boolean) => void;
  onClose: () => void;
}) {
  const cancelRef = React.useRef<HTMLButtonElement>(null);
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        className="w-[min(28rem,92vw)] max-w-[min(28rem,92vw)] sm:max-w-md"
        onOpenAutoFocus={(event) => {
          // The turns do not come back, so Enter must not confirm.
          event.preventDefault();
          cancelRef.current?.focus();
        }}
        // The composer takes the focus after a confirm; a message that leaves cannot have it.
        onCloseAutoFocus={(event) => event.preventDefault()}
      >
        <DialogTitleRow
          title={msg("agent.rewind.title")}
          description={
            files
              ? `${msg("agent.rewind.body")} ${formatMsg("agent.rewind.files_note", {
                  action: msg("agent.rewind.with_files"),
                })}`
              : msg("agent.rewind.body")
          }
        />
        {again && (
          <p role="alert" className="text-sm text-destructive">
            {msg("local_engine.rewind.look_again")}
          </p>
        )}
        {files && changes && <ChangedFiles {...changes} />}
        <DialogFooter>
          <Button ref={cancelRef} variant="outline" onClick={onClose}>
            {msg("shared.agent.cancel")}
          </Button>
          {files && (
            <Button variant="destructive" onClick={() => onConfirm(true)}>
              {msg("agent.rewind.with_files")}
            </Button>
          )}
          <Button onClick={() => onConfirm(false)}>{msg("agent.rewind.keep_files")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
