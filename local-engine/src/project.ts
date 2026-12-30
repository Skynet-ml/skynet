/** The T3 project of a folder. Chats and imports both need one. */
import type { Context } from "./context.ts";
import { newCommandId } from "./ids.ts";
import type { Shell } from "./shell.ts";
import { WS_METHODS, id } from "./t3.ts";

/** T3 refuses a second project for one folder, so calls at the same time share the creation. */
const creating = new WeakMap<Shell, Map<string, Promise<string>>>();

export async function projectFor(context: Context, folder: string): Promise<string> {
  const { shell } = context;
  await shell.ready();
  // T3 stores the path without a slash at the end.
  const path = folder.replace(/(?<=.)\/+$/, "");
  const existing = shell.projectIdForFolder(path);
  if (existing) return existing;
  let running = creating.get(shell);
  if (!running) creating.set(shell, (running = new Map()));
  let project = running.get(path);
  if (!project) {
    project = create(context, path).finally(() => running.delete(path));
    running.set(path, project);
  }
  return project;
}

async function create({ connection, shell }: Context, path: string): Promise<string> {
  const project = await connection.call(WS_METHODS.projectsMutate, {
    type: "project.create",
    commandId: newCommandId(),
    projectId: id(crypto.randomUUID()),
    title: path.split("/").at(-1) || path,
    workspaceRoot: path,
  });
  // The next call finds it in the list.
  await shell.until(() => (shell.folderPath(project.id) === "" ? undefined : true));
  return project.id;
}
