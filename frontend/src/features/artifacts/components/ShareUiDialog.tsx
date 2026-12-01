"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { ConfirmDialog } from "@/shared/ui/confirm-dialog";
import { ShareNetwork } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { Input } from "@/shared/ui/primitives/input";

import { listSentShares, shareArtifact, stopShare } from "../lib/api";
import { isShareable, type ArtifactKind, type SentShare } from "../lib/types";
import { libraryErrorText } from "./LibraryList";

// The owner never sees "declined": the API shows a decline as pending (SKY-1057).
function shareStatusLabel(status: string): string {
  switch (status) {
    case "pending":
      return msg("artifacts.share.status.pending");
    case "accepted":
      return msg("artifacts.share.status.accepted");
    default:
      return msg("artifacts.share.status.stopped");
  }
}

/**
 * The header's Share control (SKY-1057). It sends the artifact's newest code
 * and manifest to a Skynet account by email, and lists the sent shares with
 * Stop for a pending one. Only UI kinds show it.
 */
export function ShareUiButton({ artifactId, kind }: { artifactId: string; kind: ArtifactKind | null }) {
  const [open, setOpen] = React.useState(false);
  const [email, setEmail] = React.useState("");
  const [pending, setPending] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  const [sent, setSent] = React.useState<readonly SentShare[]>([]);
  const refresh = React.useCallback(() => {
    void listSentShares(artifactId).then(setSent, () => undefined);
  }, [artifactId]);
  React.useEffect(() => {
    if (open) refresh();
  }, [open, refresh]);
  if (!kind || !isShareable(kind)) return null;
  const send = async () => {
    setPending(true);
    setStatus(null);
    try {
      await shareArtifact(artifactId, email.trim());
      // The answer is the same for an email with no account, so the text does not say who got it.
      setStatus(msg("artifacts.share.sent"));
      setEmail("");
      refresh();
    } catch (error) {
      setStatus(libraryErrorText(error));
    } finally {
      setPending(false);
    }
  };
  const stop = async (shareId: string) => {
    try {
      await stopShare(shareId);
      refresh();
    } catch (error) {
      setStatus(libraryErrorText(error));
    }
  };
  return (
    <>
      <Button
        variant="ghost"
        size="icon-sm"
        aria-label={msg("artifacts.share.open")}
        onClick={() => {
          setStatus(null);
          setOpen(true);
        }}
      >
        <ShareNetwork aria-hidden />
      </Button>
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={msg("artifacts.share.title")}
        description={msg("artifacts.share.description")}
        confirmLabel={msg("artifacts.share.send")}
        cancelLabel={msg("artifacts.library.close")}
        onConfirm={() => void send()}
        pending={pending}
        confirmDisabled={!email.includes("@")}
      >
        <Input
          type="email"
          dir="ltr"
          aria-label={msg("artifacts.share.email")}
          placeholder={msg("artifacts.share.email")}
          value={email}
          maxLength={255}
          onChange={(e) => setEmail(e.target.value)}
        />
        {status && (
          <p role="status" className="text-sm text-muted-foreground">
            {status}
          </p>
        )}
        {sent.length > 0 && (
          <ul aria-label={msg("artifacts.share.sent_list")} className="flex flex-col gap-1 text-sm">
            {sent.map((share) => (
              <li key={share.id} data-share={share.id} className="flex items-center gap-2">
                <bdi dir="ltr" className="min-w-0 flex-1 truncate">
                  {share.recipient_email}
                </bdi>
                <span className="shrink-0 text-xs text-muted-foreground">
                  {formatMsg("artifacts.share.version", { n: share.version_number })} · {shareStatusLabel(share.status)}
                </span>
                {share.status === "pending" && (
                  <Button variant="ghost" size="xs" onClick={() => void stop(share.id)}>
                    {msg("artifacts.share.stop")}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
      </ConfirmDialog>
    </>
  );
}
