import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import type { OpenDialogOptions, OpenDialogReturnValue } from "electron";
import { isWindows, pathOf, type Platform } from "./platform";
import { isNetworkPath, isStorableName } from "./platform/paths";

/**
 * True for a folder name the web app may create: one plain path segment.
 * No separators, no "..", no NUL, no surrounding spaces, and at most 255 bytes
 * (the macOS name limit). On Windows also no reserved name or character.
 */
export function isValidFolderName(name: unknown, platform?: Platform): name is string {
  if (typeof name !== "string" || name.length === 0 || name !== name.trim()) return false;
  if (name === "." || name.includes("..") || /[/\\\0]/.test(name) || !isStorableName(name, platform)) return false;
  return Buffer.byteLength(name, "utf8") <= 255;
}

/**
 * Create the empty folder `root/name` and return its path. Return null for an
 * invalid name or a path that exists. `root` itself is created when missing.
 */
export function createFolderIn(root: string, name: unknown): string | null {
  if (!isValidFolderName(name)) return null;
  fs.mkdirSync(root, { recursive: true });
  const target = path.join(root, name);
  try {
    // Not recursive, so an existing path (folder, file or link) fails with EEXIST.
    fs.mkdirSync(target);
  } catch (err) {
    if ((err as NodeJS.ErrnoException).code === "EEXIST") return null;
    throw err;
  }
  return target;
}

export interface FolderSender {
  /** The call came from the app window's webContents. */
  fromAppWindow: boolean;
  /** The call came from that window's main frame, not an iframe. */
  fromMainFrame: boolean;
  /** The URL of the frame that sent the call. */
  frameUrl: string | undefined;
}

/**
 * True when a folder IPC call comes from the local web app page in the app
 * window. Any other window, iframe, file: page or origin is refused, and so is
 * every call before the web app runs (`frontendUrl` null).
 */
export function isAppPageSender(sender: FolderSender, frontendUrl: string | null): boolean {
  if (!sender.fromAppWindow || !sender.fromMainFrame || !sender.frameUrl || frontendUrl === null) return false;
  try {
    return new URL(sender.frameUrl).origin === new URL(frontendUrl).origin;
  } catch {
    return false;
  }
}

/** The file in the local state folder that lists the folders the user picked; the backend reads it. */
export const PICKED_FOLDERS_FILE = "picked-folders.json";
/** The list keeps only the most recent picks. */
export const MAX_PICKED_FOLDERS = 200;

/**
 * Add `folder` (resolved, as the newest entry) to the picked-folder list in
 * `stateDir`. The backend's local folder routes read only a folder on this
 * list or below an entry. The web page cannot write it: the backend adds a folder
 * only for an approved `use_folder` call or a folder chosen in a paired browser.
 */
export function recordPickedFolder(stateDir: string, folder: string, resolved = fs.realpathSync(folder)): void {
  const file = path.join(stateDir, PICKED_FOLDERS_FILE);
  let entries: string[] = [];
  try {
    const parsed: unknown = JSON.parse(fs.readFileSync(file, "utf8"));
    if (Array.isArray(parsed)) entries = parsed.filter((entry): entry is string => typeof entry === "string");
  } catch {
    // A missing or damaged list starts again empty.
  }
  const next = [...entries.filter((entry) => entry !== resolved), resolved].slice(-MAX_PICKED_FOLDERS);
  fs.mkdirSync(stateDir, { recursive: true });
  // Write and rename, so the backend never reads a half-written list.
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(next));
  fs.renameSync(tmp, file);
}

/**
 * Record `folder` on the picked-folder list and return it. A record error is
 * logged, not thrown: the folder exists already, so the user must still get
 * it (a new create with the same name would fail). The backend then asks the
 * user to pick the folder again.
 */
export function rememberPickedFolder(
  stateDir: string,
  folder: string | null,
  log: (message: string, error: unknown) => void = console.error,
): string | null {
  if (!folder) return null;
  try {
    recordPickedFolder(stateDir, folder);
  } catch (error) {
    log("Could not record the picked folder", error);
  }
  return folder;
}

/**
 * The folder that the picker shows first, when the page asks for one. Only a
 * folder in WSL: a path to another computer would make Windows sign in there.
 */
export function startFolder(start: unknown): { defaultPath?: string } {
  const inWsl = typeof start === "string" && /^\\\\wsl(?:\.localhost|\$)\\[^\\/]+(?:\\|$)/i.test(start) && !start.includes("\0");
  return inWsl ? { defaultPath: start } : {};
}

/**
 * Let the user pick the path of a settings field, and return it. Return null
 * when the call is not from the app page or the user cancels. The path does
 * not go on the picked-folder list, so a chat gets no access to it.
 */
export async function pickSettingsPath(
  fromAppPage: boolean,
  kind: unknown,
  showOpenDialog: (options: OpenDialogOptions) => Promise<OpenDialogReturnValue>,
  first: { defaultPath?: string } = {},
): Promise<string | null> {
  if (!fromAppPage) return null;
  const result = await showOpenDialog({
    // Links stay links: a CLI in /opt/homebrew/bin must not become the path of its current version.
    properties: [kind === "file" ? "openFile" : "openDirectory", "showHiddenFiles", "noResolveAliases"],
    ...first,
  });
  return result.canceled ? null : (result.filePaths[0] ?? null);
}

// A plain click opens a file in its default app. Only these document types
// open; any other type (a script, an app, a page, a share link) could run code
// or reach out through its handler, so it is shown in Finder instead.
const DOCUMENT_EXTS = new Set([
  "txt", "md", "markdown", "rst", "log", "csv", "tsv", "json", "jsonl", "yaml", "yml", "toml",
  "pdf", "png", "jpg", "jpeg", "gif", "webp", "heic", "tif", "tiff", "bmp",
  "mp3", "wav", "m4a", "mp4", "mov",
]);

/** Linux paths get their Windows name while the chat engine runs in WSL. */
let windowsName = (name: string): string => name;
export function setWindowsName(translate: (name: string) => string): void {
  windowsName = translate;
}

/** The entries of the picked-folder list. A missing or damaged list picks nothing. */
function pickedFolders(stateDir: string): string[] {
  try {
    const parsed: unknown = JSON.parse(fs.readFileSync(path.join(stateDir, PICKED_FOLDERS_FILE), "utf8"));
    return Array.isArray(parsed) ? parsed.filter((entry): entry is string => typeof entry === "string") : [];
  } catch {
    return [];
  }
}

/**
 * The chat engine's own folder for the chats without a project. It is open
 * without a pick, and the backend has the same rule in `picked_folders.py`. A
 * scratch folder that is a link stays closed: it could open any other folder.
 */
function engineScratch(stateDir: string): string[] {
  try {
    // The engine's data folder is next to the state folder, see `engineEnv`.
    const scratch = path.join(fs.realpathSync(path.dirname(stateDir)), "engine", "scratch");
    return fs.realpathSync(scratch) === scratch ? [scratch] : [];
  } catch {
    return [];
  }
}

/**
 * Resolve `file` inside `folder` for the chat's file links. Return its real
 * path, or null when `folder` is not on the picked-folder list (or below an
 * entry), the file is missing or not a regular file, or its real path leaves
 * the folder (through ".." or a link).
 */
export function resolvePickedFile(stateDir: string, folder: unknown, file: unknown): string | null {
  return resolveWithPickedRoot(stateDir, folder, file)?.target ?? null;
}

/**
 * True when `child` is `parent` or below it. A drive root ("D:\\") and a share
 * root on Windows end with a separator already, and a share has both spellings.
 */
function isInside(child: string, parent: string, platform?: Platform): boolean {
  if (!isWindows(platform)) return child === parent || child.startsWith(`${parent}/`);
  const closed = (dir: string) => (dir.endsWith("\\") ? dir : `${dir}\\`);
  return closed(child).startsWith(closed(parent));
}

/** True for a name with a second ":" on Windows. NTFS reads the rest as a stream, and `.git::$INDEX_ALLOCATION` is the `.git` folder. */
function namesStream(name: string, platform?: Platform): boolean {
  return isWindows(platform) && name.replace(/^[a-z]:/i, "").includes(":");
}

/** True for a path on another computer that the user did not pick. Check it before realpath, which already contacts that computer. */
function isUnpickedNetworkPath(name: string, picked: string[], platform?: Platform): boolean {
  const full = pathOf(platform).normalize(name);
  return isNetworkPath(name, platform) && !picked.some((entry) => isInside(full, entry, platform));
}

/**
 * As `resolvePickedFile`, and also return the picked folder that allows the
 * read. Check a file's parts from that folder: the page names the folder, so
 * `<picked>/.git` as the folder would hide the private part.
 */
export function resolveWithPickedRoot(
  stateDir: string,
  namedFolder: unknown,
  namedFile: unknown,
  platform?: Platform,
): { target: string; pickedRoot: string } | null {
  const { isAbsolute, join, resolve } = pathOf(platform);
  if (typeof namedFolder !== "string" || typeof namedFile !== "string" || !isAbsolute(namedFolder) || !namedFile) return null;
  const folder = windowsName(namedFolder);
  const file = windowsName(namedFile);
  if ([folder, file].some((name) => name.includes("\0") || namesStream(name, platform))) return null;
  const picked = pickedFolders(stateDir);
  if ([folder, file].some((name) => isUnpickedNetworkPath(name, picked, platform))) return null;
  try {
    const root = fs.realpathSync(folder);
    // The outermost entry, so a second pick below it cannot hide a part either.
    const open = [...picked, ...engineScratch(stateDir)].filter((entry) => isInside(root, entry, platform));
    const pickedRoot = open.sort((a, b) => a.length - b.length)[0];
    if (pickedRoot === undefined) return null;
    const target = fs.realpathSync(file.startsWith("~/") ? join(os.homedir(), file.slice(2)) : resolve(root, file));
    return isInside(target, root, platform) && fs.statSync(target).isFile() ? { target, pickedRoot } : null;
  } catch {
    return null;
  }
}

/**
 * Resolve a picked folder, or a folder below one, to its real path. Return null
 * when `named` is not on the picked-folder list (or below an entry), is
 * missing, or is not a directory.
 */
export function resolvePickedFolder(stateDir: string, named: unknown, platform?: Platform): string | null {
  if (typeof named !== "string" || !pathOf(platform).isAbsolute(named)) return null;
  const folder = windowsName(named);
  if (folder.includes("\0") || namesStream(folder, platform)) return null;
  const picked = pickedFolders(stateDir);
  try {
    if (isUnpickedNetworkPath(folder, picked, platform)) return null;
    const root = fs.realpathSync(folder);
    const open = [...picked, ...engineScratch(stateDir)];
    return open.some((entry) => isInside(root, entry, platform)) && fs.statSync(root).isDirectory() ? root : null;
  } catch {
    return null;
  }
}

/**
 * Show a picked folder in Finder, for a chat's "Open in" menu. Return false
 * when `folder` is not on the picked-folder list (or below an entry), is
 * missing, or is not a directory. It never opens the folder: on macOS an app
 * bundle is a directory, and opening one starts the app.
 */
export async function revealPickedFolder(
  stateDir: string,
  folder: unknown,
  shell: Pick<FileShell, "showItemInFolder">,
  platform?: Platform,
): Promise<boolean> {
  const root = resolvePickedFolder(stateDir, folder, platform);
  if (root === null) return false;
  shell.showItemInFolder(root);
  return true;
}

/** Whether a resolved file may open in its default app: a document type, not executable. */
export function isSafeToOpen(file: string): boolean {
  const ext = path.extname(file).slice(1).toLowerCase();
  if (!DOCUMENT_EXTS.has(ext)) return false;
  try {
    return (fs.statSync(file).mode & 0o111) === 0;
  } catch {
    return false;
  }
}

/** The two shell calls that `openPickedFile` makes; Electron's `shell` in the app. */
export interface FileShell {
  showItemInFolder(file: string): void;
  openPath(file: string): Promise<string>;
}

/**
 * Open a chat file link in a picked folder. A file that is not safe to open,
 * or a `reveal` request, only shows in Finder. Return true when it opened or
 * showed, false when the link is refused or the open fails.
 */
export async function openPickedFile(
  stateDir: string,
  folder: unknown,
  file: unknown,
  reveal: unknown,
  shell: FileShell,
): Promise<boolean> {
  const target = resolvePickedFile(stateDir, folder, file);
  if (!target) return false;
  if (reveal === true || !isSafeToOpen(target)) {
    shell.showItemInFolder(target);
    return true;
  }
  return (await shell.openPath(target)) === "";
}
