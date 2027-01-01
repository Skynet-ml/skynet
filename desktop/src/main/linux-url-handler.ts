import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

/**
 * Make this app the handler of its URL scheme on Linux, as T3 Code does.
 *
 * Electron names the handler by the .desktop file of the app. An AppImage has
 * none, or the tool that added it picked its own name. So the app writes its
 * own hidden entry, which only opens links.
 */

const TIMEOUT_MS = 5_000;

const escapeEntry = (text: string): string =>
  text.replaceAll("\\", "\\\\").replaceAll("\n", "\\n").replaceAll("\r", "\\r").replaceAll("\t", "\\t");

/** Old versions of xdg-open look up the first word of Exec with its quotes, so a plain path gets none. */
const needsQuotes = (text: string): boolean => /[ \t\n"'\\><~|&;$*?#()`]/.test(text);

/** The first word of `Exec=`. The reader takes off the escapes of the file first, and then those of the quotes. */
export function execWord(file: string): string {
  const percent = file.replaceAll("%", "%%");
  return escapeEntry(needsQuotes(file) ? `"${percent.replace(/[\\`$"]/g, (char) => `\\${char}`)}"` : percent);
}

/** The hidden .desktop entry that gives the links of `scheme` to `program`. */
export function urlEntry({ name, program, scheme, icon }: { name: string; program: string; scheme: string; icon: string }): string {
  return [
    "[Desktop Entry]",
    "Type=Application",
    `Name=${escapeEntry(name)}`,
    `Exec=${execWord(program)} %U`,
    `Icon=${escapeEntry(icon)}`,
    "Terminal=false",
    "NoDisplay=true",
    // Firefox needs it to let the app come to the front on Wayland.
    "StartupNotify=true",
    `MimeType=x-scheme-handler/${scheme};`,
    "",
  ].join("\n");
}

const shellWord = (text: string): string => `'${text.replaceAll("'", `'"'"'`)}'`;

/**
 * The script that opens a link in the AppImage.
 *
 * A browser in a sandbox cannot mount an AppImage. While the app runs, its own
 * mount does the work. It is reached through /proc, because another user can
 * make a folder in /tmp with the same name after the app stops.
 */
export function appImageOpener({ appImage, execPath, pid }: { appImage: string; execPath: string; pid: number }): string {
  return [
    "#!/bin/sh",
    `app=${shellWord(appImage)}`,
    `exe=${shellWord(execPath)}`,
    `pid=${pid}`,
    'if [ -O "/proc/$pid" ] && [ "$(readlink "/proc/$pid/exe")" = "$exe" ]; then',
    '  mount="/proc/$pid/root${exe%/*}"',
    '  APPDIR="$mount" APPIMAGE="$app" "$mount/AppRun" "$@"',
    "  status=$?",
    // 126 and 127: the app stopped before AppRun started.
    '  [ "$status" -eq 126 ] || [ "$status" -eq 127 ] || exit "$status"',
    "fi",
    "if ! grep -q '^NoNewPrivs:[[:space:]]*1' /proc/self/status 2>/dev/null; then",
    '  exec "$app" "$@"',
    "fi",
    "tmp=$(mktemp -d) || exit 1",
    'TMPDIR="$tmp" APPIMAGE_EXTRACT_AND_RUN=1 "$app" "$@"',
    "status=$?",
    'rm -rf "$tmp"',
    'exit "$status"',
    "",
  ].join("\n");
}

/** Write a file only when it changes, and never leave half a file for a link that opens now. */
function writeWhole(file: string, content: string | Buffer, mode: number): void {
  try {
    if (fs.readFileSync(file).equals(Buffer.from(content))) return;
  } catch {
    // No file yet.
  }
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const part = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(part, content, { mode });
  fs.renameSync(part, file);
}

const run = (program: string, args: string[]): Promise<void> =>
  new Promise((resolve, reject) => {
    execFile(program, args, { timeout: TIMEOUT_MS }, (err) => (err ? reject(new Error(`${program} failed`, { cause: err })) : resolve()));
  });

/**
 * Write the entry and make it the default for the scheme.
 *
 * Args:
 *   appId: The id of this build. Skynet and Skynet Staging have an entry each.
 *   dataHome: The folder for the files that programs of this user share.
 *   execPath: The program of this app, in the mount when it is an AppImage.
 *   appImage: The AppImage that the app runs from, or null.
 *   icon: The PNG file of the app icon.
 */
export async function registerLinuxScheme({ appId, name, scheme, dataHome, execPath, appImage, icon }: {
  appId: string;
  name: string;
  scheme: string;
  dataHome: string;
  execPath: string;
  appImage: string | null;
  icon: string;
}): Promise<void> {
  const own = path.join(dataHome, appId);
  const entries = path.join(dataHome, "applications");
  const entry = `${appId}.url-handler.desktop`;
  let program = execPath;
  if (appImage) {
    program = path.join(own, "open-url");
    writeWhole(program, appImageOpener({ appImage, execPath, pid: process.pid }), 0o755);
  } else if (needsQuotes(execPath)) {
    // The package of "Skynet Staging" has a space in its path. A link has none.
    program = path.join(own, "app");
    fs.mkdirSync(own, { recursive: true });
    const part = `${program}.${process.pid}.tmp`;
    fs.symlinkSync(execPath, part);
    fs.renameSync(part, program);
  }
  // The mount of an AppImage goes away, and the entry stays.
  const iconCopy = path.join(own, "icon.png");
  writeWhole(iconCopy, fs.readFileSync(icon), 0o644);
  writeWhole(path.join(entries, entry), urlEntry({ name, program, scheme, icon: iconCopy }), 0o644);
  // Some desktops read the cache. A computer without this tool still takes the default of the next step.
  await run("update-desktop-database", [entries]).catch(() => {});
  await run("xdg-mime", ["default", entry, `x-scheme-handler/${scheme}`]);
}
