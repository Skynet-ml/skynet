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
  if (!isLocalMode()) return null;
  const { skynetDesktop } = window as { skynetDesktop?: { wslEngine?: WslEngineBridge } };
  return skynetDesktop?.wslEngine ?? null;
}
