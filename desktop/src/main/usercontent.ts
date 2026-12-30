import { app, ipcMain, session, webContents, type IpcMainEvent, type Session, type WebContents, type WebPreferences } from "electron";

// Model-written chart code runs on the sandbox domain, never in the app's own
// session. The web app frames that domain in an iframe; the desktop app puts it
// in a <webview> with its own session, so the chart's page gets no cookie,
// storage, permission or download of the app, even after a browser bug.

/** The only partition a chart webview may use. The web app sets the same name. */
export const USERCONTENT_PARTITION = "persist:skynet-usercontent";

const USERCONTENT_DOMAIN = ".skynetusercontent.com";
// `node usercontent/serve.mjs` serves the host page here in development.
const DEV_PORT = "3100";
const ALLOWED_SCHEMES = new Set(["about:", "blob:", "data:", "https:"]);

/** True for a page on the sandbox domain (or, in development, on the local host page server). */
export function isUsercontentUrl(raw: string, dev: boolean): boolean {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return false;
  }
  if (url.username || url.password) return false;
  if (url.protocol === "https:" && url.port === "" && url.hostname.endsWith(USERCONTENT_DOMAIN)) return true;
  return dev && url.protocol === "http:" && url.port === DEV_PORT && url.hostname.endsWith(".localhost");
}

/** True for a request the chart session may make: about, blob, data and https only. */
export function isAllowedRequest(raw: string, dev: boolean): boolean {
  let protocol: string;
  try {
    protocol = new URL(raw).protocol;
  } catch {
    return false;
  }
  return ALLOWED_SCHEMES.has(protocol) || (dev && isUsercontentUrl(raw, dev));
}

/**
 * Check a webview before it attaches, and force its preferences.
 * The page asks for a webview; only the main process decides what it gets.
 * Returns false when the webview must not attach.
 */
export function hardenWebview(prefs: WebPreferences, params: Record<string, string>, preload: string, dev: boolean): boolean {
  if (params.partition !== USERCONTENT_PARTITION || !isUsercontentUrl(params.src ?? "", dev)) return false;
  // A popup could open a page outside the sandbox domain.
  delete params.allowpopups;
  delete prefs.enableBlinkFeatures;
  delete prefs.additionalArguments;
  Object.assign(prefs, {
    preload,
    partition: USERCONTENT_PARTITION,
    sandbox: true,
    contextIsolation: true,
    nodeIntegration: false,
    nodeIntegrationInSubFrames: false,
    nodeIntegrationInWorker: false,
    webviewTag: false,
    plugins: false,
    disableDialogs: true,
    webSecurity: true,
    allowRunningInsecureContent: false,
    experimentalFeatures: false,
    navigateOnDragDrop: false,
    spellcheck: false,
  } satisfies WebPreferences);
  return true;
}

/** Lock the chart session: no permission, no download, no scheme outside the allowed list. */
export function hardenSession(ses: Session, dev: boolean): void {
  ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDevicePermissionHandler(() => false);
  ses.on("will-download", (event, item) => {
    event.preventDefault();
    item.cancel();
  });
  ses.webRequest.onBeforeRequest((details, callback) => callback({ cancel: !isAllowedRequest(details.url, dev) }));
}

/** The chart webview that may get the app's port, or null. */
export function connectTarget(host: WebContents, guest: WebContents | undefined, ses: Session, dev: boolean): WebContents | null {
  if (!guest || guest.isDestroyed() || guest.hostWebContents !== host || guest.session !== ses) return null;
  return isUsercontentUrl(guest.getURL(), dev) ? guest : null;
}

/**
 * Set up chart webviews: their session, the attach check, and the port bridge.
 * Call it once, after the app is ready.
 */
export function setupUsercontent(options: {
  /** True for a window that shows the web app. */
  isAppWindow: (contents: WebContents) => boolean;
  isAppSender: (event: IpcMainEvent) => boolean;
  preload: string;
  dev: boolean;
}): void {
  const ses = session.fromPartition(USERCONTENT_PARTITION);
  hardenSession(ses, options.dev);
  app.on("web-contents-created", (_event, contents) => {
    contents.on("will-attach-webview", (event, prefs, params) => {
      if (!options.isAppWindow(contents) || !hardenWebview(prefs, params, options.preload, options.dev)) event.preventDefault();
    });
    contents.on("did-attach-webview", (_event, guest) => {
      guest.setWindowOpenHandler(() => ({ action: "deny" }));
      guest.on("will-navigate", (event) => {
        if (!isUsercontentUrl(event.url, options.dev)) event.preventDefault();
      });
      guest.on("will-redirect", (event) => {
        if (event.isMainFrame && !isUsercontentUrl(event.url, options.dev)) event.preventDefault();
      });
    });
  });
  // The web app cannot reach the webview's page directly: the preload hands
  // its port here, and the main process gives it to that one webview.
  ipcMain.on("usercontent:connect", (event, payload: { guestId?: unknown } | null) => {
    const port = event.ports[0];
    if (!port) return;
    const host = event.sender;
    const guestId = payload?.guestId;
    const guest =
      options.isAppSender(event) && typeof guestId === "number" ? connectTarget(host, webContents.fromId(guestId), ses, options.dev) : null;
    if (guest) guest.postMessage("usercontent:port", null, [port]);
    else port.close();
  });
}
