"use client";

import { useState } from "react";
import { askBeforeArchive, askBeforeUnpin } from "../bridge";
import { ArchiveChatDialog, UnpinChatDialog } from "../components/AskDialogs";

interface Asked {
  id: string;
  title: string;
}

/** Archive and unpin a chat, after a question when the user turned that question on. */
export function useChatQuestions(go: {
  archive: (id: string) => void;
  unpin: (id: string) => void;
}) {
  const [asked, setAsked] = useState<Asked>({ id: "", title: "" });
  // The chat stays after a dialog closes, so the title does not change while it fades out.
  const [open, setOpen] = useState<"archive" | "unpin" | null>(null);
  const ask = (kind: "archive" | "unpin", chat: Asked) => {
    setAsked(chat);
    setOpen(kind);
  };
  const dialog = (kind: "archive" | "unpin") => ({
    title: asked.title,
    open: open === kind,
    onOpenChange: (next: boolean) => setOpen(next ? kind : null),
    onConfirm: () => {
      // A second click while the dialog fades out must not act again.
      if (open === kind) go[kind](asked.id);
      setOpen(null);
    },
  });
  return {
    archive: (chat: Asked) =>
      askBeforeArchive(
        () => ask("archive", chat),
        () => go.archive(chat.id),
      ),
    unpin: (chat: Asked) =>
      askBeforeUnpin(
        () => ask("unpin", chat),
        () => go.unpin(chat.id),
      ),
    questions: (
      <>
        <ArchiveChatDialog {...dialog("archive")} />
        <UnpinChatDialog {...dialog("unpin")} />
      </>
    ),
  };
}
