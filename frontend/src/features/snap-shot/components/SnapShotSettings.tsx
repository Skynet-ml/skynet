"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useIsMac } from "@/shared/hooks/use-is-mac";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { msg } from "@/shared/lib/messages";
import { ChatsCircle, Crosshair, Keyboard, Lightning, Lock, SpeakerHigh, SpeakerSlash, TextT } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import { TOUCH_FIELD_SM } from "@/shared/ui/touch";
import { shortcutFrom } from "../shortcut";
import type { SnapSettings, SnapSetup, SnapSetupAction, SnapSound, SnapSource } from "../types";
import { SetupRow } from "./SetupRow";
import { ShortcutKeys } from "./ShortcutKeys";

const SOUNDS: SnapSound[] = ["off", "whoosh", "click"];

/** The rows of the Chat settings tab. */
export function SnapShotSettings({
  settings,
  source,
  textAllowed,
  setup,
  takenBy,
  onChange,
  onRecording,
  onOpenPermission,
  onOpenTextPermission,
  onSetup,
  onRestart,
}: {
  settings: SnapSettings;
  source: SnapSource["status"];
  textAllowed: boolean;
  /** The step of a Linux desktop; null or missing where there is none. */
  setup?: SnapSetup | null;
  /** The name of the command that already uses these keys, or null. */
  takenBy: (shortcut: string) => string | null;
  onChange: (change: Partial<SnapSettings>) => void;
  /** The user starts or ends the choice of new keys. */
  onRecording: (on: boolean) => void;
  onOpenPermission: () => void;
  onOpenTextPermission: () => void;
  onSetup: (action: SnapSetupAction) => Promise<void>;
  onRestart: () => void;
}) {
  const blocked = settings.enabled && source === "no-permission";
  const waits = settings.enabled && source === "needs-restart";
  const saveShortcut = useCallback((shortcut: string) => onChange({ shortcut }), [onChange]);
  return (
    <>
      <PrefSwitch
        icon={Crosshair}
        label={msg("snap_shot.setting")}
        description={msg("snap_shot.setting_hint")}
        checked={settings.enabled}
        onChange={(enabled) => onChange({ enabled })}
      />
      {blocked && (
        <SettingsRow
          icon={Lock}
          label={msg("snap_shot.permission_title")}
          description={msg("snap_shot.setting_permission")}
        >
          <Button type="button" variant="outline" size="sm" onClick={onOpenPermission}>
            {msg("snap_shot.open_settings")}
          </Button>
        </SettingsRow>
      )}
      {waits && (
        <SettingsRow
          icon={Lock}
          label={msg("snap_shot.restart_title")}
          description={msg("snap_shot.restart_body")}
        >
          <Button type="button" variant="outline" size="sm" onClick={onRestart}>
            {msg("snap_shot.restart")}
          </Button>
        </SettingsRow>
      )}
      {settings.enabled && setup && <SetupRow setup={setup} onSetup={onSetup} />}
      {settings.enabled && (
        <>
          <ShortcutRow
            shortcut={settings.shortcut}
            takenBy={takenBy}
            onChange={saveShortcut}
            onRecording={onRecording}
          />
          <PrefSelect
            icon={settings.sound === "off" ? SpeakerSlash : SpeakerHigh}
            label={msg("snap_shot.sound")}
            description={msg("snap_shot.sound_hint")}
            value={settings.sound}
            options={SOUNDS.map((value) => ({
              value,
              label: msg(`snap_shot.sound_${value}`),
              icon: value === "off" ? SpeakerSlash : SpeakerHigh,
            }))}
            onChange={(sound) => onChange({ sound })}
          />
          {settings.flash !== undefined && (
            <PrefSwitch
              icon={Lightning}
              label={msg("snap_shot.flash")}
              description={msg("snap_shot.flash_hint")}
              checked={settings.flash}
              onChange={(flash) => onChange({ flash })}
            />
          )}
          {settings.fly !== undefined && (
            <PrefSwitch
              icon={ChatsCircle}
              label={msg("snap_shot.fly")}
              description={msg("snap_shot.fly_hint")}
              checked={settings.fly}
              onChange={(fly) => onChange({ fly })}
            />
          )}
          {settings.text !== undefined && (
            <PrefSwitch
              icon={TextT}
              label={msg("snap_shot.text")}
              description={msg("snap_shot.text_hint")}
              checked={settings.text}
              onChange={(text) => onChange({ text })}
            />
          )}
          {settings.text && !textAllowed && (
            <SettingsRow
              icon={Lock}
              label={msg("snap_shot.text_permission_title")}
              description={msg("snap_shot.text_permission_body")}
            >
              <Button type="button" variant="outline" size="sm" onClick={onOpenTextPermission}>
                {msg("snap_shot.open_settings")}
              </Button>
            </SettingsRow>
          )}
        </>
      )}
    </>
  );
}

function ShortcutRow({
  shortcut,
  takenBy,
  onChange,
  onRecording,
}: {
  shortcut: string;
  takenBy: (shortcut: string) => string | null;
  onChange: (shortcut: string) => void;
  onRecording: (on: boolean) => void;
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
      label={msg("snap_shot.shortcut")}
      description={
        <span aria-live="polite">
          {conflict
            ? msg("snap_shot.shortcut_conflict", { name: conflict })
            : msg(!recording ? "snap_shot.shortcut_hint" : mac ? "snap_shot.shortcut_recording" : "snap_shot.shortcut_recording_windows")}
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
    </SettingsRow>
  );
}
