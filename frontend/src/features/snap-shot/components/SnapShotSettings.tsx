"use client";

import { useEffect, useRef, useState } from "react";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { screenText } from "@/shared/lib/screen-texts";
import { Crosshair, Keyboard, Lock, SpeakerHigh, SpeakerSlash } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { shortcutFrom } from "../shortcut";
import type { SnapSettings, SnapSound, SnapSource } from "../types";
import { ShortcutKeys } from "./ShortcutKeys";

const SOUNDS: SnapSound[] = ["off", "whoosh", "click"];

/** The rows of the Chat settings tab. */
export function SnapShotSettings({
  settings,
  source,
  takenBy,
  onChange,
  onOpenPermission,
}: {
  settings: SnapSettings;
  source: SnapSource["status"];
  /** The name of the command that already uses these keys, or null. */
  takenBy: (shortcut: string) => string | null;
  onChange: (change: Partial<SnapSettings>) => void;
  onOpenPermission: () => void;
}) {
  const text = screenText("snap_shot");
  const blocked = settings.enabled && source === "no-permission";
  return (
    <>
      <PrefSwitch
        icon={Crosshair}
        label={text("setting")}
        description={text("setting_hint")}
        checked={settings.enabled}
        onChange={(enabled) => onChange({ enabled })}
      />
      {blocked && (
        <SettingsRow
          icon={Lock}
          label={text("permission_title")}
          description={text("setting_permission")}
        >
          <Button type="button" variant="outline" size="sm" onClick={onOpenPermission}>
            {text("open_settings")}
          </Button>
        </SettingsRow>
      )}
      {settings.enabled && (
        <>
          <ShortcutRow
            shortcut={settings.shortcut}
            takenBy={takenBy}
            onChange={(shortcut) => onChange({ shortcut })}
          />
          <PrefSelect
            icon={settings.sound === "off" ? SpeakerSlash : SpeakerHigh}
            label={text("sound")}
            description={text("sound_hint")}
            value={settings.sound}
            options={SOUNDS.map((value) => ({
              value,
              label: text(`sound_${value}`),
              icon: value === "off" ? SpeakerSlash : SpeakerHigh,
            }))}
            onChange={(sound) => onChange({ sound })}
          />
        </>
      )}
    </>
  );
}

function ShortcutRow({
  shortcut,
  takenBy,
  onChange,
}: {
  shortcut: string;
  takenBy: (shortcut: string) => string | null;
  onChange: (shortcut: string) => void;
}) {
  const text = screenText("snap_shot");
  const [recording, setRecording] = useState(false);
  const [conflict, setConflict] = useState<string | null>(null);
  const held = useRef(new Set<string>());
  const field = useRef<HTMLButtonElement>(null);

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
      if (!next) return;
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
  }, [recording, takenBy, onChange]);

  return (
    <SettingsRow
      icon={Keyboard}
      label={text("shortcut")}
      description={
        <span aria-live="polite">
          {conflict
            ? text("shortcut_conflict", { name: conflict })
            : text(recording ? "shortcut_recording" : "shortcut_hint")}
        </span>
      }
    >
      <Button
        ref={field}
        type="button"
        variant="outline"
        size="sm"
        className={TOUCH_FIELD_SM}
        aria-label={text("shortcut_change")}
        aria-pressed={recording}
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
        {recording ? text("shortcut_press") : <ShortcutKeys shortcut={shortcut} />}
      </Button>
    </SettingsRow>
  );
}
