"use client";

import * as React from "react";

import { engineCall } from "@/features/local-engine";
import { MovedChatDialog } from "@/features/machine-handoff/moved-chat";
import { formatRelativeTime } from "@/shared/lib/formatters";
import { msg } from "@/shared/lib/messages";
import { DialogTitleRow } from "@/shared/ui/dialog-title-row";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { Dialog, DialogContent } from "@/shared/ui/primitives/dialog";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";
import type { LinkedChat } from "@/features/local-engine/types";
import { linkedProblemText } from "../linked-chats";

function chatDetail({ status, needsAnswer, updatedAt, folder }: LinkedChat): string {
  const now = needsAnswer
    ? msg("sidebar.chats.status_waiting")
    : status === "running" || status === "starting"
      ? msg("sidebar.chats.status_working")
      : formatRelativeTime(updatedAt);
  const project = folder.split(/[\\/]/).filter(Boolean).at(-1);
  return project ? `${now} · ${project}` : now;
}

function Chats({ environmentId, name }: { environmentId: string; name: string }) {
  const [chats, setChats] = React.useState<LinkedChat[] | null>(null);
  const [problem, setProblem] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  const [open, setOpen] = React.useState<string | null>(null);
  React.useEffect(() => {
    let current = true;
    setChats(null);
    setProblem(null);
    engineCall<LinkedChat[]>("computerLinks", "chats", environmentId).then(
      (list) => current && setChats(list),
      (error: unknown) => current && setProblem(linkedProblemText(error)),
    );
    return () => {
      current = false;
    };
  }, [environmentId, attempt]);
  if (problem)
    return (
      <InlineErrorRow
        message={problem}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={() => setAttempt((count) => count + 1)} />}
      />
    );
  if (!chats)
    return (
      <div role="status" aria-label={msg("computer_links.chats.loading")} className="flex flex-col gap-3 py-2">
        <Bone className="h-4 w-3/5" />
        <Bone className="h-4 w-2/5" />
        <Bone className="h-4 w-1/2" />
      </div>
    );
  if (chats.length === 0)
    return <p className="py-2 text-sm text-muted-foreground">{msg("computer_links.chats.empty", { name })}</p>;
  return (
    <>
      <ul className="-mx-2 flex max-h-[min(28rem,60dvh)] flex-col overflow-y-auto">
        {chats.map((chat) => (
          <li key={chat.id}>
            <Button
              variant="ghost"
              className="h-auto w-full flex-col items-start gap-0 px-2 py-2"
              onClick={() => setOpen(chat.id)}
            >
              <span dir="auto" className="max-w-full truncate text-sm text-foreground">
                {chat.title.trim() || msg("agent.slash.untitled")}
              </span>
              <span className="max-w-full truncate text-xs font-normal text-muted-foreground">{chatDetail(chat)}</span>
            </Button>
          </li>
        ))}
      </ul>
      {open && (
        <MovedChatDialog
          key={open}
          chatId={open}
          machine={name}
          open
          onOpenChange={(next) => {
            if (next) return;
            setOpen(null);
            setAttempt((count) => count + 1);
          }}
        />
      )}
    </>
  );
}

/** Every chat of a linked computer. The computer answers it live, so nothing of it is stored here. */
export function LinkedChatsDialog({
  environmentId,
  name,
  open,
  onOpenChange,
}: {
  environmentId: string;
  name: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(32rem,92vw)] max-w-[min(32rem,92vw)] sm:max-w-lg">
        <DialogTitleRow
          title={msg("computer_links.chats.title", { name })}
          description={msg("computer_links.chats.description")}
        />
        <Chats environmentId={environmentId} name={name} />
      </DialogContent>
    </Dialog>
  );
}
