import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, engineWatch } from "@/features/local-engine";
import type { PhoneAccessState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

const TOAST = { toastId: "phone-access" };

export type Tailscale = { enabled: boolean; port?: number };

export interface PhoneAccess {
  state: PhoneAccessState | null;
  failed: boolean;
  retry: () => void;
  /** The engine starts again now, so no other change is possible. */
  changing: boolean;
  /** Both tell whether the change worked. */
  setNetwork: (enabled: boolean) => Promise<boolean>;
  setTailscale: (choice: Tailscale) => Promise<boolean>;
  cancelLink: (id: string) => void;
  removeDevice: (id: string) => Promise<void>;
  removeAllDevices: () => Promise<void>;
}

/** Follows who can reach the chat engine from another device. */
export function usePhoneAccess(): PhoneAccess {
  const [state, setState] = React.useState<PhoneAccessState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [changing, setChanging] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);

  React.useEffect(
    () =>
      engineWatch<PhoneAccessState>(
        "phoneAccess",
        "watch",
        [],
        (next) => {
          setState(next);
          setFailed(false);
        },
        ({ code, reason }) => {
          // A change of the network restarts the engine, and the watch then comes back by itself.
          if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
          setState(null);
          setFailed(true);
        },
      ),
    [attempt],
  );

  const change = async (method: string, value: unknown): Promise<boolean> => {
    setChanging(true);
    try {
      await engineCall<void>("phoneAccess", method, value);
      return true;
    } catch (error) {
      const taken = error instanceof EngineError && error.reason === "port_in_use";
      toast.error(msg(taken ? "phone_access.port_in_use" : "phone_access.change_failed"), TOAST);
      return false;
    } finally {
      setChanging(false);
    }
  };

  const remove = async (method: string, ...args: string[]): Promise<void> => {
    try {
      await engineCall<void>("phoneAccess", method, ...args);
    } catch {
      toast.error(msg("phone_access.remove_failed"), TOAST);
    }
  };

  return {
    state,
    failed,
    retry: () => {
      setFailed(false);
      setAttempt((count) => count + 1);
    },
    changing,
    setNetwork: (enabled) => change("setNetworkAccess", enabled),
    setTailscale: (choice) => change("setTailscale", choice),
    cancelLink: (id) => void remove("cancelLink", id),
    removeDevice: (id) => remove("revokeDevice", id),
    removeAllDevices: () => remove("revokeAllDevices"),
  };
}
