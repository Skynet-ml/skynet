"use client";

import { useMemo } from "react";

import { ObjectShareDialog, type ShareTarget } from "@/shared/ui/share-dialog";

import {
  addArtifactShareMember,
  getArtifactSharing,
  putArtifactSharing,
  removeArtifactShareMember,
  transferArtifactOwnership,
  updateArtifactShareMember,
  type ArtifactSharingState,
} from "../lib/api";

/**
 * The share dialog of a library artifact: the same dialog that runs and datasets use.
 * The copy link points at ``/artifacts/share/{token}``, redeemed by
 * :mod:`app/artifacts/share/[token]`. The Mac app shows the hosted-account notice.
 */
export function ArtifactShareDialog({
  entryId,
  open,
  onOpenChange,
  hideTrigger = false,
}: {
  entryId: string;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
}) {
  const target = useMemo<ShareTarget<ArtifactSharingState>>(
    () => ({
      kind: "artifact",
      load: () => getArtifactSharing(entryId),
      put: (body) => putArtifactSharing(entryId, body),
      addMember: (body) => addArtifactShareMember(entryId, body),
      updateMember: (username, body) => updateArtifactShareMember(entryId, username, body),
      removeMember: (username) => removeArtifactShareMember(entryId, username),
      transfer: (username) => transferArtifactOwnership(entryId, username),
      linkPath: (token) => `/artifacts/share/${token}`,
    }),
    [entryId],
  );
  return (
    <ObjectShareDialog
      target={target}
      open={open}
      onOpenChange={onOpenChange}
      hideTrigger={hideTrigger}
      triggerClassName="text-muted-foreground hover:text-foreground"
    />
  );
}
