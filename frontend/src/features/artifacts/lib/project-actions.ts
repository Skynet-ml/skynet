import { fetchWithAuthRetry } from "@/shared/lib/api";
import { getRuntimeEnv } from "@/shared/lib/runtime-env";

/** A named command of a project: the user saved it, or the repository's `t3.json` lists it. */
export interface ProjectAction {
  /** Null for the repository's actions. */
  id: string | null;
  source: "saved" | "repo";
  name: string;
  command: string;
  icon: "play" | "test" | "lint" | "configure" | "build" | "debug";
  trusted: boolean;
  /** False for text that the terminal does not take, for example a command of two lines. */
  runnable: boolean;
  /** What the terminal types. Null until the user trusts the command. */
  line: string | null;
  /** The web address of what the command serves. */
  preview: string | null;
  /** Open the address after the command goes to the terminal. */
  open_preview: boolean;
  /** The engine closes the command's terminal when the chat is done. */
  stop_on_settle: boolean;
  /** It is from the list for all projects. */
  everywhere?: boolean;
}

/** What the user can change in an action. */
export interface ActionFields {
  name: string;
  command: string;
  preview: string;
  open_preview: boolean;
  stop_on_settle: boolean;
  everywhere: boolean;
}

/** The backend does not take the address as a web address. */
export class BadAddressError extends Error {}

/** The project, and the folder where the chat works: the project folder or a worktree of it. */
export interface ProjectFolders {
  project: string;
  folder: string;
}

export interface ActionList {
  actions: ProjectAction[];
  /** The project has its own list, which replaces the list for all projects. */
  own: boolean;
}

async function call(path: string, init: RequestInit): Promise<ActionList & { saved?: boolean }> {
  const reply = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/project-actions${path}`, init);
  if (reply.status === 422) {
    const { detail } = (await reply.json().catch(() => ({}))) as { detail?: unknown };
    if (detail === "invalid_preview") throw new BadAddressError();
  }
  if (!reply.ok) throw new Error(`HTTP ${reply.status}`);
  return (await reply.json()) as ActionList;
}

const post = (path: string, body: object) =>
  call(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const listActions = ({ project, folder }: ProjectFolders): Promise<ActionList> =>
  call(`?${new URLSearchParams({ project, folder }).toString()}`, { method: "GET" });

/** Add an action, or change the one with this `id`. */
export async function saveAction(
  folders: ProjectFolders,
  action: ActionFields & { id: string | null },
): Promise<ActionList> {
  const { saved, ...list } = await post("/save", { ...folders, ...action });
  if (!saved) throw new Error("not saved");
  return list;
}

/** Delete an action from the project's list, or from the list for all projects too. */
export const deleteAction = (folders: ProjectFolders, id: string, everywhere: boolean): Promise<ActionList> =>
  post("/delete", { ...folders, id, everywhere });

/** Remove the project's own list, so that the project follows the list for all projects. */
export const resetActions = (folders: ProjectFolders): Promise<ActionList> => post("/reset", folders);

/** The web address that the action opens after its command. */
export const opensOf = ({ open_preview, preview }: ProjectAction): string | null => (open_preview ? preview : null);

/** Record that the user read this command of the repository and the address that it opens; the new list has its line. */
export const trustCommand = (folders: ProjectFolders, action: ProjectAction): Promise<ActionList> =>
  post("/trust", { ...folders, command: action.command, opens: opensOf(action) });
