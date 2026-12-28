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
import type { ApiSource } from "@/shared/lib/api-route";
import { msg } from "@/shared/lib/messages";
import { userErrorMessage } from "@/shared/lib/user-error";
import { ObjectShareDialog, type ShareTarget } from "@/shared/ui/share-dialog";

/**
 * Explore-corpus visibility: a separate axis from the link's general access.
 * It controls public discovery in /explore, not who can open the share link.
 * For a run on this Mac, it is the only row that the Mac app shows.
 */
function VisibilityRow({
  optimizationId,
  source,
  state,
  onChange,
}: {
  optimizationId: string;
  source: ApiSource;
  state: SharingState;
  onChange: (next: SharingState) => void;
}) {
  const [saving, setSaving] = useState(false);
  const handleChange = async (isPrivate: boolean) => {
    setSaving(true);
    try {
      onChange(await setOptimizationVisibility(optimizationId, isPrivate, source));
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
        <SelectTrigger
          size="sm"
          className={cn(TOUCH_FIELD_SM, "min-w-[120px]")}
          widthFor={[msg("share.visibility.public"), msg("share.visibility.private")]}
        >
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

/**
 * The share dialog of an optimization: the shared dialog plus the Explore visibility row.
 * In the Mac app a `source="hosted"` run (of the linked hosted account) shares through
 * the hosted proxy; a run on this Mac keeps only the visibility row.
 */
export function ShareDialog({
  optimizationId,
  source = "local",
  open,
  onOpenChange,
  hideTrigger = false,
}: {
  optimizationId: string;
  source?: ApiSource;
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  hideTrigger?: boolean;
}) {
  const target = useMemo<ShareTarget<SharingState>>(
    () => ({
      kind: "optimization",
      source,
      load: () => getSharing(optimizationId, source),
      put: (body) => putSharing(optimizationId, body, source),
      addMember: (body) => addShareMember(optimizationId, body, source),
      updateMember: (username, body) => updateShareMember(optimizationId, username, body, source),
      removeMember: (username) => removeShareMember(optimizationId, username, source),
      transfer: (username) => transferOwnership(optimizationId, username, source),
      linkPath: (token) => `/share/${token}`,
    }),
    [optimizationId, source],
  );
  return (
    <ObjectShareDialog
      // The dialog keeps the state it loaded, so another run needs a new one.
      key={`${source}:${optimizationId}`}
      target={target}
      open={open}
      onOpenChange={onOpenChange}
      hideTrigger={hideTrigger}
      extraRow={(state, setState) => (
        <VisibilityRow
          optimizationId={optimizationId}
          source={source}
          state={state}
          onChange={setState}
        />
      )}
    />
  );
}
