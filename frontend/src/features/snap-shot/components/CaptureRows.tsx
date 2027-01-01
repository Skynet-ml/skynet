"use client";

import { toast } from "react-toastify";

import { msg } from "@/shared/lib/messages";
import { isMac } from "@/shared/hooks/use-is-mac";
import { captureBridge, changeSnapSetup, pauseShortcut, saveSnapSettings, useSnapState } from "../bridge";
import { playSnapSound } from "../sound";
import { takenKeys } from "../taken-keys";
import type { SnapSettings } from "../types";
import { SnapShotSettings } from "./SnapShotSettings";

const takenBy = (shortcut: string) => {
  const key = takenKeys(shortcut, isMac());
  return key && msg(key);
};

const failed = () => toast.error(msg("snap_shot.failed"));

async function change(next: Partial<SnapSettings>): Promise<void> {
  try {
    if (!(await saveSnapSettings(next))) toast.error(msg("snap_shot.shortcut_refused"));
    else if (next.sound) playSnapSound(next.sound);
  } catch {
    toast.error(msg("snap_shot.save_failed"));
  }
}

const onChange = (next: Partial<SnapSettings>) => void change(next);

/** The capture rows of the Chat settings tab. Nothing where the desktop app has no capture. */
export function CaptureRows() {
  const state = useSnapState();
  if (!state) return null;
  return (
    <SnapShotSettings
      settings={state.settings}
      source={state.permission}
      textAllowed={state.textAllowed ?? false}
      setup={state.setup}
      keys={state.keys}
      takenBy={takenBy}
      onChange={onChange}
      onRecording={pauseShortcut}
      onOpenPermission={() => void captureBridge()?.openPermission().catch(failed)}
      onOpenTextPermission={() => void captureBridge()?.openTextPermission?.().catch(failed)}
      onSetup={(action) => changeSnapSetup(action).catch(() => void toast.error(msg("snap_shot.setup_failed")))}
      onRetryShortcut={() => void captureBridge()?.retryShortcut?.().catch(failed)}
      onRestart={() => void captureBridge()?.restart().catch(failed)}
    />
  );
}
