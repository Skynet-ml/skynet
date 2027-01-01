"use client";

import * as React from "react";

import { isKnownEngineChat, onEngineChats } from "@/features/local-engine/chats";
import type { GuestMessage } from "@/features/local-engine/types";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { MediaUrlContext } from "@/shared/ui/agent/media-attachments";
import { SentAttachments } from "@/shared/ui/agent/sent-attachments";
import { UserPlus } from "@/shared/ui/icons";
import { RemovableRow, RowList, RowPresence } from "@/shared/ui/list-motion";
import { Button } from "@/shared/ui/primitives/button";

import { useGuestLink } from "../hooks/use-guest-link";
import { resolveChatMediaUrl } from "../lib/chat-media";
import { engineFile } from "../lib/engine-media";
import { guestLinkText } from "../lib/guest-link-text";
import { StopGuestLink } from "./StopGuestLink";

/** A message that the guest proposes. Nothing reaches the agent before the user sends it. */
function ProposedMessage({
  message,
  guest,
  busy,
  onSend,
  onDismiss,
}: {
  message: GuestMessage;
  guest: string;
  busy: boolean;
  onSend: () => void;
  onDismiss: () => void;
}) {
  const maySend = usePairedMay("POST /local/engine/v1/guestLinks/send");
  // Each update gives new objects, and a new list of files would load the images again.
  const filesKey = JSON.stringify(message.files);
  const media = React.useMemo(
    () => (JSON.parse(filesKey) as GuestMessage["files"]).map((file) => ({ ...engineFile(file), url: "" })),
    [filesKey],
  );
  const label = msg("guest_link.waiting", { name: guest });
  return (
    <div role="group" aria-label={label} className="flex min-w-0 flex-col gap-1.5 border-t border-border/60 py-2">
      <p dir="auto" className="text-xs text-muted-foreground">
        {label}
      </p>
      {message.text && (
        <p dir="auto" className="max-h-40 overflow-y-auto whitespace-pre-wrap text-sm [overflow-wrap:anywhere]">
          {message.text}
        </p>
      )}
      {media.length > 0 && (
        <MediaUrlContext.Provider value={resolveChatMediaUrl}>
          <SentAttachments media={media} files={[]} />
        </MediaUrlContext.Provider>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button type="button" size="xs" variant="ghost" disabled={busy || !maySend} onClick={onDismiss}>
          {msg("guest_link.dismiss")}
        </Button>
        <Button type="button" size="xs" disabled={busy || !maySend} onClick={onSend}>
          {msg("guest_link.send")}
        </Button>
      </div>
    </div>
  );
}

function Strip({ chatId, className }: { chatId: string; className?: string }) {
  const guest = useGuestLink(chatId);
  const link = guest.state?.link ?? null;
  return (
    <div className={className}>
      <RowPresence>
        {link && (
          <RemovableRow
            as="section"
            key="strip"
            aria-label={msg("guest_link.title")}
            className="mb-1.5 flex flex-col rounded-soft border border-border/60 bg-background px-3 py-1.5"
          >
            <div className="flex min-h-7 items-center gap-2 text-xs">
              <UserPlus className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
              <span dir="auto" role="status" className="min-w-0 flex-1 truncate">
                {guestLinkText(link)}
              </span>
              <StopGuestLink size="xs" busy={guest.busy} onStop={() => guest.close(link.id)} />
            </div>
            <RowList>
              {link.waiting.map((message) => (
                <RemovableRow key={message.id}>
                  <ProposedMessage
                    message={message}
                    guest={link.guestName ?? msg("guest_link.guest")}
                    busy={guest.busy}
                    onSend={() => void guest.send(message.id)}
                    onDismiss={() => void guest.dismiss(message.id)}
                  />
                </RemovableRow>
              ))}
            </RowList>
          </RemovableRow>
        )}
      </RowPresence>
    </div>
  );
}

/** Above the composer: who follows this chat through a guest link, and the messages that wait for the user. */
export function GuestStrip({ chatId, className }: { chatId: string; className?: string }) {
  const known = React.useSyncExternalStore(
    onEngineChats,
    () => isKnownEngineChat(chatId),
    () => false,
  );
  return known ? <Strip chatId={chatId} className={className} /> : null;
}
