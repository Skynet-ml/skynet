import * as React from "react";
import { toast } from "react-toastify";

import { EngineError, engineCall, engineWatch } from "@/features/local-engine";
import type { LinkAccess, OutsideAppsState, PhoneAccessState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

const say = (text: string) => toast.error(text, { toastId: "outside-apps" });

export interface OutsideApps {
  state: OutsideAppsState | null;
  /** The apps that the user allowed. */
  apps: PhoneAccessState["apps"];
  failed: boolean;
  retry: () => void;
  changing: boolean;
  setEnabled: (enabled: boolean) => Promise<void>;
  allow: (requestId: string, access: LinkAccess) => Promise<void>;
  deny: (requestId: string) => Promise<void>;
  revoke: (appId: string) => Promise<void>;
}

/** Follows the outside agent apps that use this computer's engine tools. */
export function useOutsideApps(): OutsideApps {
  const [state, setState] = React.useState<OutsideAppsState | null>(null);
  const [apps, setApps] = React.useState<PhoneAccessState["apps"]>([]);
  const [failed, setFailed] = React.useState(false);
  const [changing, setChanging] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);

  React.useEffect(() => {
    const lost = ({ code, reason }: EngineError) => {
      if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
      setFailed(true);
    };
    const stops = [
      engineWatch<OutsideAppsState>("outsideApps", "watch", [], setState, lost),
      engineWatch<PhoneAccessState>("phoneAccess", "watch", [], (next) => setApps(next.apps), lost),
    ];
    return () => stops.forEach((stop) => stop());
  }, [attempt]);

  const answer = async (method: "allow" | "deny", ...args: string[]) => {
    try {
      await engineCall<void>("outsideApps", method, ...args);
    } catch {
      say(msg("outside_apps.answer_failed"));
    }
  };
  return {
    state,
    apps,
    failed,
    retry: () => {
      setFailed(false);
      setAttempt((count) => count + 1);
    },
    changing,
    setEnabled: async (enabled) => {
      setChanging(true);
      try {
        await engineCall<void>("outsideApps", "setEnabled", enabled);
      } catch (error) {
        const taken = error instanceof EngineError && error.reason === "port_taken";
        say(msg(taken ? "outside_apps.port_taken" : "outside_apps.change_failed"));
      } finally {
        setChanging(false);
      }
    },
    allow: (requestId, access) => answer("allow", requestId, access),
    deny: (requestId) => answer("deny", requestId),
    revoke: async (appId) => {
      try {
        await engineCall<void>("phoneAccess", "revokeDevice", appId);
      } catch {
        say(msg("settings.mcp.apps.revoke_failed"));
      }
    },
  };
}
