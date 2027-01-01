import * as React from "react";
import { toast } from "react-toastify";

import { engineCall, engineWatch } from "@/features/local-engine";
import type { ComputerLinksApi, LinkedComputer, PhoneAccessState } from "@/features/local-engine/types";
import { msg } from "@/shared/lib/messages";
import { LINKS_EVENT } from "../linked-chats";

type Looks = Awaited<ReturnType<ComputerLinksApi["looks"]>>;

/** How often the list is read again while an import on a linked computer is unfinished. */
const UNFINISHED_MS = 10_000;

const TOAST = { toastId: "computer-links" };

export interface ComputerLinks {
  /** Computers that this one can use. */
  linked: readonly LinkedComputer[] | null;
  /** The picture of each linked computer that tells it. */
  looks: Looks;
  /** Who can use this computer, and its addresses for another computer. */
  access: PhoneAccessState | null;
  failed: boolean;
  retry: () => void;
  refresh: () => void;
  disconnect: (environmentId: string) => Promise<void>;
  remove: (deviceId: string) => Promise<void>;
}

/** Follows the links between this computer and the others, in both directions. */
export function useComputerLinks(): ComputerLinks {
  const [linked, setLinked] = React.useState<readonly LinkedComputer[] | null>(null);
  const [looks, setLooks] = React.useState<Looks>({});
  const [access, setAccess] = React.useState<PhoneAccessState | null>(null);
  const [failed, setFailed] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const [reads, setReads] = React.useState(0);

  React.useEffect(
    () =>
      engineWatch<PhoneAccessState>("phoneAccess", "watch", [], setAccess, ({ code, reason }) => {
        if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
        setFailed(true);
      }),
    [attempt],
  );
  React.useEffect(() => {
    let current = true;
    engineCall<readonly LinkedComputer[]>("computerLinks", "list").then(
      (next) => current && setLinked(next),
      () => current && setFailed(true),
    );
    // Each computer answers for itself, so the list does not wait. Without an answer the usual picture stays.
    engineCall<Looks | null>("computerLinks", "looks").then(
      (next) => current && next && setLooks(next),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [attempt, reads]);

  const unfinished = linked?.some(({ unfinishedImport }) => unfinishedImport) ?? false;
  React.useEffect(() => {
    if (!unfinished) return;
    const timer = setInterval(() => setReads((count) => count + 1), UNFINISHED_MS);
    return () => clearInterval(timer);
  }, [unfinished]);

  const refresh = () => {
    setReads((count) => count + 1);
    window.dispatchEvent(new Event(LINKS_EVENT));
  };
  return {
    linked: React.useMemo(
      () => linked?.map((computer) => ({ ...computer, name: looks[computer.environmentId]?.name ?? computer.name })) ?? null,
      [linked, looks],
    ),
    looks,
    access,
    failed,
    retry: () => {
      setFailed(false);
      setAttempt((count) => count + 1);
    },
    refresh,
    disconnect: async (environmentId) => {
      try {
        const { endedThere, unfinishedImport } = await engineCall<{ endedThere: boolean; unfinishedImport: boolean }>(
          "computerLinks",
          "disconnect",
          environmentId,
        );
        if (unfinishedImport) toast.warning(msg("computer_links.unfinished_import.left"), TOAST);
        else if (!endedThere) toast.info(msg("computer_links.not_ended_there"), TOAST);
      } catch {
        toast.error(msg("computer_links.remove_failed"), TOAST);
      }
      refresh();
    },
    remove: async (deviceId) => {
      try {
        await engineCall<void>("phoneAccess", "revokeDevice", deviceId);
      } catch {
        toast.error(msg("computer_links.remove_failed"), TOAST);
      }
    },
  };
}
