"use client";

import * as React from "react";

import { formatMsg, msg } from "@/shared/lib/messages";
import { Warning } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";

import { announceLibraryChange } from "../hooks/use-artifacts";
import { ArtifactApiError, acceptShare, declineShare } from "../lib/api";
import type { ReceivedShare } from "../lib/types";
import { libraryErrorText } from "./LibraryList";

/**
 * A notice for one received share (SKY-1057): the sender, the name and a
 * warning, with Accept and Decline. Accept adds the UI to the library and
 * makes no chat. An update share names the new version instead.
 */
export function ShareNotice({ share }: { share: ReceivedShare }) {
  const [pending, setPending] = React.useState(false);
  const [status, setStatus] = React.useState<string | null>(null);
  const answer = async (accept: boolean) => {
    setPending(true);
    setStatus(null);
    try {
      if (accept) {
        const saved = await acceptShare(share.id);
        if (saved.result === "library_full") {
          setStatus(formatMsg("artifacts.library.full", { limit: saved.limit }));
          return;
        }
      } else await declineShare(share.id);
      announceLibraryChange();
    } catch (error) {
      setStatus(libraryErrorText(error));
      // The owner stopped the share or another tab answered it, so a fresh list drops the stale notice.
      if (error instanceof ArtifactApiError && error.status === 404) announceLibraryChange();
    } finally {
      setPending(false);
    }
  };
  const params = { email: share.shared_by, title: share.title, n: share.version_number };
  return (
    <section
      data-share={share.id}
      aria-label={msg("artifacts.share.notice_label")}
      className="flex flex-col gap-2 rounded-lg border border-border/60 bg-muted/40 px-3 py-2 text-sm"
    >
      <p dir="auto" className="text-foreground">
        {formatMsg(share.update ? "artifacts.share.notice_update" : "artifacts.share.notice", params)}
      </p>
      <p className="flex items-start gap-1.5 text-xs text-muted-foreground">
        <Warning className="mt-0.5 size-3.5 shrink-0 text-destructive" aria-hidden />
        <span>{msg("artifacts.share.warning")}</span>
      </p>
      <div className="flex items-center gap-2">
        <Button size="xs" disabled={pending} onClick={() => void answer(true)}>
          {msg(share.update ? "artifacts.share.accept_update" : "artifacts.share.accept")}
        </Button>
        <Button variant="outline" size="xs" disabled={pending} onClick={() => void answer(false)}>
          {msg("artifacts.share.decline")}
        </Button>
      </div>
      {status && (
        <p role="status" className="text-xs text-destructive">
          {status}
        </p>
      )}
    </section>
  );
}
