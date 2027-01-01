import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { BrowserWindow, net, protocol, session, shell, type IpcMain, type IpcMainInvokeEvent, type Session } from "electron";
import { hostToResolve, isAllowedRequest, isLoopback } from "./agent-browser";
import { askForCertificates, forgetCertificates } from "./certificate-trust";
import { setupInterfaceBridge } from "./custom-frontend-bridge";
import { setWayBack } from "./custom-frontend-menu";

/**
 * The user's own interface: a dev server or a folder with index.html, shown in
 * place of the app. As T3 Code, it is a saved choice that needs the user's
 * trust, and the app shows its own interface while the source does not open.
 *
 * The page has its own window and its own session, so it has no cookie and no
 * token of the app, and its requests to the app's web server and API are
 * refused. It reaches the chats and the engine only through
 * `custom-frontend-bridge.ts`. The app's window hides and keeps running.
 */

const PARTITION = "persist:custom-frontend";
const SCHEME = "skynet-interface";
const PAGE = `${SCHEME}://page`;
const FILE = "custom-frontend.json";
// A file of its own, so the way back removes only the choice.
const RECENT_FILE = "custom-frontend-recent.json";
const CERTIFICATES_FILE = "custom-frontend-certificates.json";
const MAX_RECENT = 5;
const BUILD_CHECK_MS = 1_000;
const SERVER_ANSWER_MS = 5_000;

export interface InterfaceState {
  source: string | null;
  /** The saved source did not open, so the app shows its own interface. */
  unavailable: boolean;
  /** The sources that the user trusted before, the last one first. */
  recent: string[];
}

/** Must run before the app is ready, and Electron allows it only once. */
export function registerInterfaceScheme(): void {
  protocol.registerSchemesAsPrivileged([{ scheme: SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true } }]);
}

/**
 * Check a written source.
 *
 * Returns:
 *   The address without a user name or password, or the real path of a folder
 *   whose index.html is inside it. Null when the source is neither.
 */
export function checkSource(raw: unknown): string | null {
  if (typeof raw !== "string" || raw.length > 4096) return null;
  if (!path.isAbsolute(raw)) {
    const url = URL.parse(raw);
    return url && /^https?:$/.test(url.protocol) && !url.username && !url.password ? url.href : null;
  }
  try {
    const root = fs.realpathSync(raw);
    return fileInFolder(root, "/index.html") ? root : null;
  } catch {
    return null;
  }
}

/** The file for a page path, or null when it is missing or leaves the folder, also through a link. */
export function fileInFolder(root: string, pathname: string): string | null {
  try {
    const wanted = decodeURIComponent(pathname);
    const file = fs.realpathSync(path.join(root, wanted.endsWith("/") ? `${wanted}index.html` : wanted));
    return file.startsWith(root + path.sep) && fs.statSync(file).isFile() ? file : null;
  } catch {
    return null;
  }
}

/** Tells if an address is in the place that the user trusted. The same host may change to https. */
function isInside(url: string | undefined, target: string): boolean {
  const here = url ? URL.parse(url) : null;
  const wanted = new URL(target);
  return here?.host === wanted.host && (here.protocol === wanted.protocol || (wanted.protocol === "http:" && here.protocol === "https:"));
}

/** Give the page no permission, no download and no way to the app's own servers. */
function hardenSession(ses: Session, blockedOrigins: () => readonly string[]): void {
  ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDevicePermissionHandler(() => false);
  ses.on("will-download", (event) => event.preventDefault());
  ses.webRequest.onBeforeRequest(({ url }, callback) => {
    if (url.startsWith(`${PAGE}/`)) return callback({ cancel: false });
    if (!isAllowedRequest(url, blockedOrigins())) return callback({ cancel: true });
    // A public name can point at this computer, so a request to an app port needs a check of the address.
    const host = /^(https?|wss?):/i.test(url) ? hostToResolve(url, blockedOrigins()) : null;
    if (host === null) return callback({ cancel: false });
    ses.resolveHost(host).then(
      ({ endpoints }) => callback({ cancel: endpoints.some((endpoint) => isLoopback(endpoint.address)) }),
      () => callback({ cancel: true }),
    );
  });
}

export interface CustomFrontendOptions {
  ipcMain: Pick<IpcMain, "handle" | "on">;
  fromAppPage: (event: Pick<IpcMainInvokeEvent, "sender" | "senderFrame">) => boolean;
  /** The app's own window. It hides while the custom page shows. */
  appWindow: () => BrowserWindow | null;
  stateDir: string;
  /** The built preload script of the custom page. */
  preload: string;
  /** The app's own origins. They change when the stack starts. */
  blockedOrigins: () => readonly string[];
  quitting: () => boolean;
  log: (line: string) => void;
}

/**
 * Register the IPC of the custom interface.
 *
 * Returns:
 *   A function that shows the saved interface. Call it when the app is open.
 *   Its `hide` shows the app's own window again, for a step that the user must see there.
 */
export function setupCustomFrontend(options: CustomFrontendOptions): (() => Promise<void>) & { hide: () => void } {
  const { ipcMain, fromAppPage, appWindow, stateDir, preload, blockedOrigins, quitting, log } = options;
  const file = path.join(stateDir, FILE);
  const recentFile = path.join(stateDir, RECENT_FILE);
  let source: string | null = null;
  let unavailable = false;
  let page: BrowserWindow | null = null;
  let folder: string | null = null;
  let place: string | null = null;
  let ses: Session | null = null;
  let serverCheck: NodeJS.Timeout | undefined;
  // A later choice makes an earlier one that still loads give up.
  let turn = 0;

  const readRecent = (): string[] => {
    try {
      const saved: unknown = JSON.parse(fs.readFileSync(recentFile, "utf8"));
      return Array.isArray(saved) ? saved.filter((one) => typeof one === "string").slice(0, MAX_RECENT) : [];
    } catch {
      return [];
    }
  };
  const state = (): InterfaceState => ({ source, unavailable, recent: readRecent() });
  const changed = () => {
    setWayBack(source ? restore : null);
    const app = appWindow();
    if (app && !app.isDestroyed()) app.webContents.send("interface:changed", state());
  };

  const endRequests = setupInterfaceBridge({
    ipcMain,
    fromAppPage,
    fromGuest: ({ sender, senderFrame }) =>
      page !== null &&
      place !== null &&
      sender === page.webContents &&
      senderFrame !== null &&
      senderFrame === sender.mainFrame &&
      isInside(senderFrame.url, place),
    appContents: () => appWindow()?.webContents ?? null,
    guestContents: () => page?.webContents ?? null,
    restore: () => restore(),
  });

  const closePage = () => {
    const old = page;
    endRequests();
    page = null;
    place = null;
    if (folder) fs.unwatchFile(path.join(folder, "index.html"));
    folder = null;
    clearTimeout(serverCheck);
    if (old && !old.isDestroyed()) old.destroy();
  };

  const showApp = () => {
    closePage();
    if (!quitting()) appWindow()?.show();
  };

  function restore(): void {
    turn += 1;
    source = null;
    unavailable = false;
    try {
      fs.rmSync(file, { force: true });
    } catch (err) {
      // The user must get back also when the disk refuses.
      log(`the custom interface stays saved: ${(err as Error).message}`);
    }
    forgetCertificates(guestSession()).catch((err: Error) => log(`the interface's certificates stay: ${err.message}`));
    showApp();
    changed();
  }

  const fail = (reason: string) => {
    log(`the custom interface did not open: ${reason}`);
    unavailable = true;
    showApp();
    changed();
  };

  const guestSession = (): Session => {
    if (ses) return ses;
    ses = session.fromPartition(PARTITION);
    hardenSession(ses, blockedOrigins);
    // The page's own window is hidden while it loads, so the question belongs to the app's window.
    askForCertificates(ses, { file: path.join(stateDir, CERTIFICATES_FILE), advice: "adviceInterface", window: appWindow });
    ses.protocol.handle(SCHEME, (request) => {
      const { pathname } = new URL(request.url);
      if (!folder) return new Response(null, { status: 404 });
      // A page path without a file is a route of the page itself.
      const found = fileInFolder(folder, pathname) ?? (path.extname(pathname) ? null : fileInFolder(folder, "/index.html"));
      return found ? net.fetch(pathToFileURL(found).href) : new Response(null, { status: 404 });
    });
    return ses;
  };

  /** Loads the page again when its dev server answers after a stop. Many servers do not do this themselves. */
  const followServer = (address: string, contents: Electron.WebContents) => {
    let stopped = false;
    const check = async () => {
      const answers = await guestSession()
        .fetch(address, { method: "HEAD", cache: "no-store", signal: AbortSignal.timeout(SERVER_ANSWER_MS) })
        .then(() => true, () => false);
      if (page?.webContents !== contents) return;
      if (answers && stopped) contents.reload();
      stopped = !answers;
      serverCheck = setTimeout(check, BUILD_CHECK_MS).unref();
    };
    serverCheck = setTimeout(check, BUILD_CHECK_MS).unref();
  };

  /** Load the saved source in its own window. The app's window hides only when the page is there. */
  async function open(): Promise<void> {
    const mine = ++turn;
    closePage();
    const wanted = source;
    const app = appWindow();
    if (!wanted || !app || quitting()) return;
    // A folder that now leads to another place is not the one that the user trusted.
    if (checkSource(wanted) !== wanted) return fail("the source is not there");
    const isFolder = path.isAbsolute(wanted);
    const target = isFolder ? `${PAGE}/` : wanted;
    const next = new BrowserWindow({
      ...app.getBounds(),
      show: false,
      title: "Skynet",
      webPreferences: { preload, session: guestSession(), sandbox: true, contextIsolation: true, nodeIntegration: false, webviewTag: false },
    });
    page = next;
    place = target;
    folder = isFolder ? wanted : null;
    const contents = next.webContents;
    let status = 200;
    contents.on("did-navigate", (_event, _url, code) => (status = code));
    // A page that loads again starts without its earlier requests.
    contents.on("did-start-navigation", ({ isMainFrame, isSameDocument }) => {
      if (page === next && isMainFrame && !isSameDocument) endRequests();
    });
    const stayHere = (event: Electron.Event, url: string) => {
      if (isInside(url, target)) return;
      event.preventDefault();
      if (/^https?:\/\//.test(url)) void shell.openExternal(url);
    };
    contents.on("will-navigate", stayHere);
    contents.on("will-redirect", (event, url, _inPlace, isMainFrame) => {
      if (isMainFrame) stayHere(event, url);
    });
    contents.setWindowOpenHandler(({ url }) => {
      if (/^https?:\/\//.test(url)) void shell.openExternal(url);
      return { action: "deny" };
    });
    contents.on("render-process-gone", (_event, { reason }) => {
      if (page === next) fail(reason);
    });
    // The close button is a second way back. A quit destroys its windows and does not come here.
    next.on("close", (event) => {
      if (quitting()) return;
      event.preventDefault();
      restore();
    });
    try {
      await contents.loadURL(target);
      if (status >= 400) throw new Error(`the server answered ${status}`);
    } catch (err) {
      if (mine === turn) fail((err as Error).message);
      return;
    }
    if (mine !== turn || quitting()) return;
    unavailable = false;
    next.show();
    // macOS leaves an empty space when a full-screen window hides.
    if (!app.isFullScreen()) app.hide();
    if (isFolder) {
      // Each build writes index.html again.
      fs.watchFile(path.join(wanted, "index.html"), { interval: BUILD_CHECK_MS }, (now) => {
        if (now.size > 0 && !contents.isDestroyed()) contents.reload();
      }).unref();
    } else followServer(wanted, contents);
    changed();
  }

  ipcMain.handle("interface:state", (event) => (fromAppPage(event) ? state() : null));
  ipcMain.handle("interface:use", async (event, raw: unknown) => {
    if (!fromAppPage(event)) return null;
    const checked = checkSource(raw);
    // A wrong path is not saved, but the page shows it as a source that did not open.
    source = checked ?? (typeof raw === "string" ? raw.slice(0, 4096) : null);
    if (!checked) {
      fail("the source is not there");
      return state();
    }
    try {
      fs.writeFileSync(file, JSON.stringify({ source: checked, access: true }), { mode: 0o600 });
      const recent = [checked, ...readRecent().filter((one) => one !== checked)].slice(0, MAX_RECENT);
      fs.writeFileSync(recentFile, JSON.stringify(recent), { mode: 0o600 });
    } catch (err) {
      log(`the custom interface was not saved: ${(err as Error).message}`);
    }
    await open();
    return state();
  });
  ipcMain.handle("interface:retry", async (event) => {
    if (!fromAppPage(event)) return null;
    await open();
    return state();
  });
  ipcMain.handle("interface:restore", (event) => {
    if (!fromAppPage(event)) return null;
    restore();
    return state();
  });

  const start = async () => {
    try {
      const saved = JSON.parse(fs.readFileSync(file, "utf8")) as { source?: unknown; access?: unknown };
      // An earlier choice was made when the page had no access to the chats, so the user must trust it again.
      source = typeof saved.source === "string" && saved.access === true ? saved.source : null;
    } catch {
      source = null;
    }
    if (source) await open();
  };
  // The choice stays saved. A page that still loads gives up.
  const hide = () => {
    if (!page) return;
    turn += 1;
    showApp();
  };
  return Object.assign(start, { hide });
}
