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
import { onWayBackChange, wayBackItems } from "./custom-frontend-menu";
import type { UpdatesOff } from "./managed-policy";
import { isLinux, isWindows, type Platform } from "./platform";
import { WINDOWS_TITLEBAR_HEIGHT } from "./theme";
import { readOwnDatabase, switchBlock } from "./update-database";
import { checkDigest, INSTALLER_FILES, installerPackage, installFile, type InstallerPackage } from "./update-install";
import { checkMacBundle } from "./mac-bundle";
import { hasUpdateKey, refuseOlder, verifyUpdate } from "./update-signature";
import { canDownload, canInstall, channelOf, firstSnapshot, nextSnapshot, releaseNotes, type SwitchBlock, type UpdateChannel, type UpdateEvent, type UpdateProgress, type UpdateSnapshot } from "./update-state";

/** Hosted API origin for each build target. Same values as HOSTED_TARGET_URLS in backend/core/config.py. */
export const HOSTED_API_ORIGINS = {
  production: "https://api.skynetml.com",
  staging: "https://api-staging.skynetml.com",
} as const;

/** Each app has its own folders, so Skynet Staging cannot remove the installer of Skynet. */
const downloadPrefix = (): string => `skynet-update-${app.name.replace(/\W/g, "")}-`;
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

/** The feed URL. The Mac's has the same shape as Claude for Mac's. */
export function feedUrl(apiOrigin: string, arch: string, version: string, channel: UpdateChannel = "stable", kind: InstallerPackage | null = null): string {
  const query = new URLSearchParams(channel === "preview" ? { version, channel } : { version });
  // After a change of the channel the newest build can be older than this one, as in T3.
  if (channel !== channelOf(version)) query.set("downgrade", "1");
  return `${apiOrigin}/api/desktop/${kind ? `${kind}/${arch}/update` : `darwin/${arch}/squirrel/update`}?${query}`;
}

/** The saved channel. Without a choice it is the channel of the build that runs, as in T3. */
export function savedChannel(file: string, version: string): UpdateChannel {
  let saved = "";
  try {
    saved = fs.readFileSync(file, "utf8").trim();
  } catch {
    // No choice yet.
  }
  return saved === "stable" || saved === "preview" ? saved : channelOf(version);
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
 * requirement, so an ad-hoc app can never update. On Windows and Linux the
 * app installs the file itself, when it knows how it was installed and has the
 * key that proves who made the file.
 */
export function updateOffReason(opts: { isPackaged: boolean; env: NodeJS.ProcessEnv; teamId: string | null; installer?: InstallerPackage | null }): string | null {
  if (!opts.isPackaged) return "the app is not packaged";
  if (opts.env.SKYNET_DESKTOP_NO_UPDATE === "1") return "SKYNET_DESKTOP_NO_UPDATE=1";
  if (opts.installer === null) return "this copy is neither an AppImage nor a .deb package";
  if (opts.installer && !hasUpdateKey()) return "this build has no key to check an update with";
  if (opts.installer === undefined && !opts.teamId) return "the app has no Developer ID signature";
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

/** Seconds until the download ends at its average speed so far, or null before the speed is known. */
export function secondsLeft(received: number, total: number | null, elapsedMs: number): number | null {
  if (total === null || received <= 0 || elapsedMs < 1000) return null;
  return Math.max(0, Math.ceil(((total - received) * elapsedMs) / received / 1000));
}

let snapshot: UpdateSnapshot | null = null;
let snapshotListener: (snapshot: UpdateSnapshot | null) => void = () => {};
let progressSentAt = 0;
let checkNow = (): void => {};
let downloadNow = (): void => {};
let changeChannel = (_channel: UpdateChannel): void => {};

/** What the page shows about the update now, or null while this build cannot update. */
export function currentUpdate(): UpdateSnapshot | null {
  return snapshot;
}

/** Call the listener when the update changes. Download progress comes at most four times a second. */
export function onUpdateChange(listener: (snapshot: UpdateSnapshot | null) => void): void {
  snapshotListener = listener;
}

function moveUpdate(event: UpdateEvent): void {
  if (!snapshot) return;
  const next = nextSnapshot(snapshot, event);
  if (next === snapshot) return;
  snapshot = next;
  if (event.type === "progress") {
    const now = Date.now();
    const last = event.progress.received === event.progress.total;
    if (!last && now - progressSentAt < PROGRESS_INTERVAL_MS) return;
    progressSentAt = now;
  }
  snapshotListener(next);
}

/** Look for a newer build, without a dialog: the page shows the result. */
export function checkForUpdate(): void {
  checkNow();
}

/** Download the found build. Does nothing when there is none. */
export function downloadUpdate(): void {
  downloadNow();
}

/** Save the channel and look for its newest build. Does nothing while a build downloads or installs. */
export function setUpdateChannel(channel: UpdateChannel): void {
  changeChannel(channel);
}

/** The downloaded file on Windows and Linux, which this app installs itself. */
let installer: { kind: InstallerPackage; file: string; version: string; sha512: string; resourcesDir: string } | null = null;
let installsAtQuit = false;
let beforeInstallQuit = (): void => {};

/** Quit and open the downloaded build. Does nothing when no update is ready. */
export function installUpdate(): void {
  if (!snapshot || !canInstall(snapshot.state)) return;
  moveUpdate({ type: "install" });
  if (!installer) return autoUpdater.quitAndInstall();
  installsAtQuit = true;
  beforeInstallQuit();
  app.quit();
}

/** Call the listener before the quit that installs an update, on each system. */
export function onInstallQuit(listener: () => void): void {
  beforeInstallQuit = listener;
  autoUpdater.on("before-quit-for-update", listener);
}

/**
 * Install the update that the user asked for, after the services stop. Only
 * Windows and Linux have a file to install here; on the Mac Squirrel does it.
 *
 * Returns:
 *   "none" when nothing installs, "installer" when the installer opens the new
 *   app, or the program that this app must start again. A failed installation
 *   opens the old app again.
 */
export async function installAtQuit(log: (line: string) => void): Promise<"none" | "installer" | { program: string | null }> {
  if (!installsAtQuit || !installer) return "none";
  const { kind, file, version, sha512, resourcesDir } = installer;
  installsAtQuit = false;
  try {
    const program = await installFile(kind, file, version, sha512, { resourcesDir });
    log(`update ${version} ${program ? "installed" : "handed to its installer"}`);
    if (!program) return "installer";
    removeDownload();
    return { program };
  } catch (err) {
    log(`update ${version} not installed: ${(err as Error).message}`);
    removeDownload();
    dialog.showErrorBox(`${app.name} was not updated`, `The installation of version ${version} failed. ${app.name} opens again with the version that you have.`);
    return { program: null };
  }
}

/** The feed answer for a build. `name` is its version. Only the answer for Windows and Linux has a digest and a signature. */
export type FeedUpdate = { url: string; name: string; notes?: string; pub_date?: string; sha512?: string; signature?: string; database?: unknown };

/** Ask the hosted feed for a newer build. Null means no update (HTTP 204). */
async function fetchFeed(url: string): Promise<FeedUpdate | null> {
  const res = await net.fetch(url, { cache: "no-store" });
  if (res.status === 204) return null;
  if (!res.ok) throw new Error(`the feed answered HTTP ${res.status}`);
  const body = (await res.json()) as Partial<FeedUpdate> | null;
  if (typeof body?.url !== "string") throw new Error("the feed answer has no url");
  if (typeof body.name !== "string" || !body.name) throw new Error("the feed answer has no version");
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
      res.end(JSON.stringify({ ...update, database: undefined, url: `${base}/update.zip` }));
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
        ...wayBackItems(),
        { role: "services" },
        { type: "separator" },
        { role: "hide" },
        { role: "hideOthers" },
        { role: "unhide" },
        { type: "separator" },
        { role: "quit" },
      ],
    },
    // No key: Cmd+W belongs to the page, which closes a tab with it. It must never close the window.
    { label: "File", submenu: [{ label: "Close Window", click: (_item, window) => window?.close() }] },
    { role: "editMenu" },
    { role: "viewMenu" },
    historyMenu(),
    { role: "windowMenu" },
  ];
}

/**
 * The menu of Windows and Linux. A copy that cannot update itself gets the
 * download page in Help, and the others the update items of the Mac menu. There
 * is no Window menu, so File keeps Minimize and its Ctrl+M.
 */
export function windowsMenuTemplate(onDownload: () => void, onAbout: () => void, updates?: { downloaded: boolean; check: () => void }): MenuItemConstructorOptions[] {
  return [
    { role: "fileMenu", submenu: [{ role: "minimize" }, { role: "quit" }] },
    { role: "editMenu" },
    { role: "viewMenu" },
    historyMenu(),
    {
      label: "Help",
      submenu: [
        ...wayBackItems(),
        ...(updates?.downloaded ? [{ label: "Restart to Update", click: installUpdate }] : []),
        updates ? { label: "Check for Updates…", click: updates.check } : { label: "Download the Newest Version…", click: onDownload },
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

/** Tell the user who chose "Check for Updates…" about the found version, and let them download it there. */
function offerDownload(version: string): void {
  const buttons = ["Download", "Later"];
  void dialog
    .showMessageBox({ type: "info", message: `${app.name} ${version} is available.`, buttons, defaultId: 0, cancelId: 1 })
    .then(({ response }) => {
      if (response === 0) downloadUpdate();
    });
}

/**
 * Register the IPC of the in-window update control. The page asks for the
 * state once; later changes come as pushes. Only a trusted sender reads the
 * state or starts a step.
 *
 * Args:
 *   ipc: where to register the handlers.
 *   trusted: true when the call comes from the app page.
 */
export function handleUpdateIpc(ipc: Pick<IpcMain, "handle">, trusted: (event: IpcMainInvokeEvent) => boolean): void {
  ipc.handle("updates:state", (event) => (trusted(event) ? currentUpdate() : null));
  const steps = { "updates:check": checkForUpdate, "updates:download": downloadUpdate, "updates:install": installUpdate };
  for (const [channel, step] of Object.entries(steps)) {
    ipc.handle(channel, (event) => {
      if (trusted(event)) step();
    });
  }
  ipc.handle("updates:set-channel", (event, channel: unknown) => {
    if (trusted(event) && (channel === "stable" || channel === "preview")) setUpdateChannel(channel);
  });
}

let removeDownload = (): void => {};

/** Remove the installers of earlier updates. Windows keeps the file of a program that runs, so no update can remove its own. */
function removeOldInstallers(): void {
  for (const name of fs.readdirSync(os.tmpdir()).filter((entry) => entry.startsWith(downloadPrefix()))) {
    try {
      fs.rmSync(path.join(os.tmpdir(), name), { recursive: true, force: true });
    } catch {
      // The installer that opened this app can still run. The next start removes it.
    }
  }
}

/**
 * Close the loopback feed and remove the downloaded file. The quit path ends
 * with `app.exit`, which emits no `will-quit`, so shutdown calls this itself.
 * A file that installs in this quit stays.
 */
export function removeUpdateDownload(): void {
  if (!installsAtQuit) removeDownload();
}

/**
 * Set the app menu and, when this build can update, check the hosted feed
 * at start and every hour. A newer build waits until the user downloads it.
 * The app downloads it with progress, then hands it to Squirrel; the app menu
 * then shows "Restart to Update". A downloaded build also installs on the next
 * quit. On Windows and Linux the app installs the file itself, and only when the
 * user asks for the restart, as in T3.
 */
export async function startUpdater(
  log: (line: string) => void,
  resourcesDir: string,
  onAbout: () => void,
  platform?: Platform,
  policy: () => Promise<UpdatesOff | null> = async () => null,
  channelFile = "",
): Promise<void> {
  snapshot = null;
  installer = null;
  installsAtQuit = false;
  const installsItself = isWindows(platform) || isLinux(platform);
  let kind: InstallerPackage | null = null;
  const openDownloadPage = (): void => {
    shell
      .openExternal(`${hostedAppOrigin(readStamp(resourcesDir))}/download`)
      .catch((err: Error) => log(`the download page did not open: ${err.message}`));
  };
  const updater: UpdaterState = {
    offReason: "the update check has not started",
    downloaded: false,
    checking: false,
    downloading: false,
    manualCheck: false,
  };
  const api = hostedApiOrigin(readStamp(resourcesDir));
  let channel: UpdateChannel = "stable";
  let previewOff: UpdatesOff | null = null;
  // A preview build stays where it is: only its user moves it to stable, as in T3.
  const blocked = (): boolean => channel === "preview" && previewOff !== null;
  let found: FeedUpdate | null = null;
  let cleanup = (): void => {};
  removeDownload = () => cleanup();
  const failed = (err: Error): void => {
    log(`update failed: ${err.message}`);
    cleanup();
    moveUpdate({ type: "error" });
    if (updater.manualCheck) showMessage(`${app.name} could not check for updates. Try again later.`);
    updater.checking = false;
    updater.downloading = false;
    updater.manualCheck = false;
  };
  /** Ask the feed of the chosen channel for a build that can replace this one. */
  const askFeed = async (): Promise<{ update: FeedUpdate | null; block: SwitchBlock | null }> => {
    const asked = channel;
    const answer = await fetchFeed(feedUrl(api, process.arch, app.getVersion(), asked, kind)).catch((err: unknown) => {
      if (asked === channel) throw err;
      return null;
    });
    // The user chose another channel during the request, so this answer is not for the choice of now.
    if (asked !== channel) return askFeed();
    // A server that does not know the channel answers with a stable build.
    const offered = answer && channelOf(answer.name) === channel ? answer : null;
    if (offered) refuseOlder(app.getVersion(), offered.name);
    if (kind && offered) verifyUpdate(kind, app.getVersion(), offered);
    const block = offered && switchBlock(app.getVersion(), readOwnDatabase(resourcesDir), offered);
    if (block) log(`update ${block.version} cannot replace this build: ${block.reason === "database" ? "it does not know all changes of the database" : "the database changes are not known"}`);
    return { update: block ? null : offered, block };
  };
  const findUpdate = async (): Promise<void> => {
    const { update, block } = await askFeed();
    const manual = updater.manualCheck;
    updater.checking = false;
    updater.manualCheck = false;
    found = update;
    if (!update) {
      moveUpdate({ type: "none", at: Date.now(), ...(block && { switchBlock: block }) });
      if (manual && block) showMessage(`${app.name} cannot change to version ${block.version} yet. The settings say why.`);
      else if (manual) showMessage(`${app.name} ${app.getVersion()} is the newest version.`);
      return;
    }
    log(`update ${update.name} is available`);
    moveUpdate({ type: "found", at: Date.now(), version: update.name, notes: releaseNotes(update.notes) });
    if (manual) offerDownload(update.name);
  };
  const ready = (version: string): void => {
    log(`update ${version} downloaded; it installs on restart`);
    updater.downloaded = true;
    updater.checking = false;
    updater.downloading = false;
    updater.manualCheck = false;
    moveUpdate({ type: "downloaded" });
    setAppMenu();
  };
  const downloadAndServe = async (update: FeedUpdate): Promise<void> => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), downloadPrefix()));
    let close = (): void => {};
    cleanup = () => {
      close();
      cleanup = () => {};
      try {
        fs.rmSync(dir, { recursive: true, force: true });
      } catch (err) {
        // A quit during the Mac check can meet files that ditto still writes, and it must go on. macOS removes the rest from its temp folder.
        log(`update download not removed: ${(err as NodeJS.ErrnoException).code}`);
      }
    };
    const file = path.join(dir, kind ? INSTALLER_FILES[kind] : "update.zip");
    await downloadZip(update.url, file, (progress) => moveUpdate({ type: "progress", progress }));
    if (kind) {
      const sha512 = update.sha512 ?? "";
      await checkDigest(file, sha512);
      installer = { kind, file, version: update.name, sha512, resourcesDir };
      return ready(update.name);
    }
    await checkMacBundle(file, update.name, app.getVersion());
    const served = await serveToSquirrel(file, update);
    close = served.close;
    autoUpdater.setFeedURL({ url: served.feed });
    autoUpdater.checkForUpdates();
  };
  /** Download the newest build. The link of the last check can be too old, and no check or other channel starts during a download. */
  const downloadNewest = async (): Promise<void> => {
    const { update, block } = await askFeed();
    found = update;
    if (update) {
      moveUpdate({ type: "found", at: Date.now(), version: update.name, notes: releaseNotes(update.notes) });
      return downloadAndServe(update);
    }
    log("the feed has no update any more");
    updater.downloading = false;
    moveUpdate({ type: "none", at: Date.now(), ...(block && { switchBlock: block }) });
  };
  let running: Promise<void> = Promise.resolve();
  const startCheck = (): void => {
    updater.checking = true;
    moveUpdate({ type: "check" });
    running = findUpdate().catch(failed);
  };
  checkNow = () => {
    if (checkStep(updater) === "check" && !blocked()) startCheck();
  };
  changeChannel = (next) => {
    if (!snapshot?.channel || next === channel || updater.downloading || snapshot.state.kind === "installing") return;
    if (next === "preview" && previewOff) return;
    try {
      fs.writeFileSync(channelFile, `${next}\n`);
    } catch (err) {
      log(`the update channel was not saved: ${(err as Error).message}`);
      throw err;
    }
    channel = next;
    found = null;
    log(`update channel: ${next}`);
    // Only this app installs the file on Windows and Linux, so a build of the old channel can go. Squirrel keeps its own.
    const dropsReady = installer !== null;
    if (dropsReady) {
      installer = null;
      updater.downloaded = false;
      cleanup();
      setAppMenu();
    }
    moveUpdate({ type: "channel", channel: next, dropsReady });
    checkNow();
  };
  downloadNow = () => {
    if (!found || !snapshot || !canDownload(snapshot.state)) return;
    // The check can find a newer version, and its failure must not end the download.
    if (updater.checking) return void running.then(downloadNow);
    updater.downloading = true;
    moveUpdate({ type: "download" });
    downloadNewest().catch(failed);
  };
  const check = (): void => {
    if (blocked()) return showMessage(`Updates are off: ${previewOff?.reason}.`);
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
  const setAppMenu = (): void => {
    const updates = { downloaded: updater.downloaded, check };
    const template = installsItself
      ? windowsMenuTemplate(openDownloadPage, onAbout, updater.offReason === null ? updates : undefined)
      : appMenuTemplate(updater.downloaded, check, onAbout);
    Menu.setApplicationMenu(Menu.buildFromTemplate(template));
  };
  setAppMenu();
  onWayBackChange(setAppMenu);

  const teamId = app.isPackaged && !installsItself ? await readTeamId() : null;
  if (app.isPackaged && installsItself) kind = await installerPackage(isWindows(platform) ? "win32" : "linux");
  updater.offReason = updateOffReason({ isPackaged: app.isPackaged, env: process.env, teamId, ...(installsItself && { installer: kind }) });
  // An app that cannot update has no use for the policy, which can need the network.
  const managed = updater.offReason ? null : await policy();
  if (managed?.previewOnly) previewOff = managed;
  else if (managed) updater.offReason = managed.reason;
  if (updater.offReason) {
    log(`updater off: ${updater.offReason}`);
    // The settings then show the version and who turned the updates off.
    if (managed?.managedBy) {
      snapshot = { ...firstSnapshot(app.getVersion()), managedBy: managed.managedBy };
      snapshotListener(snapshot);
    }
    return;
  }

  channel = savedChannel(channelFile, app.getVersion());
  // Squirrel reads only the loopback feed of a zip the app already downloaded.
  autoUpdater.on("error", failed);
  // The loopback feed always offers the update, so "not available" means Squirrel rejected it.
  autoUpdater.on("update-not-available", () => failed(new Error("Squirrel found no update in the loopback feed")));
  autoUpdater.on("update-downloaded", (_event, _notes, name) => {
    cleanup();
    ready(name);
  });
  if (installsItself) setAppMenu();
  if (kind === "win32") removeOldInstallers();
  log(`updater on (${kind ?? `team ${teamId}`}): ${feedUrl(api, process.arch, app.getVersion(), channel, kind)}`);
  snapshot = { ...firstSnapshot(app.getVersion()), channel, ...(previewOff?.managedBy ? { previewOffBy: previewOff.managedBy } : {}) };
  if (blocked()) snapshotListener(snapshot);
  else startCheck();
  setInterval(checkForUpdate, CHECK_INTERVAL_MS).unref();
}
