import fs from "node:fs";
import path from "node:path";
import type { IpcMain, IpcMainInvokeEvent } from "electron";
import { encodeTask, logonTask, registerTask, removeTask, taskName, taskWorks } from "./background-task-win32";
import { isWindows } from "./platform";

/**
 * Chats go on after the user quits the app, and the app starts again at login.
 *
 * The service is the app itself, without a window. The local API holds the
 * engine by a pipe, and this app holds the local API, Postgres and the
 * containers. A second program for the engine would mean two owners of one data
 * folder. So the app stays the only owner: with the service on, a quit only
 * hides the app, and launchd (Task Scheduler on Windows) starts the same app
 * hidden at the next login. The single-instance lock of the data folder keeps a
 * second copy out.
 */

/** The start argument that the login item gives: run the chats, and show no window. */
export const BACKGROUND_FLAG = "--background-service";

/** The state that the settings row shows. frontend/src/features/background-service/types.ts has the same words. */
export type ServiceState =
  | { status: "unavailable"; reason: "unsupported" }
  | { status: "off" }
  | { status: "running"; version: string; updateReady: boolean }
  | { status: "broken"; logPath: string };

const ACTIONS = ["install", "remove", "restart", "repair"] as const;
export type ServiceAction = (typeof ACTIONS)[number];

export interface BackgroundServiceOptions {
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  platform: NodeJS.Platform;
  packaged: boolean;
  /** The program of this app. */
  execPath: string;
  /** The id of this build, so Skynet and Skynet Staging have a login item each. */
  appId: string;
  version: string;
  homeDir: string;
  /** The user's LaunchAgents folder. On Windows, the folder that keeps the app's copy of the task. */
  agentsDir: string;
  /** `DOMAIN\name` of the Windows user. */
  windowsUser: string;
  logPath: string;
  updateReady: () => boolean;
  /** Start the ready update, or restart the local services. */
  restart: () => void;
  log: (line: string) => void;
}

export interface BackgroundService {
  /** Whether the user turned it on and the login item starts this copy of the app. */
  on(): boolean;
}

const escapeXml = (text: string): string => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");

/** The launchd job that starts this app hidden at login. */
export function loginItem(options: Pick<BackgroundServiceOptions, "execPath" | "appId" | "homeDir" | "logPath">): string {
  const text = (value: string) => `<string>${escapeXml(value)}</string>`;
  return [
    `<?xml version="1.0" encoding="UTF-8"?>`,
    `<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">`,
    `<plist version="1.0">`,
    `<dict>`,
    `  <key>Label</key>`,
    `  ${text(`${options.appId}.background`)}`,
    // System Settings > Login Items shows the name of the app in place of the name of a developer.
    `  <key>AssociatedBundleIdentifiers</key>`,
    `  ${text(options.appId)}`,
    `  <key>ProgramArguments</key>`,
    `  <array>`,
    `    ${text(options.execPath)}`,
    `    ${text(BACKGROUND_FLAG)}`,
    `  </array>`,
    `  <key>WorkingDirectory</key>`,
    `  ${text(options.homeDir)}`,
    `  <key>RunAtLoad</key>`,
    `  <true/>`,
    // A crash starts it again. An exit with 0 does not: that is an update, a real quit, or a second copy that found the first.
    `  <key>KeepAlive</key>`,
    `  <dict>`,
    `    <key>SuccessfulExit</key>`,
    `    <false/>`,
    `  </dict>`,
    `  <key>ThrottleInterval</key>`,
    `  <integer>10</integer>`,
    // The database and the containers need time to stop.
    `  <key>ExitTimeOut</key>`,
    `  <integer>90</integer>`,
    // launchd slows the default type down.
    `  <key>ProcessType</key>`,
    `  <string>Interactive</string>`,
    `  <key>StandardOutPath</key>`,
    `  ${text(options.logPath)}`,
    `  <key>StandardErrorPath</key>`,
    `  ${text(options.logPath)}`,
    `</dict>`,
    `</plist>`,
    ``,
  ].join("\n");
}

/** Only an installed app has a path that is still there at the next login. */
function supported({ platform, packaged, execPath }: BackgroundServiceOptions): boolean {
  if (isWindows(platform)) return packaged;
  // macOS runs a downloaded app that was not moved from a random read-only path, and a disk image goes away.
  return platform === "darwin" && packaged && !execPath.includes("/AppTranslocation/") && !execPath.startsWith("/Volumes/");
}

/**
 * Keep the login item, and answer the settings row.
 *
 * Nothing here calls launchctl. Loading the job now would start a second copy
 * beside this one, and unloading it would stop the app that asks. launchd reads
 * the folder at each login, and until then this open app does the work. Windows
 * reads no folder, so it gets the task, and the app keeps a copy to compare.
 */
export function setupBackgroundService(options: BackgroundServiceOptions): BackgroundService {
  const onWindows = isWindows(options.platform);
  const file = path.join(options.agentsDir, `${options.appId}.background.${onWindows ? "xml" : "plist"}`);
  const task = taskName(options.appId, options.windowsUser);
  const wanted = onWindows
    ? encodeTask(logonTask({ execPath: options.execPath, flag: BACKGROUND_FLAG, homeDir: options.homeDir, userId: options.windowsUser, name: options.appId }))
    : Buffer.from(loginItem(options));

  const saved = (): Buffer | null => {
    try {
      return fs.readFileSync(file);
    } catch (err) {
      if ((err as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw err;
    }
  };
  const state = (): ServiceState => {
    if (!supported(options)) return { status: "unavailable", reason: "unsupported" };
    const found = saved();
    if (found === null) return { status: "off" };
    if (!found.equals(wanted)) return { status: "broken", logPath: options.logPath };
    return { status: "running", version: options.version, updateReady: options.updateReady() };
  };
  const write = (): void => {
    fs.mkdirSync(options.agentsDir, { recursive: true });
    // launchd must never read half a file.
    const part = `${file}.${process.pid}.tmp`;
    fs.writeFileSync(part, wanted, { mode: 0o600 });
    fs.renameSync(part, file);
  };

  // A quit cannot wait for Windows, so it uses the last answer. Before the first one the task counts as good: it can be what started this app.
  let works = true;
  let asked = 0;
  const windowsState = async (): Promise<ServiceState> => {
    const now = state();
    if (now.status !== "running") return now;
    const turn = ++asked;
    const answer = await taskWorks(task);
    if (turn === asked) works = answer;
    return answer ? now : { status: "broken", logPath: options.logPath };
  };
  const windowsAct = async (action: ServiceAction): Promise<ServiceState> => {
    if (action === "install" || action === "repair") {
      write();
      // The copy stays after a refusal, so the row says that it does not work and offers the repair.
      await registerTask(task, file).catch((err: Error) => options.log(`background service: ${err.message}`));
    } else if (action === "remove") {
      await removeTask(task);
      fs.rmSync(file, { force: true });
    } else if (state().status === "running") options.restart();
    return windowsState();
  };

  options.ipcMain.handle("background-service:state", (event) => (options.fromAppPage(event) ? (onWindows ? windowsState() : state()) : null));
  options.ipcMain.handle("background-service:act", (event, action: unknown) => {
    if (!options.fromAppPage(event) || !ACTIONS.includes(action as ServiceAction)) return null;
    if (!supported(options)) return state();
    options.log(`background service: ${String(action)}`);
    if (onWindows) return windowsAct(action as ServiceAction);
    if (action === "install" || action === "repair") write();
    else if (action === "remove") fs.rmSync(file, { force: true });
    else if (state().status === "running") options.restart();
    return state();
  });

  if (onWindows) void windowsState().catch((err: Error) => options.log(`background service: ${err.message}`));

  return {
    on: () => {
      try {
        return state().status === "running" && works;
      } catch (err) {
        // A quit must not fail because of the login item: the app then quits for real.
        options.log(`background service: ${err instanceof Error ? err.message : String(err)}`);
        return false;
      }
    },
  };
}
