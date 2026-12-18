import { execFile } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { app, autoUpdater, dialog, Menu, type MenuItemConstructorOptions } from "electron";

/** Hosted API origin for each build target. Same values as HOSTED_TARGET_URLS in backend/core/config.py. */
export const HOSTED_API_ORIGINS = {
  production: "https://api.skynetml.com",
  staging: "https://api-staging.skynetml.com",
} as const;

const CHECK_INTERVAL_MS = 60 * 60 * 1000;

/** The hosted API this build asks for updates. Same stamp rule as hostedAppOrigin: no stamp means production. */
export function hostedApiOrigin(stamp: string | null): string {
  return stamp?.trim().toLowerCase() === "staging" ? HOSTED_API_ORIGINS.staging : HOSTED_API_ORIGINS.production;
}

/** The build-target stamp in the bundled backend, or null when there is none. */
export function readStamp(resourcesDir: string): string | null {
  const file = path.join(resourcesDir, "backend", "core", "hosted_target.txt");
  return fs.existsSync(file) ? fs.readFileSync(file, "utf8") : null;
}

/** The Squirrel JSON feed URL, the same shape as Claude for Mac's. */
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

type UpdaterState = { offReason: string | null; downloaded: boolean; manualCheck: boolean };

/** The app menu: Electron's default menu, plus the update items in the app submenu. */
function setAppMenu(updater: UpdaterState, check: () => void): void {
  const updateItems: MenuItemConstructorOptions[] = [];
  if (updater.downloaded) updateItems.push({ label: "Restart to Update", click: () => autoUpdater.quitAndInstall() });
  updateItems.push({ label: "Check for Updates…", click: check });
  const template: MenuItemConstructorOptions[] = [
    {
      label: app.name,
      submenu: [
        { role: "about" },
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
    { role: "windowMenu" },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

function showMessage(message: string): void {
  void dialog.showMessageBox({ type: "info", message, buttons: ["OK"] });
}

/**
 * Set the app menu and, when this build can update, check the hosted feed
 * at start and every hour. Squirrel downloads a newer build in the
 * background; the app menu then shows "Restart to Update". A downloaded
 * build also installs on the next quit.
 */
export async function startUpdater(log: (line: string) => void, resourcesDir: string): Promise<void> {
  const updater: UpdaterState = { offReason: "the update check has not started", downloaded: false, manualCheck: false };
  const check = (): void => {
    if (updater.offReason) return showMessage(`Updates are off: ${updater.offReason}.`);
    if (updater.downloaded) return showMessage("An update is ready. Choose Restart to Update.");
    updater.manualCheck = true;
    autoUpdater.checkForUpdates();
  };
  setAppMenu(updater, check);

  const teamId = app.isPackaged ? await readTeamId() : null;
  updater.offReason = updateOffReason({ isPackaged: app.isPackaged, env: process.env, teamId });
  if (updater.offReason) {
    log(`updater off: ${updater.offReason}`);
    return;
  }

  const url = feedUrl(hostedApiOrigin(readStamp(resourcesDir)), process.arch, app.getVersion());
  autoUpdater.setFeedURL({ url, serverType: "json" });
  autoUpdater.on("error", (err) => {
    log(`update check failed: ${err.message}`);
    if (updater.manualCheck) showMessage("Skynet could not check for updates. Try again later.");
    updater.manualCheck = false;
  });
  autoUpdater.on("update-available", () => log("update available; downloading"));
  autoUpdater.on("update-not-available", () => {
    if (updater.manualCheck) showMessage(`Skynet ${app.getVersion()} is the newest version.`);
    updater.manualCheck = false;
  });
  autoUpdater.on("update-downloaded", (_event, _notes, name) => {
    log(`update ${name} downloaded; it installs on restart`);
    updater.downloaded = true;
    updater.manualCheck = false;
    setAppMenu(updater, check);
  });
  log(`updater on (team ${teamId}): ${url}`);
  autoUpdater.checkForUpdates();
  setInterval(() => {
    if (!updater.downloaded) autoUpdater.checkForUpdates();
  }, CHECK_INTERVAL_MS).unref();
}
