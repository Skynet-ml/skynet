"use client";

import { useCallback } from "react";
import { PrefSelect, PrefSwitch } from "@/shared/ui/pref-rows";
import { msg } from "@/shared/lib/messages";
import { ChatsCircle, Crosshair, Lightning, Lock, SpeakerHigh, SpeakerSlash, TextT } from "@/shared/ui/icons";
import { Button } from "@/shared/ui/primitives/button";
import { SettingsRow } from "@/shared/ui/settings-row";
import type { SnapKeys, SnapSettings, SnapSetup, SnapSetupAction, SnapSound, SnapSource } from "../types";
import { LinuxShortcutRows } from "./LinuxShortcutRows";
import { SetupRow } from "./SetupRow";
import { ShortcutRow } from "./ShortcutRow";

const SOUNDS: SnapSound[] = ["off", "whoosh", "click"];

/** The rows of the Chat settings tab. */
export function SnapShotSettings({
  settings,
  source,
  textAllowed,
  setup,
  keys,
  takenBy,
  onChange,
  onRecording,
  onOpenPermission,
  onOpenTextPermission,
  onSetup,
  onRetryShortcut,
  onRestart,
}: {
  settings: SnapSettings;
  source: SnapSource["status"];
  textAllowed: boolean;
  /** The step of a Linux desktop; null or missing where there is none. */
  setup?: SnapSetup | null;
  /** The shortcut of a Linux desktop; null or missing on other systems. */
  keys?: SnapKeys | null;
  /** The name of the command that already uses these keys, or null. */
  takenBy: (shortcut: string) => string | null;
  onChange: (change: Partial<SnapSettings>) => void;
  /** The user starts or ends the choice of new keys. */
  onRecording: (on: boolean) => void;
  onOpenPermission: () => void;
  onOpenTextPermission: () => void;
  onSetup: (action: SnapSetupAction) => Promise<void>;
  onRetryShortcut: () => void;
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
          {keys ? (
            <LinuxShortcutRows
              keys={keys}
              shortcut={settings.shortcut}
              takenBy={takenBy}
              onChange={saveShortcut}
              onRecording={onRecording}
              onRetry={onRetryShortcut}
            />
          ) : (
            <ShortcutRow
              shortcut={settings.shortcut}
              takenBy={takenBy}
              onChange={saveShortcut}
              onRecording={onRecording}
            />
          )}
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
