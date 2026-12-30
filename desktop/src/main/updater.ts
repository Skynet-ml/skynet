import { execFile } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import os from "node:os";
import path from "node:path";
import { Readable, Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
import type { ReadableStream as NodeReadableStream } from "node:stream/web";
import { app, autoUpdater, dialog, Menu, net, shell, type BrowserWindow, type IpcMain, type IpcMainInvokeEvent, type MenuItemConstructorOptions, webContents, type WebContents } from "electron";
import { hostedAppOrigin } from "./app-url";
import { isWindows, type Platform } from "./platform";
import { WINDOWS_TITLEBAR_HEIGHT } from "./theme";

/** Hosted API origin for each build target. Same values as HOSTED_TARGET_URLS in backend/core/config.py. */
export const HOSTED_API_ORIGINS = {
  production: "https://api.skynetml.com",
  staging: "https://api-staging.skynetml.com",
} as const;

const CHECK_INTERVAL_MS = 60 * 60 * 1000;
const PROGRESS_INTERVAL_MS = 250;
// Squirrel's own download had the system request timeout; ours stops when no byte arrives for this long.
const DOWNLOAD_IDLE_MS = 60 * 1000;

/** The hosted API this build asks for updates. Same stamp rule as hostedAppOrigin: no stamp means production. */
export function hostedApiOrigin(stamp: string | null): string {
  return stamp?.trim().toLowerCase() === "staging" ? HOSTED_API_ORIGINS.staging : HOSTED_API_ORIGINS.production;
}

/** The build-target stamp in the bundled backend, or null when there is none. */
export function readStamp(resourcesDir: string): string | null {
  const file = path.join(resourcesDir, "backend", "core", "hosted_target.txt");
  return fs.existsSync(file) ? fs.readFileSync(file, "utf8") : null;
}

/** The Squirrel feed URL, the same shape as Claude for Mac's. */
export function feedUrl(apiOrigin: string, arch: string, version: string): string {
  return `${apiOrigin}/api/desktop/darwin/${arch}/squirrel/update?${new URLSearchParams({ version })}`;
}

/**
 * The Team ID in `codesign -dv` output, or null for an ad-hoc or unsigned
 * app. codesign prints `TeamIdentifier=not set` for an ad-hoc signature.
 */
export function teamIdFromCodesign(output: string): string | null {
  if (/^Signature=adhoc$/m.test(output)) return null;
  const match = /^TeamIdentifier=([A-Z0-9]{10})$/m.exec(output);
  return match ? match[1] : null;
}

/**
 * Why the updater stays off, or null when it can run. Squirrel.Mac installs
 * a build only when its signature meets the running app's designated
 * requirement, so an ad-hoc app can never update.
 */
export function updateOffReason(opts: { isPackaged: boolean; env: NodeJS.ProcessEnv; teamId: string | null }): string | null {
  if (!opts.isPackaged) return "the app is not packaged";
  if (opts.env.SKYNET_DESKTOP_NO_UPDATE === "1") return "SKYNET_DESKTOP_NO_UPDATE=1";
  if (!opts.teamId) return "the app has no Developer ID signature";
  return null;
}

function readTeamId(): Promise<string | null> {
  // execPath is Skynet.app/Contents/MacOS/Skynet. codesign writes the details to stderr.
  const bundle = path.resolve(process.execPath, "..", "..", "..");
  return new Promise((resolve) => {
    execFile("/usr/bin/codesign", ["-dv", bundle], (err, stdout, stderr) => {
      resolve(err ? null : teamIdFromCodesign(`${stdout}\n${stderr}`));
    });
  });
}

type UpdaterState = {
  offReason: string | null;
  downloaded: boolean;
  /** Squirrel runs one check at a time, from the check through the download. A second call fails with an error. */
  checking: boolean;
  downloading: boolean;
  manualCheck: boolean;
};

/**
 * What a check request does now. Only "check" calls checkForUpdates:
 * Squirrel's check command does not run twice at once, so a call during a
 * check or a download fails and would show a false error.
 */
export function checkStep(state: Pick<UpdaterState, "offReason" | "downloaded" | "checking" | "downloading">):
  | "off"
  | "downloaded"
  | "downloading"
  | "checking"
  | "check" {
  if (state.offReason) return "off";
  if (state.downloaded) return "downloaded";
  if (state.downloading) return "downloading";
  if (state.checking) return "checking";
  return "check";
}

/** What the in-window update button shows. "none" hides it. */
export type UpdateStatus = "none" | "downloading" | "ready" | "installing";

/** The update button status after an updater event. */
export function nextUpdateStatus(
  status: UpdateStatus,
  event: "available" | "downloaded" | "install" | "error",
): UpdateStatus {
  switch (event) {
    case "available":
      return "downloading";
    case "downloaded":
      return "ready";
    case "install":
      return status === "ready" ? "installing" : status;
    case "error":
      // A failed download hides the button. A failed install keeps the ready update.
      if (status === "downloading") return "none";
      if (status === "installing") return "ready";
      return status;
  }
}

/** How much of the update zip has arrived. `total` is null when the server sends no size. */
export type UpdateProgress = { received: number; total: number | null; secondsLeft: number | null };

/** Seconds until the download ends at its average speed so far, or null before the speed is known. */
export function secondsLeft(received: number, total: number | null, elapsedMs: number): number | null {
  if (total === null || received <= 0 || elapsedMs < 1000) return null;
  return Math.max(0, Math.ceil(((total - received) * elapsedMs) / received / 1000));
}

let updateStatus: UpdateStatus = "none";
let statusListener: (status: UpdateStatus) => void = () => {};
let updateProgress: UpdateProgress | null = null;
let progressListener: (progress: UpdateProgress | null) => void = () => {};
let progressSentAt = 0;

/** The status the update button shows now. */
export function currentUpdateStatus(): UpdateStatus {
  return updateStatus;
}

/** Call the listener each time the update button status changes. */
export function onUpdateStatus(listener: (status: UpdateStatus) => void): void {
  statusListener = listener;
}

/** The download progress the update button shows now, or null outside a download. */
export function currentUpdateProgress(): UpdateProgress | null {
  return updateProgress;
}

/** Call the listener when the download progress changes, at most four times a second. */
export function onUpdateProgress(listener: (progress: UpdateProgress | null) => void): void {
  progressListener = listener;
}

function moveUpdateProgress(progress: UpdateProgress | null): void {
  updateProgress = progress;
  const now = Date.now();
  const last = progress !== null && progress.received === progress.total;
  if (progress !== null && !last && now - progressSentAt < PROGRESS_INTERVAL_MS) return;
  progressSentAt = now;
  progressListener(progress);
}

function moveUpdateStatus(event: Parameters<typeof nextUpdateStatus>[1]): void {
  const next = nextUpdateStatus(updateStatus, event);
  if (next === updateStatus) return;
  updateStatus = next;
  if (next !== "downloading" && updateProgress !== null) moveUpdateProgress(null);
  statusListener(next);
}

/** Quit and open the downloaded build. Does nothing when no update is ready. */
export function installUpdate(): void {
  if (updateStatus !== "ready") return;
  moveUpdateStatus("install");
  autoUpdater.quitAndInstall();
}

/** The Squirrel.Mac feed answer for a newer build. */
export type FeedUpdate = { url: string; name?: string; notes?: string; pub_date?: string };

/** Ask the hosted feed for a newer build. Null means no update (HTTP 204). */
async function fetchFeed(url: string): Promise<FeedUpdate | null> {
  const res = await net.fetch(url, { cache: "no-store" });
  if (res.status === 204) return null;
  if (!res.ok) throw new Error(`the feed answered HTTP ${res.status}`);
  const body = (await res.json()) as Partial<FeedUpdate> | null;
  if (typeof body?.url !== "string") throw new Error("the feed answer has no url");
  return body as FeedUpdate;
}

/** Download the update zip to `file` and report the bytes as they arrive. Fails when no byte arrives for `idleMs`. */
export async function downloadZip(
  url: string,
  file: string,
  report: (progress: UpdateProgress) => void,
  idleMs = DOWNLOAD_IDLE_MS,
): Promise<void> {
  const abort = new AbortController();
  let timer: NodeJS.Timeout | undefined;
  const touch = (): void => {
    clearTimeout(timer);
    timer = setTimeout(() => abort.abort(new Error("the download stalled")), idleMs);
  };
  touch();
  try {
    const res = await net.fetch(url, { cache: "no-store", signal: abort.signal });
    if (!res.ok || !res.body) throw new Error(`the download answered HTTP ${res.status}`);
    const size = Number(res.headers.get("content-length"));
    const total = Number.isFinite(size) && size > 0 ? size : null;
    const started = Date.now();
    let received = 0;
    report({ received, total, secondsLeft: null });
    const counter = new Transform({
      transform(chunk: Buffer, _encoding, done) {
        touch();
        received += chunk.length;
        report({ received, total, secondsLeft: secondsLeft(received, total, Date.now() - started) });
        done(null, chunk);
      },
    });
    await pipeline(Readable.fromWeb(res.body as NodeReadableStream), counter, fs.createWriteStream(file), {
      signal: abort.signal,
    });
  } catch (err) {
    // The stream throws a generic AbortError; the log should say why.
    throw abort.signal.aborted ? abort.signal.reason : err;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Serve the downloaded zip to Squirrel.Mac on a loopback port, the way
 * electron-updater does. Squirrel has no progress events, so the app
 * downloads the zip itself and Squirrel only copies it, verifies its
 * signature and installs it. A random path keeps other local programs from
 * guessing the URLs.
 */
export async function serveToSquirrel(file: string, update: FeedUpdate): Promise<{ feed: string; close: () => void }> {
  const token = crypto.randomBytes(16).toString("hex");
  let base = "";
  const server = http.createServer((req, res) => {
    if (req.method === "GET" && req.url === `/${token}/feed`) {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ ...update, url: `${base}/update.zip` }));
      return;
    }
    if (req.method === "GET" && req.url === `/${token}/update.zip`) {
      // A late request can arrive after cleanup removed the zip; it must not crash the main process.
      let size: number;
      try {
        size = fs.statSync(file).size;
      } catch {
        res.writeHead(404).end();
        return;
      }
      res.writeHead(200, { "content-type": "application/zip", "content-length": size });
      fs.createReadStream(file)
        .on("error", () => res.destroy())
        .pipe(res);
      return;
    }
    res.writeHead(404).end();
  });
  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}/${token}`;
  return { feed: `${base}/feed`, close: () => server.close() };
}

/**
 * Go one page back or forward, as the browser's own keys do. The page gets the
 * key first, so a text editor that uses it keeps it. A page of another scheme is
 * the sign-in window's own page, and the web app never goes back to it.
 */
export function goInHistory(contents: Pick<WebContents, "navigationHistory"> | null, step: -1 | 1): void {
  const history = contents?.navigationHistory;
  if (!history?.canGoToOffset(step)) return;
  const at = history.getActiveIndex();
  const scheme = (index: number) => history.getEntryAtIndex(index).url.split(":")[0] === "file";
  if (scheme(at) === scheme(at + step)) history.goToOffset(step);
}

const historyMenu = (): MenuItemConstructorOptions => ({
  label: "Go",
  submenu: [
    { label: "Back", accelerator: "CmdOrCtrl+[", click: () => goInHistory(webContents.getFocusedWebContents(), -1) },
    { label: "Forward", accelerator: "CmdOrCtrl+]", click: () => goInHistory(webContents.getFocusedWebContents(), 1) },
  ],
});

/** The app menu: Electron's default menu, with the Skynet About window and the update items in the app submenu. */
export function appMenuTemplate(downloaded: boolean, check: () => void, onAbout: () => void): MenuItemConstructorOptions[] {
  const updateItems: MenuItemConstructorOptions[] = [];
  if (downloaded) updateItems.push({ label: "Restart to Update", click: installUpdate });
  updateItems.push({ label: "Check for Updates…", click: check });
  return [
    {
      label: app.name,
      submenu: [
        { label: `About ${app.name}`, click: onAbout },
        { type: "separator" },
        ...updateItems,
        { type: "separator" },
        { role: "services" },
        { type: "separator" },
        { role: "hide" },
        { role: "hideOthers" },
        { role: "unhide" },
        { type: "separator" },
        { role: "quit" },
      ],
    },
    { role: "fileMenu" },
    { role: "editMenu" },
    { role: "viewMenu" },
    historyMenu(),
    { role: "windowMenu" },
  ];
}

/**
 * The Windows menu. Windows has no automatic updates, so Help opens the download
 * page. There is no Window menu, so File keeps Minimize and its Ctrl+M.
 */
export function windowsMenuTemplate(onDownload: () => void, onAbout: () => void): MenuItemConstructorOptions[] {
  return [
    { role: "fileMenu", submenu: [{ role: "minimize" }, { role: "quit" }] },
    { role: "editMenu" },
    { role: "viewMenu" },
    historyMenu(),
    {
      label: "Help",
      submenu: [
        { label: "Download the Newest Version…", click: onDownload },
        { type: "separator" },
        { label: `About ${app.name}`, click: onAbout },
      ],
    },
  ];
}

/**
 * Open the app menu when the user presses and releases Alt alone. A window with
 * a hidden title bar never shows its menu bar on Windows. Alt with another key,
 * a click or the wheel is a shortcut, and Alt+Tab blurs the window first.
 */
export function openMenuOnAlt(win: BrowserWindow): void {
  win.on("blur", () => {
    altDownIn = null;
  });
  openMenuOnAltIn(win.webContents, () => win);
}

// One value for all pages of the window, so one blur listener covers the browser tabs too.
let altDownIn: WebContents | null = null;

/**
 * Read Alt in one page of the app window. A browser tab is a page of its own,
 * and its keys do not reach the window's page.
 *
 * Args:
 *   contents: the page that gets the keys.
 *   appWindow: the window that shows the menu, or null when it is gone.
 *   ignored: true while the keys are not the user's.
 */
export function openMenuOnAltIn(contents: WebContents, appWindow: () => BrowserWindow | null, ignored: () => boolean = () => false): void {
  const disarm = (): void => {
    if (altDownIn === contents) altDownIn = null;
  };
  contents.on("input-event", (_event, input) => {
    if (input.type === "mouseDown" || input.type === "mouseWheel") disarm();
  });
  contents.on("before-input-event", (_event, input) => {
    if (input.key !== "Alt" || ignored()) return disarm();
    if (input.type === "keyDown") {
      if (input.isAutoRepeat) return;
      if (input.control || input.shift || input.meta) disarm();
      else altDownIn = contents;
    } else if (input.type === "keyUp" && altDownIn === contents) {
      disarm();
      const win = appWindow();
      if (win) Menu.getApplicationMenu()?.popup({ window: win, x: 0, y: WINDOWS_TITLEBAR_HEIGHT });
    }
  });
}

function showMessage(message: string): void {
  void dialog.showMessageBox({ type: "info", message, buttons: ["OK"] });
}

/**
 * Register the in-window update button's IPC. The page asks for the status
 * and progress once; later changes come as pushes. Only a trusted sender
 * reads the state or starts the install.
 *
 * Args:
 *   ipc: where to register the handlers.
 *   trusted: true when the call comes from the app page.
 */
export function handleUpdateIpc(ipc: Pick<IpcMain, "handle">, trusted: (event: IpcMainInvokeEvent) => boolean): void {
  ipc.handle("updates:status", (event) => (trusted(event) ? currentUpdateStatus() : "none"));
  ipc.handle("updates:install", (event) => {
    if (trusted(event)) installUpdate();
  });
  ipc.handle("updates:progress", (event) => (trusted(event) ? currentUpdateProgress() : null));
}

let removeDownload = (): void => {};

/**
 * Close the loopback feed and remove the downloaded zip. The quit path ends
 * with `app.exit`, which emits no `will-quit`, so shutdown calls this itself.
 */
export function removeUpdateDownload(): void {
  removeDownload();
}

/**
 * Set the app menu and, when this build can update, check the hosted feed
 * at start and every hour. The app downloads a newer build in the
 * background with progress, then hands it to Squirrel; the app menu then
 * shows "Restart to Update", and the window shows the update button. A
 * downloaded build also installs on the next quit. On Windows it only sets the
 * menu and makes no request.
 */
export async function startUpdater(
  log: (line: string) => void,
  resourcesDir: string,
  onAbout: () => void,
  platform?: Platform,
): Promise<void> {
  if (isWindows(platform)) {
    const download = (): void => {
      shell
        .openExternal(`${hostedAppOrigin(readStamp(resourcesDir))}/download`)
        .catch((err: Error) => log(`the download page did not open: ${err.message}`));
    };
    Menu.setApplicationMenu(Menu.buildFromTemplate(windowsMenuTemplate(download, onAbout)));
    log("updater off: the Windows app has no automatic updates");
    return;
  }
  const updater: UpdaterState = {
    offReason: "the update check has not started",
    downloaded: false,
    checking: false,
    downloading: false,
    manualCheck: false,
  };
  let feed = "";
  let cleanup = (): void => {};
  removeDownload = () => cleanup();
  const failed = (err: Error): void => {
    log(`update check failed: ${err.message}`);
    cleanup();
    moveUpdateStatus("error");
    if (updater.manualCheck) showMessage(`${app.name} could not check for updates. Try again later.`);
    updater.checking = false;
    updater.downloading = false;
    updater.manualCheck = false;
  };
  const checkAndDownload = async (): Promise<void> => {
    const update = await fetchFeed(feed);
    if (!update) {
      if (updater.manualCheck) showMessage(`${app.name} ${app.getVersion()} is the newest version.`);
      updater.checking = false;
      updater.manualCheck = false;
      return;
    }
    log("update available; downloading");
    updater.downloading = true;
    moveUpdateStatus("available");
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "skynet-update-"));
    let close = (): void => {};
    cleanup = () => {
      close();
      fs.rmSync(dir, { recursive: true, force: true });
      cleanup = () => {};
    };
    const file = path.join(dir, "update.zip");
    await downloadZip(update.url, file, moveUpdateProgress);
    const served = await serveToSquirrel(file, update);
    close = served.close;
    autoUpdater.setFeedURL({ url: served.feed });
    autoUpdater.checkForUpdates();
  };
  const startCheck = (): void => {
    updater.checking = true;
    checkAndDownload().catch(failed);
  };
  const check = (): void => {
    switch (checkStep(updater)) {
      case "off":
        return showMessage(`Updates are off: ${updater.offReason}.`);
      case "downloaded":
        return showMessage("An update is ready. Choose Restart to Update.");
      case "downloading":
        return showMessage("An update is downloading.");
      case "checking":
        // The running check shows its result.
        updater.manualCheck = true;
        return;
      case "check":
        updater.manualCheck = true;
        return startCheck();
    }
  };
  const setAppMenu = (): void => Menu.setApplicationMenu(Menu.buildFromTemplate(appMenuTemplate(updater.downloaded, check, onAbout)));
  setAppMenu();

  const teamId = app.isPackaged ? await readTeamId() : null;
  updater.offReason = updateOffReason({ isPackaged: app.isPackaged, env: process.env, teamId });
  if (updater.offReason) {
    log(`updater off: ${updater.offReason}`);
    return;
  }

  feed = feedUrl(hostedApiOrigin(readStamp(resourcesDir)), process.arch, app.getVersion());
  // Squirrel reads only the loopback feed of a zip the app already downloaded.
  autoUpdater.on("error", failed);
  // The loopback feed always offers the update, so "not available" means Squirrel rejected it.
  autoUpdater.on("update-not-available", () => failed(new Error("Squirrel found no update in the loopback feed")));
  autoUpdater.on("update-downloaded", (_event, _notes, name) => {
    log(`update ${name} downloaded; it installs on restart`);
    cleanup();
    updater.downloaded = true;
    updater.checking = false;
    updater.downloading = false;
    updater.manualCheck = false;
    moveUpdateStatus("downloaded");
    setAppMenu();
  });
  log(`updater on (team ${teamId}): ${feed}`);
  startCheck();
  setInterval(() => {
    if (checkStep(updater) === "check") startCheck();
  }, CHECK_INTERVAL_MS).unref();
}
