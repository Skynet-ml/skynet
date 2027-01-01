"use client";

import * as React from "react";

import { useBroadcastOn } from "@/features/broadcast-mode";
import { wakeLabel } from "@/features/organise-chats/wake-label";
import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { CopyButton } from "@/shared/ui/copy-button";
import { InlineErrorRow } from "@/shared/ui/inline-error-row";
import { Button } from "@/shared/ui/primitives/button";
import { RetryIconButton } from "@/shared/ui/retry-icon-button";
import { Bone } from "@/shared/ui/skeleton";

import { useGuestLink } from "../hooks/use-guest-link";
import { guestLinkEnded, guestLinkText } from "../lib/guest-link-text";
import { StopGuestLink } from "./StopGuestLink";

function LiveLink({ chatId }: { chatId: string }) {
  const guest = useGuestLink(chatId);
  const mayCreate = usePairedMay("POST /local/engine/v1/guestLinks/create");
  const covered = useBroadcastOn();
  // The engine gives the address once and keeps only its hash.
  const [url, setUrl] = React.useState<string | null>(null);
  const { state } = guest;
  if (guest.failed)
    return (
      <InlineErrorRow
        message={msg("guest_link.error.load")}
        action={<RetryIconButton label={msg("notifications.retry")} onClick={guest.retry} />}
      />
    );
  if (!state) return <Bone className="h-8 w-40" />;
  const { enabled, link } = state;
  if (!enabled) return <p className="text-xs text-muted-foreground">{msg("guest_link.off")}</p>;
  const waits = link !== null && link.waiting.length > 0;
  return (
    <>
      {link && (
        <p role="status" dir="auto" className="text-xs text-muted-foreground">
          {guestLinkText(link)}
          {!guestLinkEnded(link) && ` · ${msg("guest_link.until", { time: wakeLabel(link.expiresAt) })}`}
        </p>
      )}
      {url && link && (
        <div className="flex min-w-0 flex-col gap-1">
          <p className="text-xs text-pretty">{msg("guest_link.once")}</p>
          <div dir="ltr" className="flex min-w-0 items-center gap-2 border border-border/60 py-1 ps-3 pe-1">
            <code className="min-w-0 flex-1 truncate text-xs">{covered ? msg("broadcast_mode.hidden") : url}</code>
            <CopyButton
              text={url}
              ariaLabel={msg("outside_apps.copy", { name: msg("guest_link.address") })}
              copiedAriaLabel={msg("outside_apps.copied")}
            />
          </div>
        </div>
      )}
      {link && (
        <p className="text-xs text-muted-foreground">
          {msg(waits ? "guest_link.error.waiting" : "guest_link.replace_hint")}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={guest.busy || waits || !mayCreate}
          onClick={() => {
            setUrl(null);
            void guest.create().then((made) => made && setUrl(made.value.url));
          }}
        >
          {msg(link ? "guest_link.create_again" : "guest_link.create")}
        </Button>
        {link && (
          <StopGuestLink
            size="sm"
            busy={guest.busy}
            onStop={() => {
              setUrl(null);
              return guest.close(link.id);
            }}
          />
        )}
      </div>
    </>
  );
}

/** The two ways to share a chat of this computer: a live link for one guest, and a copy on the web. */
export function GuestLinkPanel({ chatId }: { chatId: string }) {
  return (
    <div className="flex min-h-0 flex-col divide-y divide-border/40 overflow-y-auto">
      <section className="flex min-w-0 flex-col gap-3 px-4 py-4 sm:px-6">
        <div className="flex flex-col gap-0.5">
          <h3 className="text-sm! font-medium!">{msg("guest_link.title")}</h3>
          <p className="text-xs text-pretty text-muted-foreground">{msg("guest_link.body")}</p>
        </div>
        <LiveLink chatId={chatId} />
      </section>
      <section className="flex flex-col gap-0.5 px-4 py-4 sm:px-6">
        <h3 className="text-sm! font-medium!">{msg("guest_link.copy_title")}</h3>
        <p className="text-xs text-pretty text-muted-foreground">{msg("guest_link.copy_body")}</p>
      </section>
    </div>
  );
}
