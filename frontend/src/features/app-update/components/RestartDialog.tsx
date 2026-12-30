"use client";

import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import type { OpenChat } from "../types";

function ChatList({ title, chats }: { title: string; chats: OpenChat[] }) {
  if (chats.length === 0) return null;
  return (
    <div>
      <p className="font-medium">{title}</p>
      <ul className="mt-1 list-disc space-y-0.5 ps-5 text-muted-foreground">
        {chats.map((chat) => (
          <li key={chat.id} dir="auto" className="break-words">
            {chat.title}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Asks before the restart, and names each chat that it interrupts. */
export function RestartDialog({
  open,
  onOpenChange,
  version,
  chats,
  notes,
  onRestart,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  version: string;
  /** Null when the app could not read the chats. */
  chats: OpenChat[] | null;
  /** What is new, one line for each change. */
  notes: string[];
  onRestart: () => void;
}) {
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      title={msg("app_update.restart_title", { version })}
      description={msg(
        chats === null
          ? "app_update.restart_unknown"
          : chats.length > 0
            ? "app_update.restart_stops"
            : "app_update.restart_safe",
      )}
      confirmLabel={msg("app_update.restart")}
      cancelLabel={msg("app_update.later")}
      onConfirm={onRestart}
    >
      <div className="max-h-[45dvh] space-y-4 overflow-y-auto text-sm">
        <ChatList title={msg("app_update.chats_work")} chats={(chats ?? []).filter((c) => c.state === "works")} />
        <ChatList title={msg("app_update.chats_wait")} chats={(chats ?? []).filter((c) => c.state === "waits")} />
        {notes.length > 0 && (
          <div>
            <p className="font-medium">{msg("app_update.whats_new")}</p>
            <ul className="mt-1 list-disc space-y-0.5 ps-5 text-muted-foreground">
              {notes.map((note) => (
                <li key={note} dir="auto">
                  {note}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </ConfirmDialog>
  );
}
