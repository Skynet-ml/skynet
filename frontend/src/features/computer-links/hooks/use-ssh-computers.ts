import * as React from "react";
import { isPairedBrowser } from "@/shared/lib/runtime-env";
import { toast } from "react-toastify";

import { EngineError, engineCall, engineWatch } from "@/features/local-engine";
import type { SshComputerInput, SshComputersState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";

const TOAST = { toastId: "computer-links" };
const say = (text: string) => toast.error(text, TOAST);

export interface SshComputers {
  state: SshComputersState | null;
  failed: boolean;
  retry: () => void;
  /** The text of the problem, or null when the engine works on it. */
  add: (input: SshComputerInput) => Promise<string | null>;
  /** The same for a Linux system in WSL. The person said yes to the install in it. */
  addWsl: (distro: string) => Promise<string | null>;
  cancelAdd: () => Promise<void>;
  /** False when the question is over. */
  answer: (promptId: string, secret: string) => Promise<boolean>;
  dismissPrompt: (promptId: string) => Promise<void>;
  reconnect: (environmentId: string) => Promise<void>;
  remove: (environmentId: string) => Promise<void>;
}

const statuses = (state: SshComputersState | null) =>
  state?.computers.map(({ environmentId, status }) => `${environmentId} ${status}`).join("\n") ?? "";

/** Follows the computers that Skynet reaches by SSH. `onChanged` runs when one comes, goes, connects or is lost. */
export function useSshComputers(onChanged: () => void): SshComputers {
  const [state, setState] = React.useState<SshComputersState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const seen = React.useRef<string | null>(null);
  const changed = React.useEffectEvent((next: SshComputersState) => {
    const now = statuses(next);
    if (seen.current !== null && seen.current !== now) onChanged();
    seen.current = now;
    setState(next);
  });

  React.useEffect(() => {
    // Only the owner links a computer over SSH.
    if (isPairedBrowser()) return;
    return engineWatch<SshComputersState>("sshComputers", "watch", [], changed, ({ code, reason }) => {
      if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
      setFailed(true);
    });
  }, [attempt]);

  return {
    state,
    failed,
    retry: () => {
      setFailed(false);
      setAttempt((count) => count + 1);
    },
    add: async (input) => {
      try {
        await engineCall<void>("sshComputers", "add", input);
        return null;
      } catch (error) {
        const wrong = error instanceof EngineError && error.code === "invalid";
        return msg(wrong ? "computer_links.ssh.invalid" : "computer_links.ssh.failed");
      }
    },
    addWsl: async (distro) => {
      try {
        await engineCall<void>("sshComputers", "addWsl", { distro, agreed: true });
        return null;
      } catch {
        return msg("computer_links.ssh.failed");
      }
    },
    cancelAdd: async () => {
      try {
        await engineCall<void>("sshComputers", "cancelAdd");
      } catch {
        say(msg("computer_links.ssh.failed"));
      }
    },
    answer: async (promptId, secret) => {
      try {
        await engineCall<void>("sshComputers", "answer", promptId, secret);
        return true;
      } catch {
        return false;
      }
    },
    dismissPrompt: async (promptId) => {
      try {
        await engineCall<void>("sshComputers", "dismissPrompt", promptId);
      } catch {
        // The question is over already.
      }
    },
    reconnect: async (environmentId) => {
      try {
        await engineCall<void>("sshComputers", "reconnect", environmentId);
      } catch {
        say(msg("computer_links.ssh.failed"));
      }
    },
    remove: async (environmentId) => {
      try {
        const { stoppedThere, unfinishedImport } = await engineCall<{
          stoppedThere: boolean;
          unfinishedImport: boolean;
        }>("sshComputers", "remove", environmentId);
        if (unfinishedImport) toast.warning(msg("computer_links.unfinished_import.left"), TOAST);
        else if (!stoppedThere) toast.info(msg("computer_links.ssh.not_stopped"), TOAST);
      } catch {
        say(msg("computer_links.remove_failed"));
      }
    },
  };
}
