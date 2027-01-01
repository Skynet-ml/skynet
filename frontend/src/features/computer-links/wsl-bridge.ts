import * as React from "react";

import type { WslDistro } from "@/features/local-engine/types";
import { isLocalMode } from "@/shared/lib/runtime-env";

export interface WslEngineState {
  wslOnly: boolean;
  /** Null for the default one. */
  distro: string | null;
  /** The Linux system that runs the engine now; null while it runs in Windows. */
  running?: string | null;
  available: boolean;
  /** The policy of an organization, or one that cannot be read, keeps the engine in Windows. */
  managed: boolean;
  distros: readonly WslDistro[];
}
interface WslEngineBridge {
  state: () => Promise<WslEngineState | null>;
  /** Saves the choice and restarts the engine when it must run in another place. */
  set: (change: { wslOnly: boolean; distro?: string }) => Promise<WslEngineState | null>;
}

/** Null on the web, in remote mode and in an older desktop app. */
export function wslBridge(): WslEngineBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  const { skynetDesktop } = window as { skynetDesktop?: { wslEngine?: WslEngineBridge } };
  return skynetDesktop?.wslEngine ?? null;
}

// The app loads the page again when the engine moves, so one answer stays true for the page.
let asked: WslEngineBridge | null = null;
let answer = Promise.resolve(false);
let known: boolean | undefined;

/** Whether the engine runs in a Linux system of WSL. Without an answer it counts as in Windows. */
export function engineInLinux(): Promise<boolean> {
  const bridge = wslBridge();
  if (!bridge) return Promise.resolve(false);
  if (bridge !== asked) {
    asked = bridge;
    known = undefined;
    answer = bridge.state().then(
      (state) => !!state?.running,
      () => false,
    );
    void answer.then((inLinux) => {
      if (asked === bridge) known = inLinux;
    });
  }
  return answer;
}

/** As `engineInLinux`, at once: undefined until the desktop app answers. */
export function engineInLinuxNow(): boolean | undefined {
  if (!wslBridge()) return false;
  void engineInLinux();
  return known;
}

/** As `engineInLinuxNow`, and it draws again with the answer. */
export function useEngineInLinux(): boolean | undefined {
  const [, draw] = React.useState(false);
  const now = engineInLinuxNow();
  React.useEffect(() => {
    if (now !== undefined) return;
    let live = true;
    void engineInLinux().then(() => live && draw((was) => !was));
    return () => {
      live = false;
    };
  }, [now]);
  return now;
}
