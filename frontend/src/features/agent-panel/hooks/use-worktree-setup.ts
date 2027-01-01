"use client";

import * as React from "react";

import {
  ApiError,
  getProjectWorktreeSettings,
  getWorktreeSettings,
  worktreeOptions,
} from "@/shared/lib/api";
import { engineCall, engineWatch } from "@/features/local-engine";
import type { FolderBranch } from "@/features/local-engine/types";
import {
  engineReady,
  PROJECT_RULES_CHANGED_EVENT,
  PROVIDERS_CHANGED_EVENT,
  readProjectRules,
} from "@/features/local-runtime";
import { isLocalMode } from "@/shared/lib/runtime-env";

import type { ChatWorkspace } from "../lib/chat-workspace";
import {
  defaultEnvMode,
  withWorktreeDefaults,
  WORKTREE_SETTINGS_EVENT,
  type WorktreeSetup,
} from "../lib/worktrees";

type EnvMode = "local" | "worktree";

/** One return to the window gives more than one event. */
const REFRESH_WAIT_MS = 250;

/**
 * The worktree choices for a folder. With the engine on, its settings count: the project's own start
 * point, and the place of a new chat after all of the engine's rules. Else Skynet's own settings count.
 */
async function choicesFor(folder: string): Promise<Pick<WorktreeSetup, "settings" | "project">> {
  const [settings, project, rules, mode] = await Promise.all([
    getWorktreeSettings(),
    getProjectWorktreeSettings(folder),
    readProjectRules(folder).catch(() => null),
    engineReady().then((ready) => (ready ? engineCall<EnvMode>("worktrees", "newChatMode", folder) : null)),
  ]);
  const own = rules?.own.includes("startFromRemote") ? { start_from_origin: rules.rules.startFromRemote } : {};
  return mode
    ? { settings: { ...settings, ...own, default_env_mode: mode }, project: { ...project, default_env_mode: null } }
    : { settings: { ...settings, ...own }, project };
}

/** Follow the folder's branch, which a terminal or another app can change. `onChange` runs for each new one. */
function useFolderBranch(folder: string | null, onChange: () => void) {
  React.useEffect(() => {
    if (!folder || !isLocalMode()) return;
    let seen: string | null = null;
    let stop: (() => void) | null = null;
    // Without the engine the branch stays as the last read gave it.
    const open = () => {
      stop ??= engineWatch<FolderBranch>(
        "git",
        "watchBranch",
        [folder],
        (branch) => {
          const now = JSON.stringify(branch);
          if (seen !== null && seen !== now) onChange();
          seen = now;
        },
        ({ code, reason }) => {
          // A lost connection comes back by itself.
          if (code === "disconnected" && reason !== "off" && reason !== "failed") return;
          stop = null;
        },
      );
    };
    open();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const ask = () => {
      if (document.visibilityState === "hidden") return;
      open();
      clearTimeout(timer);
      timer = setTimeout(() => void engineCall("git", "refreshBranch", folder).catch(() => {}), REFRESH_WAIT_MS);
    };
    // An engine that was off or failed can run again.
    window.addEventListener(PROVIDERS_CHANGED_EVENT, open);
    window.addEventListener("focus", ask);
    document.addEventListener("visibilitychange", ask);
    return () => {
      stop?.();
      clearTimeout(timer);
      window.removeEventListener(PROVIDERS_CHANGED_EVENT, open);
      window.removeEventListener("focus", ask);
      document.removeEventListener("visibilitychange", ask);
    };
  }, [folder, onChange]);
}

/**
 * Read a new chat's worktree choices for its folder.
 *
 * Args:
 *   folder: The project folder of a new local chat, or null when the chat has no such choice.
 *
 * Returns:
 *   The choices, and a way to read them again. They are null while they load, and stay null when
 *   the server never answers. After a good read, a failed one keeps the last choices of the folder.
 */
export function useWorktreeSetup(folder: string | null): {
  setup: WorktreeSetup | null;
  refresh: () => void;
} {
  const [read, setRead] = React.useState<{ folder: string; setup: WorktreeSetup | null } | null>(
    null,
  );
  const [round, setRound] = React.useState(0);
  const refresh = React.useCallback(() => setRound((n) => n + 1), []);
  React.useEffect(() => {
    if (!folder) return;
    let gone = false;
    Promise.all([
      worktreeOptions(folder),
      choicesFor(folder),
    ])
      .then(([options, choices]) => {
        if (!gone) setRead({ folder, setup: { options, ...choices } });
      })
      .catch(() => {
        // One failed read does not take the choices of this folder from the screen.
        if (!gone) setRead((last) => (last?.folder === folder ? last : { folder, setup: null }));
      });
    return () => {
      gone = true;
    };
  }, [folder, round]);
  React.useEffect(() => {
    // The last one also tells that the engine started.
    const events = [WORKTREE_SETTINGS_EVENT, PROJECT_RULES_CHANGED_EVENT, PROVIDERS_CHANGED_EVENT];
    for (const event of events) window.addEventListener(event, refresh);
    return () => {
      for (const event of events) window.removeEventListener(event, refresh);
    };
  }, [refresh]);
  useFolderBranch(folder, refresh);
  return { setup: read && read.folder === folder ? read.setup : null, refresh };
}

const noRoute = (error: unknown) => error instanceof ApiError && error.status === 404;

/**
 * Give the first message of a local chat its worktree choice, when it goes out before the choices load.
 *
 * Returns:
 *   The workspace with the defaults. Without the branches it still has the saved mode, and the server
 *   picks the base. A server without worktree routes gets the workspace as it is.
 *
 * Raises:
 *   Error: the saved default is not known, so the chat could start in the wrong folder.
 */
export async function settledWorkspace(workspace: ChatWorkspace | null): Promise<ChatWorkspace | null> {
  if (!isLocalMode() || workspace?.provider !== "local" || !workspace.path || workspace.envMode)
    return workspace;
  const branches = worktreeOptions(workspace.path).catch(() => null);
  try {
    const { settings, project } = await choicesFor(workspace.path);
    const options = await branches;
    return options
      ? withWorktreeDefaults(workspace, { options, settings, project })
      : {
          ...workspace,
          envMode: defaultEnvMode({ settings, project }),
          worktreeFromOrigin: settings.start_from_origin,
        };
  } catch (error) {
    if (noRoute(error)) return workspace;
    throw error;
  }
}
