/** The installed app's background service. Its main process keeps the login item. */
import { isLocalMode } from "@/shared/lib/runtime-env";
import type { ServiceAction, ServiceState } from "./types";

interface ServiceBridge {
  /** Null for a page that is not the app. */
  state: () => Promise<ServiceState | null>;
  /** Gives the new state. */
  act: (action: ServiceAction) => Promise<ServiceState | null>;
}

/** Null on the web, in remote mode and in an older desktop app. */
export function serviceBridge(): ServiceBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  const { skynetDesktop } = window as { skynetDesktop?: { backgroundService?: ServiceBridge } };
  return skynetDesktop?.backgroundService ?? null;
}
