"use client";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import type { AskDialogProps } from "../types";


export function DeleteChatDialog({ title, ...dialog }: AskDialogProps & { title: string }) {
  return (
    <ConfirmDialog
      {...dialog}
      variant="danger"
      title={
        <span dir="auto" className="break-words">
          {msg("desktop_behaviour.delete_title", { title })}
        </span>
      }
      description={msg("desktop_behaviour.delete_text")}
      confirmLabel={msg("desktop_behaviour.delete_confirm")}
      cancelLabel={msg("desktop_behaviour.cancel")}
    />
  );
}

function MoveChatDialog({
  kind,
  title,
  ...dialog
}: AskDialogProps & { kind: "archive" | "unpin"; title: string }) {
  return (
    <ConfirmDialog
      {...dialog}
      title={
        <span dir="auto" className="break-words">
          {msg(`desktop_behaviour.${kind}_title`, { title })}
        </span>
      }
      description={msg(`desktop_behaviour.${kind}_text`)}
      confirmLabel={msg(`desktop_behaviour.${kind}_confirm`)}
      cancelLabel={msg("desktop_behaviour.cancel")}
    />
  );
}

export const ArchiveChatDialog = (props: AskDialogProps & { title: string }) => (
  <MoveChatDialog kind="archive" {...props} />
);

export const UnpinChatDialog = (props: AskDialogProps & { title: string }) => (
  <MoveChatDialog kind="unpin" {...props} />
);

/** Opens only for a terminal in which a program runs. */
export function CloseTerminalDialog({ command, ...dialog }: AskDialogProps & { command: string }) {
  return (
    <ConfirmDialog
      {...dialog}
      variant="danger"
      title={msg("desktop_behaviour.terminal_title")}
      description={msg("desktop_behaviour.terminal_text")}
      confirmLabel={msg("desktop_behaviour.terminal_confirm")}
      cancelLabel={msg("desktop_behaviour.cancel")}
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
