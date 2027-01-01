import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { promisify } from "node:util";
import type { IpcMain, IpcMainInvokeEvent } from "electron";
import { resolveWithPickedRoot } from "./folders";
import { isLinux, isWindows, pathOf, type Platform } from "./platform";
import { isReservedName, WINDOWS_FORBIDDEN_CHARS } from "./platform/paths";

/** RAW_FILE_MAX_BYTES in connectors.py is the same limit for the download. */
export const COPY_FILE_MAX_BYTES = 25 * 1024 * 1024;
const NAME_MAX_BYTES = 200;

/** Puts one file on the system clipboard. Tests pass a fake, so they never touch the real one. */
export type FileClipboard = (file: string) => Promise<void>;

/** The clipboard entry of one file. Electron maps text/uri-list to the native file type, so Finder pastes the file. */
export function fileClipboardData(file: string, platform?: Platform): Record<string, string> {
  const uri = pathToFileURL(file).href;
  // Thunar pastes files only from the second type, as in T3 Code.
  const thunar = { 'electron application/osclipboard;format="x-special/gnome-copied-files"': `copy\n${uri}` };
  return { "text/uri-list": uri, ...(isLinux(platform) ? thunar : {}) };
}

/** OS_NAMES in folder_tree.py. */
const OS_NAMES = new Set([
  ".ds_store", ".spotlight-v100", ".trashes", ".fseventsd", ".temporaryitems", "thumbs.db", "ehthumbs.db", "desktop.ini",
]);

/** The chat never reads these (is_private_name in folder_tree.py), so it cannot copy them either. */
const isPrivatePart = (part: string) => {
  const name = part.toLowerCase();
  return name === ".git" || name.startsWith(".env") || name.startsWith("._") || OS_NAMES.has(name);
};

/** Copy a file of a picked folder. Return false when the path rules refuse it or the clipboard fails. */
export async function copyPickedFile(
  stateDir: string,
  folder: unknown,
  file: unknown,
  copy: FileClipboard,
  platform?: Platform,
): Promise<boolean> {
  const found = resolveWithPickedRoot(stateDir, folder, file, platform);
  if (!found) return false;
  try {
    // Real paths, from the folder the user picked: neither a link with a plain name nor a page that
    // names `<picked>/.git` as the chat's folder can hide a private part.
    const { relative, isAbsolute, sep } = pathOf(platform);
    const isPrivate = (inside: string) => inside.split(sep).some(isPrivatePart);
    // Windows can give `.git` a second name (GIT~1), and only the native call returns the name on the disk.
    if (isWindows(platform)) {
      const inside = relative(fs.realpathSync.native(found.pickedRoot), fs.realpathSync.native(found.target));
      if (isAbsolute(inside) || inside.split(sep)[0] === ".." || isPrivate(inside)) return false;
    } else if (isPrivate(relative(fs.realpathSync(found.pickedRoot), found.target))) return false;
    await copy(found.target);
    return true;
  } catch {
    return false;
  }
}

/** A file name with no folder part, control or direction character, short enough for the disk; null when nothing is left. */
export function safeCopyName(raw: unknown, platform?: Platform): string | null {
  if (typeof raw !== "string") return null;
  let last = raw.split(/[\\/]/).at(-1) ?? "";
  if (isWindows(platform)) last = last.replace(WINDOWS_FORBIDDEN_CHARS, "");
  // Direction marks can make "txt.exe" read as "exe.txt".
  const clean = last.replace(/[\p{Cc}\u200e\u200f\u202a-\u202e\u2066-\u2069:]/gu, "").replace(/^[.\s]+|[.\s]+$/g, "");
  if (!clean || isReservedName(clean, platform)) return null;
  const ext = path.extname(clean);
  let stem = clean.slice(0, clean.length - ext.length);
  if (Buffer.byteLength(ext) > NAME_MAX_BYTES / 2) return null;
  while (Buffer.byteLength(stem + ext) > NAME_MAX_BYTES) stem = [...stem].slice(0, -1).join("");
  // The cut can leave a space or a dot at the end, which Windows does not store.
  return isWindows(platform) ? (stem + ext).replace(/[. ]+$/, "") : stem + ext;
}

/**
 * Mark a file as downloaded, as a browser does, so Gatekeeper checks it
 * before it can run. 0081 is the flag value of a normal download. On Windows
 * the mark is the Zone.Identifier stream, and zone 3 is the internet.
 * Linux has no such mark. The app writes the file without the execute permission.
 */
export async function quarantineFile(file: string, platform?: Platform): Promise<void> {
  if (isWindows(platform)) {
    fs.writeFileSync(`${file}:Zone.Identifier`, "[ZoneTransfer]\r\nZoneId=3\r\n");
    return;
  }
  if (isLinux(platform)) return;
  const when = Math.floor(Date.now() / 1000).toString(16).padStart(8, "0");
  const value = `0081;${when};Skynet;${randomUUID().toUpperCase()}`;
  await promisify(execFile)("/usr/bin/xattr", ["-w", "com.apple.quarantine", value, file], { timeout: 5_000 });
}

function removeQuietly(target: string): void {
  try {
    fs.rmSync(target, { recursive: true, force: true });
  } catch {
    // The next copy, the quit or the next start tries again.
  }
}

/**
 * Copy a file that the page downloaded from a remote host. It goes to an
 * app-owned folder first, because the clipboard holds a path and not bytes.
 * Only the newest copy stays, and `clearCopiedFiles` removes it at quit and at
 * the next start. A file that cannot get the quarantine mark is not copied.
 */
export async function copyReceivedFile(
  dir: string,
  name: unknown,
  bytes: unknown,
  copy: FileClipboard,
  mark: (file: string) => Promise<void> = (file) => quarantineFile(file),
): Promise<boolean> {
  const safe = safeCopyName(name);
  if (!safe || !(bytes instanceof Uint8Array) || bytes.byteLength > COPY_FILE_MAX_BYTES) return false;
  let own: string | null = null;
  try {
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    own = fs.mkdtempSync(path.join(dir, "copy-"));
    const target = path.join(own, safe);
    fs.writeFileSync(target, bytes, { mode: 0o600, flag: "wx" });
    await mark(target);
    await copy(target);
  } catch {
    if (own) removeQuietly(own);
    return false;
  }
  // The clipboard names the new file now, so an old folder that stays must not undo the copy.
  for (const entry of fs.readdirSync(dir)) {
    if (entry !== path.basename(own)) removeQuietly(path.join(dir, entry));
  }
  return true;
}

/** Remove every received file. It runs at start, for a crash, and at quit. */
export function clearCopiedFiles(dir: string): void {
  removeQuietly(dir);
}

/** A clipboard that hangs must not hold the quit for longer. */
const STOP_MAX_MS = 3_000;

/**
 * Answer the web app's "Copy file" calls: a file of a picked folder, or the
 * bytes of a remote file. The copies run one after the other in the order of
 * the calls, so the newest one stays on the clipboard and no copy deletes the
 * file of another one that runs. Return the stop for the quit: it refuses new
 * copies, waits for the clipboard write that runs, and removes the files.
 */
export function handleCopyIpc(
  ipc: Pick<IpcMain, "handle">,
  trusted: (event: IpcMainInvokeEvent) => boolean,
  { stateDir, dir, copy, mark }: { stateDir: string; dir: string; copy: FileClipboard; mark?: typeof quarantineFile },
): () => Promise<void> {
  let last: Promise<unknown> = Promise.resolve();
  let stopped = false;
  const inTurn = (job: () => Promise<boolean>): Promise<boolean> => {
    const mine = last.then(() => !stopped && job()).catch(() => false);
    last = mine;
    return mine;
  };
  const copyUnlessStopped: FileClipboard = async (file) => {
    if (stopped) throw new Error("The app quits.");
    await copy(file);
  };
  ipc.handle("files:copy", (event, folder: unknown, file: unknown) =>
    trusted(event) ? inTurn(() => copyPickedFile(stateDir, folder, file, copyUnlessStopped)) : false,
  );
  ipc.handle("files:copy-received", (event, name: unknown, bytes: unknown) =>
    trusted(event) ? inTurn(() => copyReceivedFile(dir, name, bytes, copyUnlessStopped, mark)) : false,
  );
  return async () => {
    stopped = true;
    await Promise.race([last, new Promise((resolve) => setTimeout(resolve, STOP_MAX_MS))]);
    clearCopiedFiles(dir);
  };
}
