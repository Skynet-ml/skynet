"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent, DialogFooter } from "@/shared/ui/primitives/dialog";

/**
 * Asks before "Edit from here" takes turns out of the chat.
 *
 * Args:
 *   files: The rewind can undo the file changes too; false turns that choice off.
 *   onConfirm: Runs the rewind; true also undoes the file changes.
 */
export function RewindDialog({
  open,
  files = false,
  onConfirm,
  onClose,
}: {
  open: boolean;
  files?: boolean;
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
          description={`${msg("agent.rewind.body")} ${formatMsg("agent.rewind.files_note", {
            action: msg("agent.rewind.with_files"),
          })}`}
        />
        <DialogFooter>
          <Button ref={cancelRef} variant="outline" onClick={onClose}>
            {msg("shared.agent.cancel")}
          </Button>
          <Button variant="destructive" disabled={!files} onClick={() => onConfirm(true)}>
            {msg("agent.rewind.with_files")}
          </Button>
          <Button onClick={() => onConfirm(false)}>{msg("agent.rewind.keep_files")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
