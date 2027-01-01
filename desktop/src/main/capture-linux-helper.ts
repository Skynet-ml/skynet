/// <reference lib="es2024.promise" />
/**
 * The capture helpers for KDE Plasma and Hyprland. They are T3 Code's own programs (MIT), built from its
 * pinned source. The user installs one in Settings: KDE gives a picture only to a program that it knows.
 */
import { execFile, spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { type Effects, type LinuxCapture, linuxWindow } from "./capture-linux-session";
import type { ScreenWindow } from "./capture-windows";
import { readPng } from "./linux-session";
import { CaptureSetupNeeded } from "./screen-capture";

const RUN_MS = 20_000;
const MAX_OUTPUT = 128 * 1024;
const MARKER = "X-Skynet-Capture-Helper=true";

export type HelperKind = "kde" | "hyprland";
export type SetupStatus = "not-installed" | "update-required" | "ready" | "missing" | "no-access" | "error";

export interface HelperPaths {
  /** The folder of the app with the files that it brings. */
  resources: string;
  /** The folder for the data of this user's programs. */
  dataHome: string;
}

const PROGRAM: Record<HelperKind, string> = { kde: "t3-kde-snap-shot", hyprland: "t3-hyprland-snap-shot" };

function placesOf(kind: HelperKind, { resources, dataHome }: HelperPaths) {
  return {
    bundled: path.join(resources, "engine", `${kind}-capture`, PROGRAM[kind]),
    program: path.join(dataHome, "skynet", `${kind}-capture`, PROGRAM[kind]),
    // KWin asks for this entry. Hyprland asks the user itself.
    entry: kind === "kde" ? path.join(dataHome, "applications", "skynet-kde-capture.desktop") : null,
  };
}

/** One argument in the Exec line of a .desktop entry. */
const execArgument = (value: string) => `"${value.replace(/[\\"`$]/g, "\\$&").replaceAll("\\", "\\\\").replaceAll("%", "%%")}"`;

const entryText = (program: string) =>
  [
    "[Desktop Entry]",
    "Type=Application",
    "Name=Skynet screenshots",
    "NoDisplay=true",
    `Exec=${execArgument(program)} check`,
    "X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2",
    MARKER,
    "",
  ].join("\n");

class NoAccess extends Error {}

/** Run a program. Its own error text names T3 Code, so nobody sees it. */
function run(program: string, args: string[], signal?: AbortSignal): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile(program, args, { timeout: RUN_MS, maxBuffer: MAX_OUTPUT, encoding: "utf8", signal }, (error, stdout, stderr) => {
      if (!error) resolve(stdout);
      else reject(stderr.includes("NoAuthorized") ? new NoAccess("KDE gives no access to the helper") : new Error("the capture helper failed"));
    });
  });
}

/** The bytes of a file, or null when there is none. A link throws: it could point to a file of something else. */
async function fileBytes(file: string): Promise<Buffer | null> {
  const stat = await fs.lstat(file).catch((error: NodeJS.ErrnoException) => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (!stat) return null;
  if (!stat.isFile()) throw new Error("a file of the capture helper is not a plain file");
  return fs.readFile(file);
}

/** Whether the helper works, and whether it can draw the flash and the flight. */
export async function helperState(kind: HelperKind, paths: HelperPaths): Promise<{ status: SetupStatus; effects: boolean }> {
  const state = (status: SetupStatus, effects = false) => ({ status, effects });
  try {
    const { bundled, program, entry } = placesOf(kind, paths);
    const own = await fileBytes(bundled);
    if (!own) return state("missing");
    const installed = await fileBytes(program);
    const installedEntry = entry && (await fileBytes(entry));
    if (!installed || (entry && !installedEntry)) return state("not-installed");
    if (!installed.equals(own) || (installedEntry && installedEntry.toString() !== entryText(program))) return state("update-required");
    const { feedbackAvailable } = JSON.parse(await run(program, ["check"])) as { feedbackAvailable?: unknown };
    return state("ready", feedbackAvailable === true);
  } catch (error) {
    return state(error instanceof NoAccess ? "no-access" : "error");
  }
}

/** Write a file next to its place first, so that no half file is ever in use. */
async function replaceFile(file: string, bytes: Buffer | string, mode: number): Promise<void> {
  const staged = `${file}.${randomUUID()}.tmp`;
  try {
    await fs.writeFile(staged, bytes, { mode, flag: "wx" });
    await fs.chmod(staged, mode);
    await fs.rename(staged, file);
  } finally {
    await fs.rm(staged, { force: true });
  }
}

/** Install or remove the helper, in the folders of this user only. */
export async function changeHelper(kind: HelperKind, paths: HelperPaths, action: "install" | "remove"): Promise<void> {
  const { bundled, program, entry } = placesOf(kind, paths);
  const before = entry && (await fileBytes(entry));
  if (before && !before.toString().split("\n").includes(MARKER)) throw new Error("another program uses the name of the capture helper");
  const folder = await fs.lstat(path.dirname(program)).catch(() => null);
  if (folder && !folder.isDirectory()) throw new Error("the folder of the capture helper is not a plain folder");
  await fileBytes(program);
  if (action === "remove") {
    if (entry) await fs.rm(entry, { force: true });
    await fs.rm(program, { force: true });
  } else {
    const own = await fileBytes(bundled);
    if (!own) throw new Error("this build has no capture helper");
    await fs.mkdir(path.dirname(program), { recursive: true });
    await replaceFile(program, own, 0o755);
    if (entry) {
      await fs.mkdir(path.dirname(entry), { recursive: true });
      await replaceFile(entry, entryText(program), 0o644);
    }
  }
  if (!entry) return;
  // KWin reads the entry from this index.
  await run("kbuildsycoca6", ["--noincremental"]);
  // The index also depends on the environment, which an AppImage changes. So do it again in that of the session.
  await run("systemd-run", ["--user", "--quiet", "--wait", "--collect", "--pipe", "--service-type=exec", "kbuildsycoca6", "--noincremental"]).catch(() => {});
}

/** The part of the helper that draws over the other windows. Null when it does not start. */
async function startEffects(program: string, folder: string, bounds: NonNullable<ScreenWindow["bounds"]>, effects: Effects) {
  const child = spawn(program, ["feedback", folder, JSON.stringify({ bounds, pid: process.pid, ...effects })], { stdio: ["pipe", "pipe", "ignore"] });
  const ready = Promise.withResolvers<boolean | null>();
  const landed = Promise.withResolvers<void>();
  const exited = Promise.withResolvers<void>();
  let over = false;
  let flying = false;
  let output = "";
  const close = () => {
    if (over) return;
    over = true;
    ready.resolve(null);
    landed.resolve();
    child.stdin.end('{"command":"close"}\n');
    setTimeout(() => child.kill(), 1_000).unref();
  };
  const readyLimit = setTimeout(close, 2_000).unref();
  const limit = setTimeout(close, 10_000).unref();
  child.stdin.on("error", close);
  child.once("error", () => {
    close();
    exited.resolve();
  });
  child.once("close", () => {
    over = true;
    clearTimeout(readyLimit);
    clearTimeout(limit);
    ready.resolve(null);
    landed.resolve();
    exited.resolve();
  });
  child.stdout.setEncoding("utf8").on("data", (chunk: string) => {
    output += chunk;
    if (output.length > 4_096) return close();
    const lines = output.split("\n");
    output = lines.pop()!;
    for (const line of lines) {
      try {
        const { event, animate } = JSON.parse(line) as { event: string; animate?: unknown };
        if (event === "ready") {
          clearTimeout(readyLimit);
          ready.resolve(animate === true);
        } else if (event === "landed") landed.resolve();
        else if (event === "done") close();
      } catch {
        close();
      }
    }
  });
  const animationStarted = await ready.promise;
  if (animationStarted === null) {
    close();
    await exited.promise;
    return null;
  }
  return {
    animationStarted,
    exited: exited.promise,
    close,
    async animateTo(title: string, frame: NonNullable<ScreenWindow["bounds"]>) {
      if (over || !animationStarted) return;
      if (!flying) child.stdin.write(`${JSON.stringify({ command: "animate", title, frame })}\n`);
      flying = true;
      await landed.promise;
    },
    async complete() {
      if (flying) await landed.promise;
      close();
      await exited.promise;
    },
  };
}

/** Take the window in front. Null when this build has no helper: no step of the user could help then, so the picker opens. */
export async function captureWithHelper(kind: HelperKind, paths: HelperPaths, effects: Effects): Promise<LinuxCapture | null> {
  let state = await helperState(kind, paths);
  // An update of the app brings a new helper. Hyprland needs nothing more than the file.
  if (kind === "hyprland" && state.status === "update-required") {
    await changeHelper(kind, paths, "install").catch(() => {});
    state = await helperState(kind, paths);
  }
  if (state.status === "missing") return null;
  if (state.status !== "ready") throw new CaptureSetupNeeded();
  const { program } = placesOf(kind, paths);
  const newFolder = () => fs.mkdtemp(path.join(os.tmpdir(), "skynet-capture-"));
  const removeFolder = (folder: string) => fs.rm(folder, { recursive: true, force: true });
  const folder = await newFolder();
  let kept = false;
  try {
    const answer = JSON.parse(await run(program, ["capture", folder])) as { window: unknown };
    const png = await readPng(path.join(folder, "capture.png"));
    const window = answer.window ? linuxWindow(answer.window) : undefined;
    const drawn = state.effects && window && (effects.flash || effects.animate) ? await startEffects(program, folder, window.bounds, effects) : null;
    if (drawn) {
      kept = true;
      void drawn.exited.then(() => removeFolder(folder)).catch(() => {});
    }
    const activation = new AbortController();
    let title = "";
    return {
      png,
      ...(window && { window }),
      feedback: {
        animationStarted: drawn?.animationStarted ?? false,
        activate: async (target) => {
          title = target;
          if (kind === "hyprland") return void (await run(program, ["activate", String(process.pid), target], activation.signal));
          const own = await newFolder();
          await run(program, ["activate", own, String(process.pid), target], activation.signal).finally(() => removeFolder(own));
        },
        animateTo: async (frame) => drawn?.animateTo(title, frame),
        complete: async () => {
          await drawn?.complete();
          activation.abort();
        },
        close: () => {
          drawn?.close();
          activation.abort();
        },
      },
    };
  } finally {
    if (!kept) await removeFolder(folder);
  }
}
