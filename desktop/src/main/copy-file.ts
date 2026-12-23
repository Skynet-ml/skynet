import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { promisify } from "node:util";
import { resolveWithPickedRoot } from "./folders";

/** RAW_FILE_MAX_BYTES in connectors.py is the same limit for the download. */
export const COPY_FILE_MAX_BYTES = 25 * 1024 * 1024;
const NAME_MAX_BYTES = 200;

/** Puts one file on the system clipboard. Tests pass a fake, so they never touch the real one. */
export type FileClipboard = (file: string) => Promise<void>;

/** The clipboard entry of one file. Electron maps text/uri-list to the native file type, so Finder pastes the file. */
export function fileClipboardData(file: string): Record<string, string> {
  return { "text/uri-list": pathToFileURL(file).href };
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
): Promise<boolean> {
  const found = resolveWithPickedRoot(stateDir, folder, file);
  if (!found) return false;
  try {
    // Real paths, from the folder the user picked: neither a link with a plain name nor a page that
    // names `<picked>/.git` as the chat's folder can hide a private part.
    const inside = path.relative(fs.realpathSync(found.pickedRoot), found.target);
    if (inside.split(path.sep).some(isPrivatePart)) return false;
    await copy(found.target);
    return true;
  } catch {
    return false;
  }
}

/** A file name with no folder part, control or direction character, short enough for the disk; null when nothing is left. */
export function safeCopyName(raw: unknown): string | null {
  if (typeof raw !== "string") return null;
  const last = raw.split(/[\\/]/).at(-1) ?? "";
  // Direction marks can make "txt.exe" read as "exe.txt".
  const clean = last.replace(/[\p{Cc}\u200e\u200f\u202a-\u202e\u2066-\u2069:]/gu, "").replace(/^[.\s]+|[.\s]+$/g, "");
  if (!clean) return null;
  const ext = path.extname(clean);
  let stem = clean.slice(0, clean.length - ext.length);
  if (Buffer.byteLength(ext) > NAME_MAX_BYTES / 2) return null;
  while (Buffer.byteLength(stem + ext) > NAME_MAX_BYTES) stem = [...stem].slice(0, -1).join("");
  return stem + ext;
}

/**
 * Mark a file as downloaded, as a browser does, so Gatekeeper checks it
 * before it can run. 0081 is the flag value of a normal download.
 */
export async function quarantineFile(file: string): Promise<void> {
  const when = Math.floor(Date.now() / 1000).toString(16).padStart(8, "0");
  const value = `0081;${when};Skynet;${randomUUID().toUpperCase()}`;
  await promisify(execFile)("/usr/bin/xattr", ["-w", "com.apple.quarantine", value, file], { timeout: 5_000 });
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
  mark: (file: string) => Promise<void> = quarantineFile,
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
    for (const entry of fs.readdirSync(dir)) {
      if (entry !== path.basename(own)) fs.rmSync(path.join(dir, entry), { recursive: true, force: true });
    }
    return true;
  } catch {
    if (own) fs.rmSync(own, { recursive: true, force: true });
    return false;
  }
}

/** Remove every received file. It runs at start, for a crash, and at quit. */
export function clearCopiedFiles(dir: string): void {
  try {
    fs.rmSync(dir, { recursive: true, force: true });
  } catch {
    // The next start tries again.
  }
}
