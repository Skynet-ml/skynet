"use client";

import { cn } from "@/shared/lib/utils";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { useMemo, useState } from "react";
import { Globe, Lock } from "@/shared/ui/icons";
import { toast } from "react-toastify";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/shared/ui/primitives/select";
import { SettingsRow } from "@/shared/ui/settings-row";
import {
  addShareMember,
  getSharing,
  putSharing,
  removeShareMember,
  setOptimizationVisibility,
  transferOwnership,
  updateShareMember,
  type SharingState,
} from "@/shared/lib/api";
import { msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ObjectShareDialog, type ShareTarget } from "@/shared/ui/share-dialog";

/**
 * Explore-corpus visibility: a separate axis from the link's general access.
 * It controls public discovery in /explore, not who can open the share link.
 * The Mac app keeps it next to the hosted-account notice.
 */
function VisibilityRow({
  optimizationId,
  state,
  onChange,
}: {
  optimizationId: string;
  state: SharingState;
  onChange: (next: SharingState) => void;
}) {
  const [saving, setSaving] = useState(false);
  const handleChange = async (isPrivate: boolean) => {
    setSaving(true);
    try {
      onChange(await setOptimizationVisibility(optimizationId, isPrivate));
      toast.success(
        isPrivate ? msg("share.visibility.now_private") : msg("share.visibility.now_public"),
      );
    } catch (err) {
      toast.error(userErrorMessage(err, msg("share.save_failed")));
    } finally {
      setSaving(false);
    }
  };
  return (
    <SettingsRow
      icon={state.is_private ? Lock : Globe}
      label={msg("share.visibility.label")}
      description={
        state.is_private
          ? msg("share.visibility.private_desc")
          : msg("share.visibility.public_desc")
      }
    >
      <Select
        value={state.is_private ? "private" : "public"}
        onValueChange={(next) => handleChange(next === "private")}
        disabled={saving}
      >
        <SelectTrigger size="sm" className={cn(TOUCH_FIELD_SM, "min-w-[120px]")}>
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value="public">
            <span className="flex items-center gap-2">
              <Globe className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              {msg("share.visibility.public")}
            </span>
          </SelectItem>
          <SelectItem value="private">
            <span className="flex items-center gap-2">
              <Lock className="size-4 shrink-0 text-muted-foreground" aria-hidden />
              {msg("share.visibility.private")}
            </span>
          </SelectItem>
        </SelectContent>
      </Select>
    </SettingsRow>
  );
}

/** The share dialog of an optimization: the shared dialog plus the Explore visibility row. */
export function ShareDialog({
  optimizationId,
  open,
  onOpenChange,
  hideTrigger = false,
}: {
  optimizationId: string;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
}) {
  const target = useMemo<ShareTarget<SharingState>>(
    () => ({
      kind: "optimization",
      load: () => getSharing(optimizationId),
      put: (body) => putSharing(optimizationId, body),
      addMember: (body) => addShareMember(optimizationId, body),
      updateMember: (username, body) => updateShareMember(optimizationId, username, body),
      removeMember: (username) => removeShareMember(optimizationId, username),
      transfer: (username) => transferOwnership(optimizationId, username),
      linkPath: (token) => `/share/${token}`,
    }),
    [optimizationId],
  );
  return (
    <ObjectShareDialog
      target={target}
      open={open}
      onOpenChange={onOpenChange}
      hideTrigger={hideTrigger}
      extraRow={(state, setState) => (
        <VisibilityRow optimizationId={optimizationId} state={state} onChange={setState} />
      )}
    />
  );
}
