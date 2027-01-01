"use client";

import * as React from "react";

import { useWait } from "@/shared/hooks/use-wait";
import { msg } from "@/shared/lib/messages";
import { WaitProgress } from "@/shared/ui/wait-progress";

import type { DraftUpload } from "../hooks/use-chat-media";

/**
 * How long the files of a draft still need, above the text.
 *
 * Args:
 *   uploads: The files that go with the draft, the stored ones too.
 */
export function UploadProgress({ uploads }: { uploads: readonly DraftUpload[] }) {
  const pending = uploads.filter((u) => !u.stored);
  const pendingIds = pending.map((u) => u.id).join(" ");
  // The files of this wait. They stay after its end, so their size teaches the next one.
  // An upload that began before this draft was on view does not show its whole time, so it teaches nothing.
  const [batch, setBatch] = React.useState({
    pendingIds,
    bytes: pending.reduce((sum, u) => sum + u.bytes, 0),
    stored: pending.length === 0,
  });
  if (batch.pendingIds !== pendingIds) {
    const before = batch.pendingIds.split(" ").filter(Boolean);
    const first = before.length === 0;
    const added = pending.filter((u) => !before.includes(u.id));
    setBatch({
      pendingIds,
      bytes: added.reduce((sum, u) => sum + u.bytes, first ? 0 : batch.bytes),
      // A file that failed, or left with its draft, says nothing about the time of an upload.
      stored: (first || batch.stored) && before.every((id) => uploads.some((u) => u.id === id)),
    });
  }
  const uploading = useWait({
    key: "chat-media-upload",
    active: pending.length > 0,
    failed: !batch.stored,
    size: batch.bytes,
  });
  return (
    <WaitProgress
      wait={uploading}
      label={msg("agent.media.upload_progress")}
      className="px-3 pt-3"
    />
  );
}
