"use client";

import { screenText } from "@/shared/lib/screen-texts";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import type { AskDialogProps } from "../types";

const text = screenText("desktop_behaviour");

export function DeleteChatDialog({ title, ...dialog }: AskDialogProps & { title: string }) {
  return (
    <ConfirmDialog
      {...dialog}
      variant="danger"
      title={
        <span dir="auto" className="break-words">
          {text("delete_title", { title })}
        </span>
      }
      description={text("delete_text")}
      confirmLabel={text("delete_confirm")}
      cancelLabel={text("cancel")}
    />
  );
}

/** Opens only for a terminal in which a program runs. */
export function CloseTerminalDialog({ command, ...dialog }: AskDialogProps & { command: string }) {
  return (
    <ConfirmDialog
      {...dialog}
      variant="danger"
      title={text("terminal_title")}
      description={text("terminal_text")}
      confirmLabel={text("terminal_confirm")}
      cancelLabel={text("cancel")}
    >
      <code
        dir="ltr"
        className="block [overflow-wrap:anywhere] bg-muted px-3 py-2 text-start text-xs"
      >
        {command}
      </code>
    </ConfirmDialog>
  );
}
