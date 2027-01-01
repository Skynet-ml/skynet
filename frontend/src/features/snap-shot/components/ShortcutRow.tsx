"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { useIsMac } from "@/shared/hooks/use-is-mac";
import { msg } from "@/shared/lib/messages";
import { Keyboard } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { DEFAULT_SHORTCUT, shortcutFrom } from "../shortcut";
import { ShortcutKeys } from "./ShortcutKeys";

/** The keys of the capture. A click records new ones. */
export function ShortcutRow({
  shortcut,
  takenBy,
  onChange,
  onRecording,
  linux = false,
  hint,
  disabled,
  children,
}: {
  shortcut: string;
  takenBy: (shortcut: string) => string | null;
  onChange: (shortcut: string) => void;
  /** The user starts or ends the choice of new keys. */
  onRecording: (on: boolean) => void;
  /** No Linux desktop takes the two Shift keys as a shortcut. */
  linux?: boolean;
  /** The text while nobody records. */
  hint?: ReactNode;
  disabled?: boolean;
  children?: ReactNode;
}) {
  const mac = useIsMac();
  const [recording, setRecording] = useState(false);
  const [conflict, setConflict] = useState<string | null>(null);
  const held = useRef(new Set<string>());
  const field = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!recording) return;
    onRecording(true);
    return () => onRecording(false);
  }, [recording, onRecording]);

  useEffect(() => {
    if (!recording) return;
    const keys = held.current;
    const down = (event: KeyboardEvent) => {
      // Tab leaves the row, so the keyboard is never stuck here.
      if (event.code === "Tab") return setRecording(false);
      event.preventDefault();
      event.stopPropagation();
      if (event.code === "Escape") return setRecording(false);
      keys.add(event.code);
      const next = shortcutFrom(event, keys);
      if (!next || (linux && next === DEFAULT_SHORTCUT)) return;
      const owner = takenBy(next);
      setConflict(owner);
      if (owner) return;
      setRecording(false);
      onChange(next);
    };
    const up = (event: KeyboardEvent) => keys.delete(event.code);
    // Capture: the Settings dialog also closes with Esc.
    window.addEventListener("keydown", down, true);
    window.addEventListener("keyup", up, true);
    return () => {
      keys.clear();
      window.removeEventListener("keydown", down, true);
      window.removeEventListener("keyup", up, true);
    };
  }, [recording, takenBy, onChange, linux]);

  const recordingHint = linux
    ? "snap_shot.shortcut_recording_linux"
    : mac
      ? "snap_shot.shortcut_recording"
      : "snap_shot.shortcut_recording_windows";
  return (
    <SettingsRow
      icon={Keyboard}
      label={msg("snap_shot.shortcut")}
      description={
        <span aria-live="polite">
          {conflict
            ? msg("snap_shot.shortcut_conflict", { name: conflict })
            : recording
              ? msg(recordingHint)
              : (hint ?? msg("snap_shot.shortcut_hint"))}
        </span>
      }
    >
      <Button
        ref={field}
        type="button"
        variant="outline"
        size="sm"
        className={TOUCH_FIELD_SM}
        aria-label={msg("snap_shot.shortcut_change")}
        aria-pressed={recording}
        disabled={disabled}
        onClick={() => {
          setConflict(null);
          setRecording(true);
          field.current?.focus();
        }}
        onBlur={() => {
          setConflict(null);
          setRecording(false);
        }}
      >
        {recording ? msg("snap_shot.shortcut_press") : <ShortcutKeys shortcut={shortcut} />}
      </Button>
      {children}
    </SettingsRow>
  );
}
