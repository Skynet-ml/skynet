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
}

/** The project, and the folder where the chat works: the project folder or a worktree of it. */
export interface ProjectFolders {
  project: string;
  folder: string;
}

interface Listing {
  actions: ProjectAction[];
  saved?: boolean;
}

async function call(path: string, init: RequestInit): Promise<Listing> {
  const reply = await fetchWithAuthRetry(`${getRuntimeEnv().apiUrl}/local/project-actions${path}`, init);
  if (!reply.ok) throw new Error(`HTTP ${reply.status}`);
  return (await reply.json()) as Listing;
}

const post = (path: string, body: object) =>
  call(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });

export const listActions = async ({ project, folder }: ProjectFolders) =>
  (await call(`?${new URLSearchParams({ project, folder }).toString()}`, { method: "GET" })).actions;

/** Add an action, or change the one with this `id`. */
export async function saveAction(
  folders: ProjectFolders,
  action: { id: string | null; name: string; command: string },
): Promise<ProjectAction[]> {
  const { actions, saved } = await post("/save", { ...folders, ...action });
  if (!saved) throw new Error("not saved");
  return actions;
}

export const deleteAction = async (folders: ProjectFolders, id: string) =>
  (await post("/delete", { ...folders, id })).actions;

/** Record that the user read this command of the repository; the new list has its line. */
export const trustCommand = async (folders: ProjectFolders, command: string) =>
  (await post("/trust", { ...folders, command })).actions;
