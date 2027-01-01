/** Install and turn on the GNOME extension that takes the window in front (gnome-extension/), as T3 Code does it. */
import fs from "node:fs/promises";
import path from "node:path";
import type { HelperPaths } from "./capture-linux-helper";
import type { BusConnection } from "./linux-session";

export const GNOME_UUID = "snap-shot@skynetml.com";
const FILES = ["metadata.json", "extension.js", "captureService.js", "captureFeedback.js", "feedbackGeometry.js", "LICENSE"];
const SHELL = { destination: "org.gnome.Shell", path: "/org/gnome/Shell" };
const EXTENSIONS = "org.gnome.Shell.Extensions";
/** The states of an extension in GNOME. */
const ACTIVE = 1;
const FAILED = [3, 4];

export type GnomeStatus = "unsupported" | "not-installed" | "update-required" | "restart-required" | "extensions-disabled" | "disabled" | "ready" | "error";

interface Metadata {
  version: number;
  "shell-version": string[];
}

const bundleOf = ({ resources }: HelperPaths) => path.join(resources, "gnome-extension");
const targetOf = ({ dataHome }: HelperPaths) => path.join(dataHome, "gnome-shell", "extensions", GNOME_UUID);

async function readMetadata(folder: string): Promise<Metadata> {
  const raw = JSON.parse(await fs.readFile(path.join(folder, "metadata.json"), "utf8")) as Partial<Metadata> & { uuid?: unknown };
  if (raw.uuid !== GNOME_UUID || typeof raw.version !== "number" || !Array.isArray(raw["shell-version"])) throw new Error("the metadata of the extension is not usable");
  return raw as Metadata;
}

const missing = (error: NodeJS.ErrnoException) => {
  if (error.code !== "ENOENT") throw error;
  return null;
};

/** The metadata of the installed copy; null when it has none. A damaged copy counts as an old one, so that an install can repair it. */
const readInstalled = (folder: string) =>
  readMetadata(folder).catch((error: NodeJS.ErrnoException) => (error.code ? missing(error) : { version: 0, "shell-version": [] }));

/** Copy the extension of this app to the folder of the user. The old copy stays in a backup folder. */
export async function installGnomeExtension(paths: HelperPaths): Promise<void> {
  const bundle = bundleOf(paths);
  const target = targetOf(paths);
  const parent = path.dirname(target);
  const { version } = await readMetadata(bundle);
  await fs.mkdir(parent, { recursive: true });
  const existing = await fs.lstat(target).catch(missing);
  if (existing && !existing.isDirectory()) throw new Error("the folder of the extension is not a plain folder");
  if (existing && ((await readInstalled(target))?.version ?? 0) > version) throw new Error("a newer extension is installed");
  const staged = await fs.mkdtemp(path.join(parent, ".skynet-capture-install-"));
  try {
    for (const name of FILES) {
      await fs.copyFile(path.join(bundle, name), path.join(staged, name));
      await fs.chmod(path.join(staged, name), 0o644);
    }
    await fs.chmod(staged, 0o755);
    let backup: string | undefined;
    if (existing) {
      const backups = path.join(paths.dataHome, "skynet", "extension-backups");
      await fs.mkdir(backups, { recursive: true });
      backup = path.join(await fs.mkdtemp(path.join(backups, "capture-")), GNOME_UUID);
      await fs.rename(target, backup);
    }
    try {
      await fs.rename(staged, target);
    } catch (error) {
      if (backup) await fs.rename(backup, target);
      throw error;
    }
  } finally {
    await fs.rm(staged, { recursive: true, force: true });
  }
}

/** What GNOME and the folder of the user say about the extension. `detail` is GNOME's own text of an error. */
export async function gnomeState(connection: BusConnection, paths: HelperPaths): Promise<{ status: GnomeStatus; detail?: string }> {
  try {
    const [shell, [raw], bundled, installed] = await Promise.all([
      connection.properties(SHELL.destination, SHELL.path, EXTENSIONS),
      connection.call({ ...SHELL, interface: EXTENSIONS, member: "GetExtensionInfo", signature: "s", body: [GNOME_UUID] }),
      readMetadata(bundleOf(paths)),
      readInstalled(targetOf(paths)),
    ]);
    const info = raw as { state?: { value: number }; version?: { value: number }; error?: { value: string } };
    const loaded = info.state?.value;
    const loadedVersion = info.version?.value;
    if (!bundled["shell-version"].includes(String(shell?.ShellVersion).split(".")[0]!)) return { status: "unsupported" };
    if (!loaded && !installed) return { status: "not-installed" };
    if ((installed?.version ?? loadedVersion ?? 0) < bundled.version) return { status: "update-required" };
    // GNOME on Wayland reads a new extension only at the next sign-in.
    if (installed && (!loaded || (loadedVersion && installed.version > loadedVersion))) return { status: "restart-required" };
    if (!shell?.UserExtensionsEnabled) return { status: "extensions-disabled" };
    if (loaded === ACTIVE) return { status: "ready" };
    if (loaded && FAILED.includes(loaded)) return { status: "error", ...(info.error?.value && { detail: info.error.value }) };
    return { status: "disabled" };
  } catch {
    return { status: "error" };
  }
}

/** Do the step that the user chose. */
export async function changeGnome(connection: BusConnection, paths: HelperPaths, action: "install" | "enable" | "disable"): Promise<void> {
  const { status } = await gnomeState(connection, paths);
  if (action === "install") {
    if (status !== "not-installed" && status !== "update-required") throw new Error(`the extension cannot be installed: ${status}`);
    return installGnomeExtension(paths);
  }
  if (action === "enable" && status !== "disabled") throw new Error(`the extension cannot be turned on: ${status}`);
  const [done] = await connection.call({ ...SHELL, interface: EXTENSIONS, member: action === "enable" ? "EnableExtension" : "DisableExtension", signature: "s", body: [GNOME_UUID] });
  if (done !== true) throw new Error("GNOME did not load the extension");
}
