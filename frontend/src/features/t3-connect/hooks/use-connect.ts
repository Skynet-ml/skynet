import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, engineWatch } from "@/features/local-engine";
import type { ConnectAccess, ConnectState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { isPairedBrowser } from "@/shared/lib/runtime-env";

const TOAST = { toastId: "t3-connect" };

const REFUSED = {
  signed_out: "t3_connect.error.signed_out",
  service: "t3_connect.error.service",
  tunnel_limit: "t3_connect.error.tunnel_limit",
  tunnel_program_unsupported: "t3_connect.error.program_unsupported",
  tunnel_program_failed: "t3_connect.error.program_failed",
  kept_by_service: "t3_connect.error.kept",
  changed: "t3_connect.join.mismatch",
} as const;

/** `download`: the change needs the tunnel program, and only the user can allow its download. */
export type ChangeResult = "done" | "failed" | "download";

export interface Connect {
  state: ConnectState | null;
  failed: boolean;
  retry: () => void;
  changing: boolean;
  signIn: () => Promise<ChangeResult>;
  cancelSignIn: () => Promise<ChangeResult>;
  signOut: () => Promise<ChangeResult>;
  setAccess: (access: ConnectAccess) => Promise<ChangeResult>;
  setLiveActivities: (enabled: boolean) => Promise<ChangeResult>;
  setDeviceApproval: (required: boolean) => Promise<ChangeResult>;
  check: () => Promise<ChangeResult>;
  approveDevice: (id: string) => Promise<ChangeResult>;
  /** A device that waits holds an open pairing link, so the end of that link refuses it. */
  refuseDevice: (id: string) => Promise<ChangeResult>;
  revokeDevice: (id: string) => Promise<ChangeResult>;
  /** `code` is the one that the person compared. */
  allowJoin: (id: string, code: string) => Promise<ChangeResult>;
  rejectJoin: (id: string) => Promise<ChangeResult>;
}

/** The address that works from anywhere, while the account still has this computer. */
export const publicAddressOf = (state: ConnectState | null): string | null =>
  state?.link?.tunnel && !state.link.revoked ? state.link.address : null;

/** Follows the link of this computer with T3 Connect. It reads only this computer, and nothing in a paired browser. */
export function useConnect(): Connect {
  const [state, setState] = React.useState<ConnectState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [changing, setChanging] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);

  React.useEffect(
    () => {
      if (isPairedBrowser()) return;
      return engineWatch<ConnectState>(
        "connect",
        "watch",
        [],
        (next) => {
          setState(next);
          setFailed(false);
        },
        ({ code, reason }) => {
          if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
          setState(null);
          setFailed(true);
        },
      );
    },
    [attempt],
  );

  const send = async (group: string, method: string, ...args: unknown[]): Promise<ChangeResult> => {
    setChanging(true);
    try {
      await engineCall<void>(group, method, ...args);
      return "done";
    } catch (error) {
      const reason = error instanceof EngineError ? error.reason : undefined;
      if (reason === "tunnel_program_missing") return "download";
      const known = reason && reason in REFUSED ? REFUSED[reason as keyof typeof REFUSED] : null;
      toast.error(msg(known ?? "t3_connect.error.change"), TOAST);
      return "failed";
    } finally {
      setChanging(false);
    }
  };

  const change = (method: string, ...args: unknown[]) => send("connect", method, ...args);

  return {
    state,
    failed,
    retry: () => {
      setFailed(false);
      setAttempt((count) => count + 1);
    },
    changing,
    signIn: () => change("signIn"),
    cancelSignIn: () => change("cancelSignIn"),
    signOut: () => change("signOut"),
    setAccess: (access) => change("setAccess", access),
    setLiveActivities: (enabled) => change("setLiveActivities", enabled),
    setDeviceApproval: (required) => change("setDeviceApproval", required),
    check: () => change("check"),
    approveDevice: (id) => change("approveDevice", id),
    refuseDevice: (id) => send("phoneAccess", "cancelLink", id),
    revokeDevice: (id) => change("revokeDevice", id),
    allowJoin: (id, code) => change("allowJoin", id, code),
    rejectJoin: (id) => change("rejectJoin", id),
  };
}
