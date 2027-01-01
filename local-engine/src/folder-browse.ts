/** The folders in a folder of a computer, as T3's folder picker shows them. */
import { posix, win32 } from "node:path";
import type { T3Connection } from "./connection.ts";
import { WS_METHODS, id } from "./t3.ts";
import { LocalChatError, type FolderLevel } from "./types.ts";

/** An empty path is the home folder of that computer. */
export async function browseFolders(connection: T3Connection, path: unknown): Promise<FolderLevel> {
  if (typeof path !== "string" || path.length > 4_000 || path.includes("\0")) throw new LocalChatError("invalid", "The folder is not valid.");
  const from = path.trim() || "~";
  // T3 lists a folder only with a slash at the end. Without one it completes the last name.
  const { parentPath, entries } = await connection.call(WS_METHODS.filesystemBrowse, { partialPath: id(from === "~" || /[\\/]$/.test(from) ? from : `${from}/`) });
  const above = (/^[A-Za-z]:|^\\\\/.test(parentPath) ? win32 : posix).dirname(parentPath);
  return { path: parentPath, parent: above === parentPath ? null : above, folders: entries.map(({ name, fullPath }) => ({ name, path: fullPath })) };
}
