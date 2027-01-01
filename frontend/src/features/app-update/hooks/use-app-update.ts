import { useEffect, useState } from "react";
import { readOpenChats } from "../lib/open-chats";
import type { OpenChat, UpdateActions, UpdateChannel, UpdateSnapshot } from "../types";

const CHATS_CHANGED = "skynet:conversations-changed";
/** Working chats change often, so many changes together cost one read. */
const CHATS_WAIT_MS = 500;

interface UpdateBridge {
  updateState: () => Promise<UpdateSnapshot | null>;
  checkForUpdate: () => Promise<unknown>;
  downloadUpdate: () => Promise<unknown>;
  installUpdate: () => Promise<unknown>;
  /** An older app does not have it, and then sends no channel. */
  setUpdateChannel?: (channel: UpdateChannel) => Promise<unknown>;
  onUpdateState: (listener: (snapshot: UpdateSnapshot | null) => void) => () => void;
}

/** Only the Mac app's preload has these calls; the web has no bridge. */
function updateBridge(): UpdateBridge | null {
  const bridge = (window as { skynetDesktop?: Partial<UpdateBridge> }).skynetDesktop;
  return bridge?.updateState && bridge.onUpdateState ? (bridge as UpdateBridge) : null;
}

export interface AppUpdate extends UpdateSnapshot {
  /** Null while the chats load, or when they cannot be read. */
  chats: OpenChat[] | null;
  actions: UpdateActions;
  setChannel: (channel: UpdateChannel) => void;
}

/** The update of the Mac app, or null on the web and in an app that cannot update itself. */
export function useAppUpdate(): AppUpdate | null {
  const [snapshot, setSnapshot] = useState<UpdateSnapshot | null>(null);
  const [chats, setChats] = useState<OpenChat[] | null>(null);

  useEffect(() => {
    const bridge = updateBridge();
    if (!bridge) return;
    let live = true;
    let pushed = false;
    const off = bridge.onUpdateState((next) => {
      pushed = true;
      setSnapshot(next);
    });
    bridge.updateState().then(
      (first) => {
        // A pushed state is newer than the answer to the first question.
        if (live && !pushed) setSnapshot(first);
      },
      () => undefined,
    );
    return () => {
      live = false;
      off();
    };
  }, []);

  const state = snapshot?.state;
  const canRestart =
    state?.kind === "ready" || (state?.kind === "failed" && state.step === "install");
  useEffect(() => {
    if (!canRestart) return;
    let live = true;
    let timer: number | undefined;
    const read = () => {
      timer = undefined;
      void readOpenChats().then((next) => {
        if (live) setChats(next);
      });
    };
    const changed = () => {
      timer ??= window.setTimeout(read, CHATS_WAIT_MS);
    };
    read();
    window.addEventListener(CHATS_CHANGED, changed);
    return () => {
      live = false;
      window.clearTimeout(timer);
      window.removeEventListener(CHATS_CHANGED, changed);
    };
  }, [canRestart]);

  if (!snapshot) return null;
  // The app pushes each result, also a failure, as a new state.
  const call = (name: "checkForUpdate" | "downloadUpdate" | "installUpdate") => () => {
    updateBridge()
      ?.[name]()
      .catch(() => undefined);
  };
  return {
    ...snapshot,
    chats,
    setChannel: (channel) => {
      updateBridge()
        ?.setUpdateChannel?.(channel)
        .catch(() => undefined);
    },
    actions: {
      check: call("checkForUpdate"),
      download: call("downloadUpdate"),
      restart: call("installUpdate"),
    },
  };
}
