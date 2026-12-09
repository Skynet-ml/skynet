"use client";

import { useMemo } from "react";
import {
  addDatasetShareMember,
  getDatasetSharing,
  putDatasetSharing,
  removeDatasetShareMember,
  transferDatasetOwnership,
  updateDatasetShareMember,
  type DatasetSharingState,
} from "@/shared/lib/api";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { ObjectShareDialog, type ShareTarget } from "@/shared/ui/share-dialog";

/**
 * The share dialog of a library dataset: the shared dialog with no extra row.
 * The copy link points at ``/datasets/share/{token}``, redeemed by
 * :mod:`app/datasets/share/[token]`.
 */
export function DatasetShareDialog({
  datasetId,
  open,
  onOpenChange,
  hideTrigger = false,
}: {
  datasetId: string;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
}) {
  const target = useMemo<ShareTarget<DatasetSharingState>>(
    () => ({
      kind: "dataset",
      load: () => getDatasetSharing(datasetId),
      put: (body) => putDatasetSharing(datasetId, body),
      addMember: (body) => addDatasetShareMember(datasetId, body),
      updateMember: (username, body) => updateDatasetShareMember(datasetId, username, body),
      removeMember: (username) => removeDatasetShareMember(datasetId, username),
      transfer: (username) => transferDatasetOwnership(datasetId, username),
      linkPath: (token) => `/datasets/share/${token}`,
    }),
    [datasetId],
  );
  // The Mac app cannot share these, linked or not, so it shows no share button at all.
  if (isLocalMode()) return null;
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
