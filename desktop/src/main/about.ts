import fs from "node:fs";
import path from "node:path";
import { app, BrowserWindow, nativeTheme, shell } from "electron";
import { isLinux, isWindows, type Platform } from "./platform";
import { pickTheme, titleBarOptions } from "./theme";

const SUPPORT_EMAIL = "support@skynetml.com";

/** What the About window shows about this build. */
export interface BuildInfo {
  version: string;
  commit: string;
  builtAt: number | null;
}

/** Read the short commit and the build time from bundle-id.txt (`<version>-<commit>-<ms>`). */
export function readBuildInfo(bundleIdFile: string, version: string): BuildInfo {
  let raw = "";
  try {
    raw = fs.readFileSync(bundleIdFile, "utf8").trim();
  } catch {
    // A development checkout has no bundle until `npm run bundle:stack` runs.
  }
  const match = /^.+-([0-9a-z]+)-(\d{13})$/.exec(raw);
  if (!match) return { version, commit: "", builtAt: null };
  return { version, commit: match[1] === "nogit" ? "" : match[1].slice(0, 6), builtAt: Number(match[2]) };
}

/** What a link of the About page opens outside the app, or null for any other URL. */
export function aboutTarget(url: string, build: BuildInfo, docsUrl: string, platform?: Platform): string | null {
  if (url === "skynet-about:help") return docsUrl;
  if (url === "skynet-about:support") {
    const subject = `Skynet for ${isWindows(platform) ? "Windows" : isLinux(platform) ? "Linux" : "Mac"} support (version ${build.version}${build.commit ? ` ${build.commit}` : ""})`;
    return `mailto:${SUPPORT_EMAIL}?subject=${encodeURIComponent(subject)}`;
  }
  return null;
}

let aboutWin: BrowserWindow | null = null;

/** Open the About window, or bring the open one to the front. */
export function showAbout(build: BuildInfo, docsUrl: string, platform?: Platform): void {
  if (aboutWin) {
    aboutWin.focus();
    return;
  }
  const win = new BrowserWindow({
    width: 320,
    height: 388,
    resizable: false,
    minimizable: false,
    maximizable: false,
    fullscreenable: false,
    show: false,
    title: `About ${app.name}`,
    ...titleBarOptions(pickTheme(null, nativeTheme.shouldUseDarkColors), platform),
    // Matches --bg in about.css, so no light flash shows in dark mode.
    backgroundColor: nativeTheme.shouldUseDarkColors ? "#1d1b1b" : "#ffffff",
    webPreferences: { contextIsolation: true, sandbox: true, nodeIntegration: false },
  });
  aboutWin = win;
  win.once("ready-to-show", () => win.show());
  win.on("closed", () => {
    aboutWin = null;
  });
  // Keep the app's own name, so a staging build does not say "About Skynet".
  win.on("page-title-updated", (event) => event.preventDefault());
  // The page has no preload: its two buttons are plain links, handled here.
  win.webContents.on("will-navigate", (event, url) => {
    event.preventDefault();
    const target = aboutTarget(url, build, docsUrl, platform);
    if (target !== null) void shell.openExternal(target);
  });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  // about.css shows "for Windows" or "for Linux" when that id is the target of the URL.
  const query: Record<string, string> = { version: build.version, commit: build.commit };
  if (build.builtAt !== null) query.builtAt = String(build.builtAt);
  const system = isWindows(platform) ? { hash: "windows" } : isLinux(platform) ? { hash: "linux" } : {};
  void win.loadFile(path.join(__dirname, "..", "renderer", "about.html"), { query, ...system });
}

/** Close the About window, if it is open. */
export function closeAbout(): void {
  aboutWin?.destroy();
}
