"use client";

import { useState } from "react";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { AppWindow } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import type { SnapSetup, SnapSetupAction } from "../types";

const TEXT: Record<SnapSetup["status"], MessageKey> = {
  ready: "snap_shot.setup_ready",
  "not-installed": "snap_shot.setup_not_installed",
  "update-required": "snap_shot.setup_update_required",
  "restart-required": "snap_shot.setup_restart_required",
  "extensions-disabled": "snap_shot.setup_extensions_disabled",
  disabled: "snap_shot.setup_disabled",
  unsupported: "snap_shot.setup_unsupported",
  missing: "snap_shot.setup_missing",
  "no-access": "snap_shot.setup_no_access",
  error: "snap_shot.setup_error",
};

/** A helper of KDE or Hyprland that is there but does not work. The app refuses to install the extension of GNOME in this state. */
const brokenHelper = ({ kind, status }: SnapSetup) => kind !== "gnome" && (status === "error" || status === "no-access");

/** The step that the user can do now. Null when only the desktop itself can change the state. */
function nextAction(setup: SnapSetup): SnapSetupAction | null {
  const { kind, status } = setup;
  if (status === "not-installed" || status === "update-required" || brokenHelper(setup)) return "install";
  if (status === "disabled") return "enable";
  if (status === "ready") return kind === "gnome" ? "disable" : "remove";
  return null;
}

function actionText(setup: SnapSetup, action: SnapSetupAction): MessageKey {
  if (brokenHelper(setup)) return "snap_shot.setup_action_reinstall";
  return setup.status === "update-required" ? "snap_shot.setup_action_update" : `snap_shot.setup_action_${action}`;
}

/** What a Linux desktop needs for a picture of the window in front without its picker. */
export function SetupRow({ setup, onSetup }: { setup: SnapSetup; onSetup: (action: SnapSetupAction) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const action = nextAction(setup);
  const change = async (next: SnapSetupAction) => {
    setBusy(true);
    await onSetup(next);
    setBusy(false);
  };
  return (
    <SettingsRow
      icon={AppWindow}
      label={msg("snap_shot.setup")}
      description={
        <span aria-live="polite">
          {msg(setup.status === "error" && brokenHelper(setup) ? "snap_shot.setup_helper_error" : TEXT[setup.status])}
          {setup.detail && <bdi className="block">{setup.detail}</bdi>}
        </span>
      }
    >
      {action && (
        <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => void change(action)}>
          {msg(actionText(setup, action))}
        </Button>
      )}
    </SettingsRow>
  );
}
