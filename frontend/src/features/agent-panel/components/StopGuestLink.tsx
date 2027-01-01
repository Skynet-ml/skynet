"use client";

import * as React from "react";

import { usePairedMay } from "@/shared/hooks/use-paired-may";
import { msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { Button } from "@/shared/ui/primitives/button";

/** Ends a guest link after a question, because the guest loses the chat at once. */
export function StopGuestLink({
  size,
  busy,
  onStop,
}: {
  size: "xs" | "sm";
  busy: boolean;
  onStop: () => Promise<unknown>;
}) {
  const mayClose = usePairedMay("POST /local/engine/v1/guestLinks/close");
  const [asking, setAsking] = React.useState(false);
  return (
    <>
      <Button type="button" size={size} variant="ghost" disabled={busy || !mayClose} onClick={() => setAsking(true)}>
        {msg("guest_link.stop")}
      </Button>
      <ConfirmDialog
        open={asking}
        onOpenChange={setAsking}
        title={msg("guest_link.stop_title")}
        description={msg("guest_link.stop_body")}
        confirmLabel={msg("guest_link.stop")}
        cancelLabel={msg("phone_access.cancel")}
        variant="danger"
        pending={busy}
        pendingName="guest-link"
        onConfirm={() => void onStop().then((done) => done && setAsking(false))}
      />
    </>
  );
}
