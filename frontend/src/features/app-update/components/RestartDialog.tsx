"use client";

import { screenText } from "@/shared/lib/screen-texts";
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
  chats: OpenChat[];
  /** What is new, one line for each change. */
  notes: string[];
  onRestart: () => void;
}) {
  const text = screenText("app_update");
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={onOpenChange}
      title={text("restart_title", { version })}
      description={text(chats.length > 0 ? "restart_stops" : "restart_safe")}
      confirmLabel={text("restart")}
      cancelLabel={text("later")}
      onConfirm={onRestart}
    >
      <div className="max-h-[45dvh] space-y-4 overflow-y-auto text-sm">
        <ChatList title={text("chats_work")} chats={chats.filter((c) => c.state === "works")} />
        <ChatList title={text("chats_wait")} chats={chats.filter((c) => c.state === "waits")} />
        {notes.length > 0 && (
          <div>
            <p className="font-medium">{text("whats_new")}</p>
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
