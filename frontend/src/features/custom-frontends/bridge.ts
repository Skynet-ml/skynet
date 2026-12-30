import { isLocalMode } from "@/shared/lib/runtime-env";

export interface InterfaceState {
  source: string | null;
  unavailable: boolean;
}

interface InterfaceBridge {
  state: () => Promise<InterfaceState | null>;
  use: (source: string) => Promise<InterfaceState | null>;
  retry: () => Promise<InterfaceState | null>;
  restore: () => Promise<InterfaceState | null>;
  onChanged: (listener: (state: InterfaceState) => void) => () => void;
}

/** The desktop app's part of it; null on the web, in remote mode and in an older desktop app. */
export function interfaceBridge(): InterfaceBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  return (window as { skynetDesktop?: { customInterface?: InterfaceBridge } }).skynetDesktop?.customInterface ?? null;
}
