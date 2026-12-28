"use client";

/** The state of phone control on this computer. Settings > Security and the chat header share it. */

import * as React from "react";
import { toast } from "react-toastify";

import { prefetchResource, useCachedResource } from "@/shared/hooks/use-cached-resource";
import {
  getRemoteControl,
  type RemoteControlAnswer,
  type RemoteControlState,
} from "@/shared/lib/api";
import { tI18n } from "@/shared/lib/i18n";
import { msg } from "@/shared/lib/messages";
import { isLocalMode } from "@/shared/lib/runtime-env";
import { userErrorMessage } from "@/shared/lib/user-error";

/** What the system says about sleep and the start of the app. */
export interface PhonePowerState {
  keepAwake: boolean;
  login: { supported: boolean; on: boolean; blocked: boolean };
}

/** The desktop app's part of phone control (`desktop/src/preload`). */
export interface PhoneControlBridge {
  /** Show the native dialog for a change that waits. Only the id goes to the desktop app. */
  confirm: (changeId: string) => Promise<string>;
  /** Open the approval of phone control in the browser. False when it did not open. */
  approve: () => Promise<boolean>;
  power: () => Promise<PhonePowerState | null>;
  setKeepAwake: (on: boolean) => Promise<PhonePowerState | null>;
  setStartAtLogin: (on: boolean) => Promise<PhonePowerState | null>;
}

/** The bridge, or null in a web browser and on Linux. */
export function phoneControlBridge(): PhoneControlBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  const desktop = (window as { skynetDesktop?: { phoneControl?: PhoneControlBridge } })
    .skynetDesktop;
  return desktop?.phoneControl ?? null;
}

/** The bridge, and null before the page mounts, so that the server render is the same. */
export function usePhoneControlBridge(): PhoneControlBridge | null {
  const [bridge, setBridge] = React.useState<PhoneControlBridge | null>(null);
  React.useEffect(() => setBridge(phoneControlBridge()), []);
  return bridge;
}

export const REMOTE_CONTROL_KEY = "local:remote-control";
const POLL_MS = 5_000;

// One timer for the page: the chat panel, its header and Settings can be on the screen together.
let watchers = 0;
let timer: ReturnType<typeof setInterval> | undefined;

/** Read the state again every 5 seconds while phone control is on. */
export function useRemoteControlUpdates(enabled: boolean): void {
  React.useEffect(() => {
    if (!enabled) return;
    watchers += 1;
    timer ??= setInterval(() => {
      prefetchResource(REMOTE_CONTROL_KEY, getRemoteControl).catch(() => undefined);
    }, POLL_MS);
    return () => {
      watchers -= 1;
      if (watchers > 0) return;
      clearInterval(timer);
      timer = undefined;
    };
  }, [enabled]);
}

/** Ask the person about a waiting change in the native dialog, and say why it did not happen. */
export async function confirmPhoneChange(bridge: PhoneControlBridge, id: string): Promise<string> {
  const result = await bridge.confirm(id);
  // The desktop app gives these codes of the backend, and the backend catalog has their texts.
  if (["change_ended", "pairing_ended", "phone_known"].includes(result))
    toast.error(tI18n(`local.remote.${result}`));
  else if (result === "busy") toast.error(msg("settings.phone.dialog_busy"));
  // A Cancel is the person's own answer.
  else if (result !== "confirmed" && result !== "refused")
    toast.error(msg("settings.phone.failed"));
  return result;
}

/**
 * Read the state of phone control, and change it.
 *
 * Returns:
 *   state: The last answer of the local backend; null when it has no phone control.
 *   failed: The read after a change failed, so `state` can be old.
 *   busy: A change runs, or its dialog is open.
 *   change: Send a change, ask the person when the change needs it, and read the state again.
 */
export function useRemoteControl(bridge: PhoneControlBridge) {
  const {
    data: state,
    failed,
    reload,
  } = useCachedResource<RemoteControlState | null>(REMOTE_CONTROL_KEY, getRemoteControl);
  const [running, setRunning] = React.useState(0);
  useRemoteControlUpdates(state?.enabled === true);

  const change = React.useCallback(
    async (send: () => Promise<RemoteControlAnswer | unknown>) => {
      setRunning((count) => count + 1);
      try {
        const waiting = ((await send()) as RemoteControlAnswer | undefined)?.change;
        if (waiting) await confirmPhoneChange(bridge, waiting.id);
      } catch (err) {
        toast.error(userErrorMessage(err, msg("settings.phone.failed")));
      } finally {
        setRunning((count) => count - 1);
        // Never the limits of the answer: two answers can come in the wrong order, and the newest read wins.
        reload();
      }
    },
    [bridge, reload],
  );

  return { state, failed, busy: running > 0, change, reload };
}

/** The phones with a live session, each one time. A phone has one row for each chat that it follows. */
export function connectedPhones(
  state: RemoteControlState,
): Array<{ phone_id: string; name: string }> {
  return [...new Map((state.connected ?? []).map((phone) => [phone.phone_id, phone])).values()];
}

/** A name in the middle of a text keeps its own direction. */
export const isolateName = (name: string) => `\u2068${name}\u2069`;
