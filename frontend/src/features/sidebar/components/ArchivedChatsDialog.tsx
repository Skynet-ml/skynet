"use client";

import * as React from "react";
import { toast } from "react-toastify";

import { type ConversationList } from "@/features/agent-panel";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { offerUndo } from "@/shared/lib/undo-action";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { RemovableRow, RowList } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";

type ChatRow = React.ComponentProps<typeof ConversationList>["conversations"][number];

/** Say that a chat went to the archive, with a button that takes it back. */
export function toastArchived(undo: () => void) {
  offerUndo(undo);
  toast.success(({ closeToast }) => (
    <span className="flex w-full items-center gap-3">
      <span className="min-w-0 flex-1">{msg("sidebar.chats.archived")}</span>
      <Button
        type="button"
        variant="outline"
        size="sm"
        className="any-pointer-coarse:min-h-11"
        onClick={() => {
          undo();
          closeToast();
        }}
      >
        {msg("shared_with_me.undo")}
      </Button>
    </span>
  ));
}

/** The chats that the user archived; each one opens or goes back to the chat list. */
export function ArchivedChatsDialog({
  open,
  onOpenChange,
  chats,
  onOpenChat,
  onUnarchive,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  chats: readonly ChatRow[];
  onOpenChat: (id: string) => void;
  onUnarchive: (id: string) => void;
}) {
  const mayChange = usePairedMay("PATCH /agent/conversations/{id}");
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-xl">
        <DialogTitleRow
          title={msg("sidebar.chats.archived_title")}
          description={msg("sidebar.chats.archived_hint")}
        />
        {chats.length === 0 ? (
          <p className="py-6 text-center text-sm text-muted-foreground">
            {msg("sidebar.chats.archived_empty")}
          </p>
        ) : (
          <RowList className="max-h-[60vh] divide-y divide-border/60 overflow-y-auto edge-fade-y">
            {chats.map((chat) => (
              <RemovableRow key={chat.id} className="flex items-center gap-2 py-2 pe-1">
                <button
                  type="button"
                  dir="auto"
                  className="min-w-0 flex-1 cursor-pointer truncate text-start text-sm hover:underline"
                  onClick={() => {
                    onOpenChange(false);
                    onOpenChat(chat.id);
                  }}
                >
                  {chat.title ||
                    msg("auto.features.agent.panel.components.conversationdrawer.untitled")}
                </button>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  disabled={!mayChange}
                  onClick={() => onUnarchive(chat.id)}
                >
                  {msg("sidebar.chats.unarchive")}
                </Button>
              </RemovableRow>
            ))}
          </RowList>
        )}
      </DialogContent>
    </Dialog>
  );
}
