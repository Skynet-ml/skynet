import { isLocalMode } from "@/shared/lib/runtime-env";
import type { InterfaceAnswer, InterfaceAsk } from "./relay";

export interface InterfaceState {
  source: string | null;
  unavailable: boolean;
  /** The sources that the user trusted before. An older desktop app does not give them. */
  recent?: string[];
}

interface InterfaceBridge {
  state: () => Promise<InterfaceState | null>;
  use: (source: string) => Promise<InterfaceState | null>;
  retry: () => Promise<InterfaceState | null>;
  restore: () => Promise<InterfaceState | null>;
  onChanged: (listener: (state: InterfaceState) => void) => () => void;
  /** Gives the requests of the custom page, and `answer` takes their answers. An older desktop app has neither. */
  relay?: (listener: (ask: InterfaceAsk) => void) => () => void;
  answer?: (answer: InterfaceAnswer) => void;
}

/** The desktop app's part of it; null on the web, in remote mode and in an older desktop app. */
export function interfaceBridge(): InterfaceBridge | null {
  if (typeof window === "undefined" || !isLocalMode()) return null;
  return (window as { skynetDesktop?: { customInterface?: InterfaceBridge } }).skynetDesktop?.customInterface ?? null;
}
