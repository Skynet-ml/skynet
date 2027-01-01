"use client";

import { useState } from "react";
import { msg, type MessageKey } from "@/shared/lib/messages";
import { Keyboard } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import type { SnapKeys } from "../types";
import { ShortcutConfig } from "./ShortcutConfig";
import { ShortcutRow } from "./ShortcutRow";

const TEXT: Record<SnapKeys["status"], MessageKey> = {
  off: "snap_shot.shortcut_hint",
  waiting: "snap_shot.keys_waiting",
  connecting: "snap_shot.keys_connecting",
  reconnecting: "snap_shot.keys_connecting",
  ready: "snap_shot.keys_ready",
  managed: "snap_shot.keys_managed",
  denied: "snap_shot.keys_denied",
  unassigned: "snap_shot.keys_unassigned",
  closed: "snap_shot.keys_closed",
  failed: "snap_shot.keys_failed",
  "niri-old": "snap_shot.keys_niri_old",
};

/** The shortcut of a Linux desktop: its state, and the way that this desktop changes the keys. */
export function LinuxShortcutRows({
  keys,
  onRetry,
  ...recorder
}: {
  keys: SnapKeys;
  shortcut: string;
  takenBy: (shortcut: string) => string | null;
  onChange: (shortcut: string) => void;
  onRecording: (on: boolean) => void;
  onRetry: () => void;
}) {
  const [open, setOpen] = useState(false);
  const { desktop, status, label, canRetry } = keys;
  const text = (
    <>
      {msg(TEXT[status])}
      {label && <span className="block">{msg("snap_shot.keys_label", { keys: label })}</span>}
    </>
  );
  if (desktop === "portal")
    return (
      <ShortcutRow {...recorder} linux hint={text}>
        {canRetry && status !== "ready" && (
          <Button type="button" variant="outline" size="sm" onClick={onRetry}>
            {msg("snap_shot.keys_permissions")}
          </Button>
        )}
      </ShortcutRow>
    );
  return (
    <>
      <SettingsRow icon={Keyboard} label={msg("snap_shot.shortcut")} description={<span aria-live="polite">{text}</span>}>
        {status !== "niri-old" && (
          <Button type="button" variant="outline" size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
            {msg("snap_shot.shortcut_change")}
          </Button>
        )}
      </SettingsRow>
      {open && status !== "niri-old" && (
        <ShortcutConfig keys={keys} takenBy={recorder.takenBy} onRecording={recorder.onRecording} />
      )}
    </>
  );
}
