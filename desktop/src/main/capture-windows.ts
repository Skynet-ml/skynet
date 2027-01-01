import { type ChildProcess, execFile, spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

/** A window on the screen, as the system lists it: front to back. */
export interface ScreenWindow {
  /** The CGWindowID or the Windows handle, the same number that Electron puts in a window source id. */
  id: number;
  pid: number;
  app: string;
  title: string;
  /** Where it is on the screens, in points; on Windows in real pixels. */
  bounds?: { x: number; y: number; width: number; height: number };
}

export interface WindowList {
  /** The process of the app in front. */
  front: number;
  windows: ScreenWindow[];
}

/** The scripts go over stdin: some security tools stop osascript for a long argument. */
const JXA = ["-l", "JavaScript", "-"];

const WINDOWS_SCRIPT = `
ObjC.import("CoreGraphics");
ObjC.import("AppKit");
function run() {
  const app = $.NSWorkspace.sharedWorkspace.frontmostApplication;
  const list = $.CGWindowListCopyWindowInfo($.kCGWindowListOptionOnScreenOnly | $.kCGWindowListExcludeDesktopElements, $.kCGNullWindowID);
  $.CFMakeCollectable(list);
  const windows = [];
  for (let i = 0; i < $.CFArrayGetCount(list); i++) {
    const w = ObjC.castRefToObject($.CFArrayGetValueAtIndex(list, i));
    if (w.objectForKey("kCGWindowLayer").js !== 0 || !(w.objectForKey("kCGWindowAlpha").js > 0)) continue;
    const b = ObjC.deepUnwrap(w.objectForKey("kCGWindowBounds"));
    if (b.Width < 40 || b.Height < 40) continue;
    windows.push({
      id: w.objectForKey("kCGWindowNumber").js,
      pid: w.objectForKey("kCGWindowOwnerPID").js,
      app: String(ObjC.unwrap(w.objectForKey("kCGWindowOwnerName")) || ""),
      title: String(ObjC.unwrap(w.objectForKey("kCGWindowName")) || ""),
      bounds: { x: b.X, y: b.Y, width: b.Width, height: b.Height },
    });
  }
  return JSON.stringify({ front: app.isNil() ? -1 : app.processIdentifier, windows });
}`;

// The preflight only reads the permission; it never shows the macOS question.
const PERMISSION_SCRIPT = `
ObjC.bindFunction("CGPreflightScreenCaptureAccess", ["bool", []]);
ObjC.import("CoreGraphics");
String(Boolean($.CGPreflightScreenCaptureAccess()));`;

// As T3 Code: a key typed since both keys were up means normal typing, not the shortcut.
const BOTH_SHIFTS_SCRIPT = `
ObjC.import("AppKit");
$.NSApplication.sharedApplication.setActivationPolicy($.NSApplicationActivationPolicyProhibited);
ObjC.import("CoreGraphics");
ObjC.import("unistd");
function run() {
  const both = 0x2 | 0x4;
  const keyDowns = () => $.CGEventSourceCounterForEventType(0, $.kCGEventKeyDown);
  let active = false;
  let idle = keyDowns();
  console.log("ready");
  while ($.getppid() !== 1) {
    const flags = $.CGEventSourceFlagsState(0);
    const pressed = (flags & both) === both;
    if (pressed && !active && keyDowns() === idle) console.log("trigger");
    active = pressed;
    if ((flags & both) === 0) idle = keyDowns();
    delay(0.05);
  }
}`;

export function runScript(script: string, timeout = 5_000): Promise<string> {
  return new Promise((resolve, reject) => {
    const child = execFile("/usr/bin/osascript", JXA, { timeout, killSignal: "SIGKILL", maxBuffer: 4 * 1024 * 1024 }, (err, stdout) =>
      err ? reject(err) : resolve(stdout.trim()),
    );
    // A write error means that osascript already ended; the callback reports it.
    child.stdin?.on("error", () => {});
    child.stdin?.end(script);
  });
}

/**
 * Drop the helper windows of an app: a window without a title stays only when
 * its app has no window with one.
 */
export function realWindows(list: WindowList): WindowList {
  const titled = new Set(list.windows.filter(({ title }) => title.trim()).map(({ pid }) => pid));
  return { ...list, windows: list.windows.filter(({ pid, title }) => title.trim() !== "" || !titled.has(pid)) };
}

export async function listScreenWindows(): Promise<WindowList> {
  return realWindows(JSON.parse(await runScript(WINDOWS_SCRIPT)) as WindowList);
}

/**
 * Whether macOS gives the permission to a process that starts now. This app
 * keeps its old answer until a restart, so the two answers can differ.
 */
export async function allowedAfterRestart(): Promise<boolean> {
  return (await runScript(PERMISSION_SCRIPT)) === "true";
}

/** Run the macOS capture program into a private file. Null when it made no picture and named no error. */
async function screencapture(args: string[], timeout: number): Promise<Buffer | null> {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-capture-"));
  const file = path.join(dir, "picture.png");
  try {
    const failed = await new Promise<boolean>((resolve) => {
      execFile("/usr/sbin/screencapture", [...args, "-x", "-t", "png", file], { timeout }, (err, _out, problem) => resolve(err !== null && problem.trim() !== ""));
    });
    if (failed) throw new Error("screencapture failed");
    return fs.existsSync(file) ? await fs.promises.readFile(file) : null;
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
}

/** Take the picture of one window, without its shadow and without the macOS sound. */
export async function captureWindow(id: number): Promise<Buffer> {
  const png = await screencapture(["-l", String(id), "-o"], 15_000);
  if (!png) throw new Error("the window is gone");
  return png;
}

/**
 * Let the user draw a rectangle on any screen. macOS draws the overlay itself,
 * so no page of this app ever holds a picture of the whole screen. Null after Esc.
 */
export function captureArea(): Promise<Buffer | null> {
  return screencapture(["-i", "-s"], 120_000);
}

/** Electron has no shortcut of two Shift keys, so a small macOS helper watches them. Resolves to its stop. */
export function watchBothShifts(onTrigger: () => void, onLost: () => void): Promise<() => void> {
  const child = spawn("/usr/bin/osascript", JXA, { stdio: ["pipe", "ignore", "pipe"] });
  const watch = watchHelper(child, 5_000, onTrigger, onLost);
  child.stdin.end(BOTH_SHIFTS_SCRIPT);
  return watch;
}

/** Follow a helper that writes "ready" and then "trigger" for each press to its error output. Resolves to its stop. */
export function watchHelper(child: ChildProcess, startMs: number, onTrigger: () => void, onLost: () => void): Promise<() => void> {
  return new Promise((resolve, reject) => {
    let ready = false;
    let ended = false;
    let rest = "";
    const stop = () => {
      ended = true;
      clearTimeout(timer);
      child.kill();
    };
    const fail = () => {
      if (ended) return;
      stop();
      if (ready) onLost();
      else reject(new Error("the shortcut helper did not start"));
    };
    const timer = setTimeout(fail, startMs);
    child.stderr?.on("data", (chunk: Buffer) => {
      const lines = (rest + chunk.toString()).split("\n");
      rest = lines.pop() ?? "";
      for (const line of lines) {
        if (ended) return;
        if (line.trim() === "ready" && !ready) {
          ready = true;
          clearTimeout(timer);
          resolve(stop);
        } else if (line.trim() === "trigger" && ready) onTrigger();
      }
    });
    child.once("error", fail);
    child.once("exit", fail);
    child.stdin?.on("error", () => {});
  });
}
