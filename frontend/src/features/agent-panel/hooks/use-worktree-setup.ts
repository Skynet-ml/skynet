"use client";

import * as React from "react";

import {
  ApiError,
  getProjectWorktreeSettings,
  getWorktreeSettings,
  worktreeOptions,
  type WorktreeSettings,
} from "@/shared/lib/api";
import { PROJECT_RULES_CHANGED_EVENT, readProjectRules } from "@/features/local-runtime";
import { isLocalMode } from "@/shared/lib/runtime-env";

import type { ChatWorkspace } from "../lib/chat-workspace";
import {
  defaultEnvMode,
  withWorktreeDefaults,
  WORKTREE_SETTINGS_EVENT,
  type WorktreeSetup,
} from "../lib/worktrees";

/** The general worktree settings, with the start point that the project has in place of the general one. */
async function settingsFor(folder: string): Promise<WorktreeSettings> {
  const [settings, project] = await Promise.all([getWorktreeSettings(), readProjectRules(folder).catch(() => null)]);
  return project?.own.includes("startFromRemote")
    ? { ...settings, start_from_origin: project.rules.startFromRemote }
    : settings;
}

/**
 * Read a new chat's worktree choices for its folder.
 *
 * Args:
 *   folder: The project folder of a new local chat, or null when the chat has no such choice.
 *
 * Returns:
 *   The choices, and a way to read them again. They are null while they load, and stay null when
 *   the server cannot answer: the chat then works in its folder, as before.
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
      settingsFor(folder),
      getProjectWorktreeSettings(folder),
    ])
      .then(([options, settings, project]) => {
        if (!gone) setRead({ folder, setup: { options, settings, project } });
      })
      .catch(() => {
        if (!gone) setRead({ folder, setup: null });
      });
    return () => {
      gone = true;
    };
  }, [folder, round]);
  React.useEffect(() => {
    const events = [WORKTREE_SETTINGS_EVENT, PROJECT_RULES_CHANGED_EVENT];
    for (const event of events) window.addEventListener(event, refresh);
    return () => {
      for (const event of events) window.removeEventListener(event, refresh);
    };
  }, [refresh]);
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
    const [settings, project] = await Promise.all([
      settingsFor(workspace.path),
      getProjectWorktreeSettings(workspace.path),
    ]);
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
