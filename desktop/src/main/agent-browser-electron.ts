import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { join } from "node:path";
import { app, dialog, ipcMain, nativeImage, net, session, shell, systemPreferences, WebContentsView, type BrowserWindow, type DownloadItem, type IpcMainInvokeEvent, type Session, type WebContents } from "electron";

import {
  AgentBrowser,
  type BrowserState,
  type ColorScheme,
  type ConsoleEntry,
  hostToResolve,
  isAllowedRequest,
  isLoopback,
  maskUrl,
  type NetworkEntry,
  type PageTab,
  pushLimited,
  type Rect,
  removeControlFile,
  type Size,
  startControlServer,
  type TabHost,
  tabShortcut,
  writeControlFile,
} from "./agent-browser";
import { getPinned, type IconAnswer, type IconNetwork, TabIcon } from "./agent-browser-icon";
import { PAGE_WORLD_ID } from "./agent-browser-page";
import {
  addRecords,
  type BrowserKind,
  ImportError,
  importCookies,
  listSites,
  listSources,
  orderSites,
  promptVisible,
  readPrompt,
  readRecords,
  removeRecords,
  siteOf,
  TicketBook,
  updatePrompt,
} from "./chrome-cookies";
import { PICK, parsePicked, STOP_PICK, visiblePart } from "./browser-pick";
import { copyToDownloads } from "./browser-download";
import { DEFAULT_PROFILE, isIncognito, parseTabDefaults, partitionOf, profileId, TAB_DEFAULTS } from "./browser-profiles";
import { type PressedKey, type RecordedPage, SECRET_FOCUS, TabRecorder } from "./browser-recording";
import { askForCertificates, forgetCertificates, setCertificateTexts } from "./certificate-trust";
import { allowsCookieImport, type PolicyDocument, readManagedPolicy, thisMachine } from "./managed-policy";
import { type PageKeys, pageCommand, parsePageKeys } from "./page-keys";
import { PageLeave } from "./page-leave";
import { isWindows } from "./platform";
import { PreviewHost, type PreviewPage } from "./preview-host";
import { openMenuOnAltIn } from "./updater";

// The Electron side of the agent browser: each tab is a WebContentsView in its
// own locked session, laid over the app window where the web app's Browser
// tab reports its pane. The pane only shows the page; the agent drives it
// through the control server even when the pane is closed.

// A hidden tab still needs a size to lay out and paint for a screenshot.
const HIDDEN_SIZE: Size = { width: 1280, height: 800 };

/**
 * Lock the agent browser session: no permission, no file or app origin.
 *
 * Args:
 *   ses: The session of one profile.
 *   blockedOrigins: The app's own addresses.
 *   download: Takes a download that begins, with its page. False stops the download.
 */
export function hardenAgentSession(ses: Session, blockedOrigins: () => readonly string[], download: (item: DownloadItem, page: WebContents) => boolean): void {
  ses.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  ses.setPermissionCheckHandler(() => false);
  ses.setDevicePermissionHandler(() => false);
  ses.on("will-download", (event, item, page) => {
    if (download(item, page)) return;
    event.preventDefault();
    item.cancel();
  });
  ses.webRequest.onBeforeRequest((details, callback) => {
    if (!isAllowedRequest(details.url, blockedOrigins())) return callback({ cancel: true });
    // A public name can point at this machine, so a request to an app port also needs a check of the address.
    const host = /^(https?|wss?):/i.test(details.url) ? hostToResolve(details.url, blockedOrigins()) : null;
    if (host === null) return callback({ cancel: false });
    ses.resolveHost(host).then(
      ({ endpoints }) => callback({ cancel: endpoints.some((endpoint) => isLoopback(endpoint.address)) }),
      () => callback({ cancel: true }),
    );
  });
}

/** Get one icon file in the agent browser's own session, so its request rules also apply here. */
function getIcon(ses: Session, url: string, limit: number, signal: AbortSignal): Promise<IconAnswer> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const request = net.request({ url, session: ses, credentials: "omit", redirect: "manual" });
    const end = (error: Error) => {
      reject(error);
      request.abort();
    };
    signal.addEventListener("abort", () => end(new Error("The icon request was stopped.")), { once: true });
    request.on("error", reject);
    request.on("redirect", (status, _method, location) => {
      resolve({ status, location, body: Buffer.alloc(0) });
      request.abort();
    });
    request.on("response", (response) => {
      const chunks: Buffer[] = [];
      let size = 0;
      response.on("error", reject);
      response.on("data", (chunk) => {
        size += chunk.length;
        if (size > limit) return end(new Error("The icon is too large."));
        chunks.push(chunk);
      });
      response.on("end", () => resolve({ status: response.statusCode, location: null, body: Buffer.concat(chunks) }));
    });
    request.end();
  });
}

const iconNetwork = (ses: Session, blockedOrigins: () => readonly string[]): IconNetwork => ({
  get: (url, limit, signal, address) => (address === null ? getIcon(ses, url, limit, signal) : getPinned(url, address, ses.getUserAgent(), limit, signal)),
  proxied: async (url) => (await ses.resolveProxy(url)) !== "DIRECT",
  resolve: async (host) => (await ses.resolveHost(host)).endpoints.map((endpoint) => endpoint.address),
  blockedOrigins,
});

const metrics = (size: Size, scale = 1) => ({ width: size.width, height: size.height, deviceScaleFactor: 0, mobile: size.width < 768, ...(scale === 1 ? {} : { scale }) });
const media = (colorScheme: string) => ({ features: [{ name: "prefers-color-scheme", value: colorScheme }] });

class ElectronTab implements PageTab {
  readonly id = `tab_${randomUUID().slice(0, 8)}`;
  readonly view: WebContentsView;
  private readonly console: ConsoleEntry[] = [];
  private readonly network = new Map<string, NetworkEntry>();
  private attached: Promise<void> | null = null;
  /** The viewport size that resize_window set, or null to follow the pane. */
  userSize: Size | null = null;
  private fitted: string | null = "";
  // A new debugger session starts without emulation, so attach() sets these again.
  private viewport: Size | null = null;
  private scale = 1;
  private scheme: string | null = null;
  private readonly siteIcon: TabIcon;
  private loadError = "";

  /** Who gets the page's pictures now: the page has one stream for all. */
  private readonly watchers = new Set<"engine" | "user">();
  private onFrame: ((data: string, size: Size) => void) | null = null;
  /** Holds a navigation that the page blocks until the user or the engine's agent answers. */
  private readonly leaving: PageLeave;
  private searched: { text: string; at: number; count: number } | null = null;
  readonly incognito: boolean;

  constructor(readonly ses: Session, readonly profile: string | undefined, private readonly onChange: () => void, onPopup: (url: string, opener: string) => void, blockedOrigins: () => readonly string[], zoom: number, askLeave: () => boolean) {
    this.view = new WebContentsView({
      webPreferences: {
        session: ses,
        sandbox: true,
        contextIsolation: true,
        nodeIntegration: false,
        nodeIntegrationInSubFrames: false,
        webviewTag: false,
        plugins: false,
        // The page's alert and confirm show as the system's own box. After the first one the user can stop the rest.
        safeDialogs: true,
        webSecurity: true,
        allowRunningInsecureContent: false,
        navigateOnDragDrop: false,
        spellcheck: false,
        // By default all tabs of one site share a zoom, so the user's zoom would change a tab that the agent uses.
        zoomMode: "isolated",
        zoomFactor: zoom,
        // A page the agent drives must keep its timers when the pane is closed.
        backgroundThrottling: false,
      },
    });
    const wc = this.view.webContents;
    this.leaving = new PageLeave((method, params, sessionId) => wc.debugger.sendCommand(method, params, sessionId), askLeave);
    wc.on("will-prevent-unload", (event) => this.leaving.preventUnload(event));
    wc.on("did-start-navigation", (details) => this.leaving.started(details));
    this.incognito = profile !== undefined && isIncognito(profile);
    wc.on("found-in-page", (_event, result) => {
      if (!this.searched) return;
      this.searched = { ...this.searched, at: result.activeMatchOrdinal, count: result.matches };
      onChange();
    });
    wc.on("did-navigate", () => this.search(null));
    // A popup opens as a new agent tab after the same URL check.
    wc.setWindowOpenHandler(({ url }) => {
      onPopup(url, this.id);
      return { action: "deny" };
    });
    const guard = (event: { url: string; preventDefault: () => void }) => {
      // The same rules as `checkUrl`: web pages only, and no user name or password in the address.
      const url = URL.parse(event.url);
      if (!isAllowedRequest(event.url, blockedOrigins()) || !url || !/^(https?|about):$/.test(url.protocol) || url.username || url.password) event.preventDefault();
    };
    wc.on("will-navigate", guard);
    wc.on("will-redirect", (event) => {
      if (event.isMainFrame) guard(event);
    });
    wc.on("console-message", (details) => {
      pushLimited(this.console, { level: details.level, text: details.message, source: details.sourceId ? `${maskUrl(details.sourceId)}:${details.lineNumber}` : "" });
    });
    for (const name of ["did-start-loading", "did-stop-loading", "page-title-updated", "did-navigate", "did-navigate-in-page"] as const) {
      wc.on(name as "did-stop-loading", onChange);
    }
    this.siteIcon = new TabIcon(iconNetwork(ses, blockedOrigins), onChange);
    wc.on("did-navigate", (_event, url) => {
      this.loadError = "";
      this.siteIcon.navigated(url);
    });
    wc.on("page-favicon-updated", (_event, urls) => this.siteIcon.offered(urls));
    // A page can also end without `close`: it closes itself, or a crash destroys it.
    wc.on("destroyed", () => this.siteIcon.stop());
    wc.on("did-stop-loading", () => this.siteIcon.loaded());
    wc.on("did-fail-load", (_event, code, description, _url, isMainFrame) => {
      // -3 is a load that stopped (a download, a new address): the old page is still there.
      if (!isMainFrame || code === -3) return;
      this.loadError = description || `error ${code}`;
      this.siteIcon.failed();
    });
    wc.debugger.on("message", (_event, method, params: Record<string, unknown>, sessionId: string) => {
      this.onCdp(method, params);
      this.leaving.message(method, params, sessionId || undefined);
    });
    wc.debugger.on("detach", () => {
      this.leaving.reset();
      this.attached = null;
      this.watchers.clear();
    });
  }

  private onCdp(method: string, params: Record<string, unknown>): void {
    const id = String(params.requestId ?? "");
    if (method === "Page.screencastFrame") {
      if (!this.onFrame) return;
      const meta = params.metadata as { deviceWidth: number; deviceHeight: number };
      this.onFrame(String(params.data), { width: meta.deviceWidth, height: meta.deviceHeight });
      void this.cdp("Page.screencastFrameAck", { sessionId: params.sessionId }).catch(() => undefined);
    } else if (method === "Network.requestWillBeSent") {
      const request = params.request as { method: string; url: string };
      this.network.set(id, { requestId: id, method: request.method, url: request.url, status: null, type: String(params.type ?? "") });
      // Keep the newest 500 requests.
      if (this.network.size > 500) this.network.delete(this.network.keys().next().value as string);
    } else if (method === "Network.responseReceived") {
      const entry = this.network.get(id);
      if (entry) entry.status = (params.response as { status: number }).status;
    } else if (method === "Runtime.exceptionThrown") {
      const details = params.exceptionDetails as { text?: string; exception?: { description?: string }; url?: string };
      pushLimited(this.console, { level: "error", text: details.exception?.description ?? details.text ?? "Uncaught error", source: maskUrl(details.url ?? "") });
    }
  }

  /** Wait until the page answers debugger commands. */
  attach(): Promise<void> {
    this.attached ??= (async () => {
      const wc = this.view.webContents;
      // A tab with no page yet has no renderer, and its CDP commands never answer.
      if (!wc.getURL()) await wc.loadURL("about:blank");
      const dbg = wc.debugger;
      if (!dbg.isAttached()) dbg.attach("1.3");
      // Without focus emulation a hidden view drops CDP input and cannot paint a capture.
      await dbg.sendCommand("Emulation.setFocusEmulationEnabled", { enabled: true });
      await dbg.sendCommand("Network.enable");
      await dbg.sendCommand("Runtime.enable");
      if (this.viewport) await dbg.sendCommand("Emulation.setDeviceMetricsOverride", metrics(this.viewport, this.scale));
      if (this.scheme) await dbg.sendCommand("Emulation.setEmulatedMedia", media(this.scheme));
    })().catch((err: unknown) => {
      // The next command tries again: one failure must not break the tab for good.
      this.attached = null;
      throw err;
    });
    return this.attached;
  }

  /**
   * Set the page's viewport. A view that is not on screen gets no size of its
   * own, so a hidden tab keeps the given size through device emulation. The
   * small floating view uses the same size, drawn at `scale`.
   */
  async fit(hiddenSize: Size | null, scale = 1): Promise<void> {
    const size = this.userSize ?? hiddenSize;
    const key = size ? `${size.width}x${size.height}@${scale}` : "";
    if (key === this.fitted || this.view.webContents.isDestroyed()) return;
    this.fitted = key;
    this.viewport = size;
    this.scale = scale;
    try {
      if (size) await this.cdp("Emulation.setDeviceMetricsOverride", metrics(size, scale));
      else await this.cdp("Emulation.clearDeviceMetricsOverride");
    } catch (err) {
      if (this.fitted === key) this.fitted = null;
      throw err;
    }
  }

  colorScheme(): ColorScheme {
    return this.scheme === "light" || this.scheme === "dark" ? this.scheme : "system";
  }
  /** The empty value ends an earlier choice. */
  async setColorScheme(value: string): Promise<void> {
    this.scheme = value;
    await this.cdp("Emulation.setEmulatedMedia", media(value));
  }

  url(): string {
    return this.view.webContents.getURL() || "about:blank";
  }
  title(): string {
    return this.view.webContents.getTitle();
  }
  icon(): string | null {
    return this.siteIcon.of(this.url());
  }
  loading(): boolean {
    return this.view.webContents.isLoading();
  }
  failed(): string {
    return this.loadError;
  }
  canGoBack(): boolean {
    return this.view.webContents.navigationHistory.canGoBack();
  }
  canGoForward(): boolean {
    return this.view.webContents.navigationHistory.canGoForward();
  }
  zoom(): number {
    // Chromium keeps the zoom as a level, so the factor comes back with a rounding error.
    return Math.round(this.view.webContents.getZoomFactor() * 100) / 100;
  }
  setZoom(factor: number): void {
    this.view.webContents.setZoomFactor(factor);
  }
  async load(url: string): Promise<void> {
    await this.attach();
    this.leaving.userLeaves();
    try {
      await this.view.webContents.loadURL(url);
    } catch (err) {
      // A page that starts a new navigation while it loads aborts the first one.
      if ((err as { code?: string }).code !== "ERR_ABORTED") throw err;
    }
  }
  back(): void {
    this.leaving.userLeaves();
    this.view.webContents.navigationHistory.goBack();
  }
  forward(): void {
    this.leaving.userLeaves();
    this.view.webContents.navigationHistory.goForward();
  }
  reload(): void {
    this.leaving.userLeaves();
    this.view.webContents.reload();
  }
  stop(): void {
    this.view.webContents.stop();
  }
  async cdp(method: string, params?: Record<string, unknown>): Promise<unknown> {
    await this.attach();
    return this.view.webContents.debugger.sendCommand(method, params);
  }
  /** Start or stop the page's one stream of pictures for one user of it. */
  async screencast(who: "engine" | "user", options: Record<string, unknown> | null): Promise<unknown> {
    if (options) {
      const first = this.watchers.size === 0;
      this.watchers.add(who);
      return first ? this.cdp("Page.startScreencast", options) : {};
    }
    if (!this.watchers.delete(who) || this.watchers.size > 0) return {};
    return this.cdp("Page.stopScreencast");
  }
  search(text: string | null, forward = true): void {
    const wc = this.view.webContents;
    if (!text) {
      if (!this.searched) return;
      this.searched = null;
      wc.stopFindInPage("clearSelection");
      this.onChange();
      return;
    }
    const same = this.searched?.text === text;
    this.searched = same && this.searched ? this.searched : { text, at: 0, count: 0 };
    wc.findInPage(text, { forward, findNext: !same });
  }
  searchResult(): { at: number; count: number } | null {
    return this.searched ? { at: this.searched.at, count: this.searched.count } : null;
  }
  /** The page for the engine's relay. */
  asPreview(): PreviewPage {
    const wc = this.view.webContents;
    return {
      id: this.id,
      ready: () => this.attach(),
      send: async (method, params, sessionId) => {
        await this.attach();
        return this.leaving.send(method, params, sessionId);
      },
      listen: (onEvent, onDetach) => {
        const stop = this.leaving.listen(onEvent);
        wc.debugger.on("detach", onDetach);
        return () => {
          stop();
          wc.debugger.off("detach", onDetach);
        };
      },
      screencast: (options) => this.screencast("engine", options),
      repaint: () => wc.capturePage(undefined, { stayHidden: true }),
      url: () => this.url(),
      title: () => this.title(),
      userAgent: () => wc.getUserAgent(),
    };
  }
  /** The page for a recording that the user makes. */
  asRecorded(): RecordedPage {
    const wc = this.view.webContents;
    return {
      id: this.id,
      frames: async (on, onFrame) => {
        this.onFrame = on ? onFrame : null;
        await this.screencast("user", on ? { format: "jpeg", quality: 80, maxWidth: 1920, maxHeight: 1920 } : null);
      },
      input: (onKey, onPress) => {
        const key = (_event: unknown, input: { type: string; isAutoRepeat?: boolean } & PressedKey) => {
          if (input.type === "keyDown" && !input.isAutoRepeat) onKey({ key: input.key, meta: input.meta, control: input.control, alt: input.alt, shift: input.shift });
        };
        const press = (_event: unknown, mouse: { type: string; x: number; y: number }) => {
          if (mouse.type === "mouseDown") onPress({ x: mouse.x, y: mouse.y });
        };
        wc.on("before-input-event", key);
        wc.on("before-mouse-event", press);
        return () => {
          wc.off("before-input-event", key);
          wc.off("before-mouse-event", press);
        };
      },
      secret: async () => (await this.isolated(SECRET_FOCUS)) !== false,
    };
  }
  isolated(code: string): Promise<unknown> {
    return this.view.webContents.executeJavaScriptInIsolatedWorld(PAGE_WORLD_ID, [{ code }]);
  }
  async capture(rect: Rect | null, size: Size): Promise<string> {
    // capturePage paints a hidden view while the window is on screen; CDP
    // paints it when the whole window is hidden. Each fails where the other works.
    let image = await this.view.webContents.capturePage(rect ?? undefined, { stayHidden: true }).catch(() => null);
    if (!image || image.isEmpty()) {
      const clip = rect ? { ...rect, scale: 1 } : undefined;
      const shot = (await Promise.race([
        this.cdp("Page.captureScreenshot", { format: "png", ...(clip ? { clip } : {}) }),
        new Promise((resolve) => setTimeout(() => resolve(null), 5000)),
      ])) as { data: string } | null;
      image = shot ? nativeImage.createFromBuffer(Buffer.from(shot.data, "base64")) : null;
    }
    if (!image || image.isEmpty()) throw new Error("The page has nothing to show yet. Wait for it to load, then try again.");
    return image.resize({ width: size.width, height: size.height, quality: "good" }).toPNG().toString("base64");
  }
  consoleLog(): readonly ConsoleEntry[] {
    return this.console;
  }
  networkLog(): readonly NetworkEntry[] {
    return [...this.network.values()];
  }
  close(): void {
    this.siteIcon.stop();
    this.view.webContents.close();
  }
}

/**
 * Set up the agent browser: its session, its tabs over the app window, the
 * IPC for the Browser tab, and the control server for the backend.
 * Call it once, after the app is ready.
 *
 * Args:
 *   options.appWindow: The app window, or null while it is closed.
 *   isAppSender: True when an IPC call comes from the local web app page.
 *   localStateDir: Where the control file goes; the backend reads it there.
 *   blockedOrigins: The app's own origins (web app, API). They change when the stack starts.
 *   log: The desktop log.
 *
 * Returns:
 *   A stop function for quit: it closes the tabs and the server and removes the control file.
 */
export async function setupAgentBrowser(options: {
  appWindow: () => BrowserWindow | null;
  isAppSender: (event: IpcMainInvokeEvent) => boolean;
  localStateDir: string;
  blockedOrigins: () => readonly string[];
  /** Connect the app's quit keys to the page of a tab. `ignore` is true while an agent uses the tab. */
  watchQuitKeys?: (contents: WebContents, ignore: () => boolean) => void;
  log: (line: string) => void;
}): Promise<() => Promise<void>> {
  const sessions = new Map<string, Session>();
  let defaults = TAB_DEFAULTS;
  let leaveTexts: LeaveTexts | null = null;
  let pageKeys: PageKeys | null = null;
  let control = "";
  const blocked = () => (control ? [...options.blockedOrigins(), control] : options.blockedOrigins());
  /** A download goes to the engine, to the user, or to both. An agent without the engine gets none, and its page must not ask the user. */
  const takeDownload = (item: DownloadItem, page: WebContents): boolean => {
    const tab = [...views].find((view) => view.view.webContents === page);
    if (!tab || (!preview.owns(tab.id) && (browser.isAgentTab(tab.id) || browser.inUse(tab.id)))) return false;
    const copy = async (path: string, name: string) => {
      const target = await copyToDownloads(app.getPath("downloads"), path, name);
      if (target) shell.showItemInFolder(target);
    };
    // Without a folder of the engine, Electron asks the user where to save the file.
    preview.placeDownload(tab.id, item, preview.humanStartedDownload(tab.id) ? copy : undefined);
    return true;
  };
  /** The locked session of a profile. Every one gets the same rules before its first page. */
  const sessionOf = (id: string): Session => {
    const known = sessions.get(id);
    if (known) return known;
    const fresh = session.fromPartition(partitionOf(id));
    hardenAgentSession(fresh, blocked, takeDownload);
    const file = isIncognito(id) ? null : join(app.getPath("userData"), "browser-certificates", `${partitionOf(id).replace(/^persist:/, "")}.json`);
    askForCertificates(fresh, { file, advice: "advice", window: () => liveWindow() });
    sessions.set(id, fresh);
    return fresh;
  };
  const ses = sessionOf(DEFAULT_PROFILE);
  // Without this, Electron sends the keychain's first certificate to any site that asks for one.
  // A request with no page comes from the main process, which never needs a certificate.
  app.on("select-client-certificate", (event, contents, _url, _list, callback) => {
    if (contents && ![...sessions.values()].includes(contents.session)) return;
    event.preventDefault();
    callback();
  });

  let bounds: Rect | null = null;
  let hiddenSize: Size = HIDDEN_SIZE;
  /** The page is in the small floating view, drawn at a smaller scale. */
  let mini = false;
  let shown: ElectronTab | null = null;
  const views = new Set<ElectronTab>();
  /** Tabs that an agent opened with "do not show". Without another tab, such a tab is still the active one. */
  const quiet = new Set<string>();
  /** The tab that opens now is one of these, so that the first message about it says so. */
  let openQuiet = false;
  /** The number of the last time that an agent itself asked to show a tab, by tab id. */
  const asked = new Map<string, number>();
  let askTurn = 0;
  let openAsked = false;
  // On a Mac the app runs on after its window closes, and a closed window throws on use.
  const liveWindow = () => {
    const win = options.appWindow();
    return win && !win.isDestroyed() ? win : null;
  };

  /** Ask the user about a page with unsaved changes. Electron needs the answer before the event returns. */
  const askLeave = (): boolean => {
    if (!leaveTexts) return false;
    const box = { type: "question" as const, message: leaveTexts.message, detail: leaveTexts.detail, buttons: [leaveTexts.leave, leaveTexts.stay], defaultId: 0, cancelId: 1 };
    // On Windows a box that belongs to the app window can block its own buttons.
    const win = isWindows() ? null : liveWindow();
    return (win ? dialog.showMessageBoxSync(win, box) : dialog.showMessageBoxSync(box)) === 0;
  };

  const layout = () => {
    const win = liveWindow();
    for (const tab of views) {
      if (!win) continue;
      if (!win.contentView.children.includes(tab.view)) win.contentView.addChildView(tab.view);
      const visible = tab === shown && bounds !== null;
      if (bounds && !mini) hiddenSize = { width: bounds.width, height: bounds.height };
      tab.view.setVisible(visible);
      tab.view.setBounds(visible && bounds ? bounds : { x: 0, y: 0, ...hiddenSize });
      const scale = visible && mini && bounds ? bounds.width / (tab.userSize ?? hiddenSize).width : 1;
      tab.fit(visible && !mini ? null : hiddenSize, scale).catch((err: Error) => options.log(`agent browser: resize failed: ${err.message}`));
    }
    preview.layoutChanged();
  };

  const host: TabHost = {
    create: (wanted) => {
      const profile = profileId(wanted) ?? defaults.profile;
      const tab = new ElectronTab(sessionOf(profile), profile === DEFAULT_PROFILE ? undefined : profile, () => browser.changed(), (url, opener) => void openPopup(url, opener), blocked, defaults.zoom, () => !browser.inUse(tab.id) && askLeave());
      if (defaults.colorScheme !== "system") tab.setColorScheme(defaults.colorScheme).catch((err: Error) => options.log(`agent browser: colors failed: ${err.message}`));
      // A page can close itself, and a crash can destroy it. The view then has no web contents to use.
      tab.view.webContents.on("destroyed", () => {
        if (views.delete(tab)) liveWindow()?.contentView.removeChildView(tab.view);
        recorder.gone(tab.id);
        quiet.delete(tab.id);
        asked.delete(tab.id);
        browser.tabGone(tab.id);
      });
      tab.view.webContents.on("did-fail-load", (_event, code, description, url, isMainFrame) => {
        if (isMainFrame && code !== -3) preview.loadFailed(tab.id, url, code, description);
      });
      tab.view.webContents.debugger.on("detach", () => recorder.gone(tab.id));
      // Chrome's tab keys work while the page has focus too. Keys that an agent
      // sends to a tab it uses stay with the page, so an agent never closes a tab by a key.
      tab.view.webContents.on("before-input-event", (event, input) => {
        if (input.type !== "keyDown" || browser.inUse(tab.id)) return;
        const primary = process.platform === "darwin" ? input.meta : input.control;
        const fixed = tabShortcut(input.key, { primary, control: input.control, shift: input.shift, alt: input.alt });
        const command = pageCommand(pageKeys, input, process.platform === "darwin", fixed);
        if (!command) return;
        event.preventDefault();
        browser
          .command(command)
          .then(() => {
            // A reopened tab always has an address, and its load can end long after the key.
            if (command.type === "reopen") return;
            if (command.type === "ask-find" || command.type === "ask-address") return void liveWindow()?.webContents.focus();
            // The web app draws an empty tab, so the keys must go to its address bar and not to the hidden page.
            // The window can still have its cursor in the chat box, so the web app must also move it.
            if (!browser.state().tabs.some((page) => page.active && page.url === "about:blank")) return;
            browser.askAddress();
            liveWindow()?.webContents.focus();
          })
          .catch((err: Error) => options.log(`agent browser: shortcut failed: ${failure(err)}`));
      });
      const pressed = (_event: unknown, input: { type: string }) => {
        if (["mouseDown", "keyDown", "touchStart"].includes(input.type)) preview.pressed(tab.id);
      };
      tab.view.webContents.on("before-mouse-event", pressed);
      tab.view.webContents.on("before-input-event", pressed);
      tab.view.webContents.on("input-event", pressed);
      options.watchQuitKeys?.(tab.view.webContents, () => browser.inUse(tab.id));
      // An agent's keys arrive as the user's keys do, and an agent must never open the menu.
      if (process.platform !== "darwin") openMenuOnAltIn(tab.view.webContents, liveWindow, () => browser.inUse(tab.id));
      views.add(tab);
      if (openQuiet) quiet.add(tab.id);
      if (openAsked) asked.set(tab.id, ++askTurn);
      layout();
      return tab;
    },
    show: (tab) => {
      shown = tab as ElectronTab | null;
      const open = new Set(browser.state().tabs.map((t) => t.tabId));
      for (const view of views) {
        if (!open.has(view.id)) {
          views.delete(view);
          liveWindow()?.contentView.removeChildView(view.view);
        }
      }
      layout();
    },
    visible: (tab) => {
      const win = liveWindow();
      return tab === shown && bounds !== null && win !== null && win.isVisible() && !win.isMinimized();
    },
    emulate: async (page, size, colorScheme) => {
      const tab = page as ElectronTab;
      if (size !== undefined) {
        tab.userSize = size;
        if (tab === shown && bounds !== null && mini) layout();
        else await tab.fit(tab === shown && bounds !== null ? null : hiddenSize);
      }
      if (colorScheme) await tab.setColorScheme(colorScheme === "system" ? "" : colorScheme);
    },
  };

  const browser = new AgentBrowser(host, blocked);
  const stateNow = () => {
    const state = browser.state();
    const tabs = state.tabs.map((tab) => ({ ...tab, ...(quiet.has(tab.tabId) && { quiet: true as const }), ...(asked.has(tab.tabId) && { asked: asked.get(tab.tabId) }) }));
    return { ...state, tabs } satisfies BrowserState;
  };
  const tabOf = (id: string) => [...views].find((tab) => tab.id === id);
  const recorder = new TabRecorder(
    (event) => {
      const win = liveWindow();
      if (win && !win.webContents.isDestroyed()) win.webContents.send("browser:recording", event);
    },
    (id, on) => preview.recording(id, on),
    process.platform === "darwin",
  );
  const preview: PreviewHost = new PreviewHost(
    {
      open: (request) => {
        // A tab that the agent does not show must not take the place of the page that the user sees.
        openQuiet = !request.reveal;
        openAsked = request.asked;
        try {
          const tab = browser.engineTab({ owner: request.chat, profile: profileId(request.profileId) ?? undefined, behind: !request.reveal }) as ElectronTab;
          return tab.asPreview();
        } finally {
          openQuiet = false;
          openAsked = false;
        }
      },
      adopt: (id, chat) => (browser.engineAdopt(id, chat) as ElectronTab | null)?.asPreview() ?? null,
      release: (id) => browser.engineRelease(id),
      close: (id) => {
        if (tabOf(id)) browser.closeTab(id, false);
      },
      view: (id, view) => {
        const tab = tabOf(id);
        if (!tab) return;
        const failed = (err: Error) => options.log(`agent browser: view failed: ${err.message}`);
        host.emulate(tab, view.viewport ?? defaults.viewport, undefined).catch(failed);
        // The empty value ends an earlier choice of the agent.
        const scheme = view.colorScheme === "system" ? defaults.colorScheme : view.colorScheme;
        tab.setColorScheme(scheme === "system" ? "" : scheme).catch(failed);
        // An agent has no tool for the zoom, so 1 says that nobody chose one there, and the user's own zoom stays.
        if (view.zoom !== 1) tab.setZoom(view.zoom);
      },
      reveal: (id, byAgent) => {
        quiet.delete(id);
        if (!tabOf(id)) return;
        if (byAgent) asked.set(id, ++askTurn);
        browser.select(id);
      },
      used: (id) => browser.engineUsed(id),
      pointer: (id, phase, x, y) => browser.enginePointer(id, phase, { x, y }),
      visible: (id) => {
        const tab = tabOf(id);
        return tab !== undefined && host.visible(tab);
      },
    },
    options.log,
  );
  browser.onEngineTab((event, id, chat) => {
    if (event === "stopped") preview.stopped(id);
    else if (event === "shared") preview.share(id, chat ?? "");
    else preview.closed(id);
  });
  const openPopup = (url: string, opener: string) => {
    if (!preview.owns(opener)) return openOwnPopup(url, opener);
    // The engine opens it, so that its agent can also use it.
    if (isAllowedRequest(url, blocked()) && /^https?:/.test(url)) preview.popup(opener, url);
  };
  const openOwnPopup = (url: string, opener: string) =>
    browser.openPopup(opener, url).catch((err: Error) => options.log(`agent browser: popup to ${hostOf(url)} refused: ${failure(err)}`));

  const sendState = () => {
    const win = liveWindow();
    if (win && !win.webContents.isDestroyed()) win.webContents.send("browser:changed", stateNow());
  };
  browser.onChange(sendState);

  // A page that reloads or crashes cannot hide its pane, so the app does. The stops stay: a turn in the
  // background can go on without the page.
  const watched = new WeakSet<WebContents>();
  const watch = (page: WebContents) => {
    if (watched.has(page)) return;
    watched.add(page);
    const hide = () => {
      bounds = null;
      browser.dropAddressAsk();
      void recorder.stop();
      layout();
    };
    page.on("render-process-gone", hide);
    page.on("destroyed", hide);
    // Only a new page that really loaded: the app cancels the navigation of a link that opens outside it.
    page.on("did-navigate", hide);
    // A reload that fails shows an error page. Code -3 is a load that something cancelled, so the page stays.
    page.on("did-fail-load", (_event, code, _text, _url, isMainFrame) => {
      if (isMainFrame && code !== -3) hide();
    });
  };

  ipcMain.handle("browser:state", (event) => {
    if (!options.isAppSender(event)) return null;
    watch(event.sender);
    return stateNow();
  });
  ipcMain.handle("browser:turn-ended", (event, chat: unknown) => {
    if (options.isAppSender(event) && typeof chat === "string") browser.turnEnded(chat);
  });
  ipcMain.handle("browser:chat-deleted", (event, chat: unknown) => {
    if (options.isAppSender(event) && typeof chat === "string") browser.chatDeleted(chat);
  });
  ipcMain.handle("browser:bounds", (event, raw: unknown) => {
    if (!options.isAppSender(event)) return;
    watch(event.sender);
    bounds = parseBounds(raw);
    mini = bounds !== null && (raw as { mini?: unknown }).mini === true;
    layout();
  });
  ipcMain.handle("browser:command", async (event, raw: unknown) => {
    if (!options.isAppSender(event)) return { error: "forbidden" };
    const command = (raw ?? {}) as Record<string, unknown>;
    const used = typeof command.tabId === "string" ? command.tabId : browser.activeTab()?.id;
    if (used && ["navigate", "back", "forward", "reload"].includes(String(command.type))) preview.personTook(used);
    try {
      await browser.command(command);
      return { ok: true };
    } catch (err) {
      return { error: (err as Error).message };
    }
  });

  // How new tabs start. The web app sends it when it starts and on each change.
  ipcMain.handle("browser:defaults", (event, raw: unknown) => {
    if (options.isAppSender(event)) defaults = parseTabDefaults(raw);
  });
  // The user's keys for a page. Without them the fixed keys work.
  ipcMain.handle("browser:keys", (event, raw: unknown) => {
    if (options.isAppSender(event)) pageKeys = parsePageKeys(raw);
  });
  // The texts of the browser's own questions. Without them a page stays and a bad certificate stays blocked.
  ipcMain.handle("browser:texts", (event, raw: unknown) => {
    if (!options.isAppSender(event)) return;
    const given = (raw ?? {}) as { certificate?: unknown; leave?: unknown };
    setCertificateTexts(given.certificate);
    leaveTexts = textsOf(given.leave, ["message", "detail", "leave", "stay"] as const);
  });
  ipcMain.handle("browser:clear-profile", async (event, raw: unknown) => {
    const id = profileId(raw);
    if (!options.isAppSender(event) || !id || id === DEFAULT_PROFILE) return;
    const target = sessionOf(id);
    await target.clearStorageData();
    await target.clearCache();
    await forgetCertificates(target);
    removeRecords(recordsFile, null, id);
    for (const tab of views) if (tab.profile === id && /^https?:/.test(tab.url())) tab.reload();
  });

  // One element of the page for a comment in the chat, with a picture of it.
  let picking: ElectronTab | null = null;
  ipcMain.handle("browser:pick", async (event) => {
    const tab = shown;
    if (!options.isAppSender(event) || !tab || browser.inUse(tab.id)) return null;
    picking = tab;
    const wc = tab.view.webContents;
    let left: () => void = () => undefined;
    try {
      // The code's answer never comes when the page goes away, so the leave answers for it.
      const gone = new Promise<null>((resolve) => {
        left = () => resolve(null);
        wc.once("did-navigate", left);
        wc.once("destroyed", left);
      });
      wc.focus();
      const picked = parsePicked(await Promise.race([tab.isolated(PICK), gone]));
      if (!picked) return null;
      const size = (await tab.isolated("({ width: innerWidth, height: innerHeight })")) as Size;
      const part = visiblePart(picked.rect, size);
      const image = part ? await tab.capture(part, { width: part.width, height: part.height }).catch(() => null) : null;
      return { ...picked, url: tab.url(), title: tab.title(), image };
    } catch (err) {
      options.log(`agent browser: pick failed: ${(err as Error).message}`);
      return null;
    } finally {
      if (!wc.isDestroyed()) {
        wc.off("did-navigate", left);
        wc.off("destroyed", left);
      }
      if (picking === tab) picking = null;
    }
  });
  ipcMain.handle("browser:pick-cancel", async (event) => {
    if (options.isAppSender(event)) await picking?.isolated(STOP_PICK).catch(() => undefined);
  });

  // A recording of the tab in front. The web app makes the video file.
  ipcMain.handle("browser:record", async (event, raw: unknown) => {
    if (!options.isAppSender(event)) return { error: "forbidden" };
    const request = (raw ?? {}) as { on?: unknown; keys?: unknown; mouse?: unknown };
    if (request.on !== true) {
      await recorder.stop();
      return { ok: true };
    }
    if (!shown || !/^https?:/.test(shown.url())) return { error: "no page" };
    try {
      await recorder.start(shown.asRecorded(), { keys: request.keys === true, mouse: request.mouse === true });
      return { ok: true, tabId: shown.id };
    } catch (err) {
      return { error: (err as Error).message };
    }
  });

  // Cookie import from the user's Chromium browsers into one persistent profile.
  // Every chat shares the profiles, so there is no per-chat "use imported cookies" step.
  const userData = app.getPath("userData");
  const recordsFile = join(userData, "browser-import-sites.json");
  const promptFile = join(userData, "browser-import-prompt.json");
  const tickets = new TicketBook();
  const mac = process.platform === "darwin";
  // Read at most once, at the first import, like the chat engine: a policy change applies after a restart.
  let policy: Promise<PolicyDocument | null> | undefined;
  const importAllowed = async () => {
    policy ??= readManagedPolicy(thisMachine(join(userData, "managed-policy.jwt"), (url, init) => net.fetch(url, init)));
    if (await allowsCookieImport(policy)) return true;
    options.log("agent browser: the managed policy refused the cookie import");
    return false;
  };
  const sourceById = (id: unknown) => listSources(homedir()).find((s) => s.id === id) ?? null;

  ipcMain.handle("browser:import-info", (event) => {
    if (!options.isAppSender(event) || !mac) return { supported: false };
    const prompt = readPrompt(promptFile);
    const sources = listSources(homedir()).map((s) => ({ id: s.id, browser: s.browser.id, browserName: s.browser.name, profileName: s.profileName }));
    return { supported: true, sources, records: readRecords(recordsFile), prompt: promptVisible(prompt), lastSource: prompt.lastSource ?? null, touchId: systemPreferences.canPromptTouchID(), profiles: true };
  });
  ipcMain.handle("browser:import-sites", async (event, raw: unknown) => {
    if (!options.isAppSender(event) || !mac) return { error: "failed" };
    const request = (raw ?? {}) as { source?: unknown; texts?: unknown };
    const source = sourceById(request.source);
    const texts = textsOf(request.texts, ["message", "detail", "ok", "cancel", "reason"] as const) satisfies ConsentTexts | null;
    // The profile is part of what the user consents to. A bad one must not become the default one.
    const asked = (request.texts as { profile?: unknown } | null)?.profile;
    const profile = asked === undefined ? DEFAULT_PROFILE : profileId(asked);
    if (!source) return { error: "nostore" };
    if (!texts || !profile || isIncognito(profile)) return { error: "failed" };
    if (!(await importAllowed())) return { error: "policy" };
    if (!(await consent(texts, liveWindow()))) return { cancelled: true };
    try {
      const current = browser.activeTab()?.url() ?? "";
      const host = /^https?:/.test(current) ? new URL(current).hostname : "";
      const sites = orderSites(listSites(source), host ? siteOf(host) : null);
      return { ticket: tickets.issue(source.id, sites.map((s) => s.site), profile), browserName: source.browser.name, profileName: source.profileName, sites };
    } catch (err) {
      options.log(`agent browser: cookie site list failed: ${(err as Error).message}`);
      return { error: err instanceof ImportError ? err.code : "failed" };
    }
  });
  ipcMain.handle("browser:import-run", async (event, raw: unknown) => {
    if (!options.isAppSender(event) || !mac) return { error: "failed" };
    if (!(await importAllowed())) return { error: "policy" };
    const request = (raw ?? {}) as { ticket?: unknown; sites?: unknown };
    const granted = tickets.take(String(request.ticket ?? ""));
    const source = granted && sourceById(granted.sourceId);
    if (!granted || !source) return { error: "timeout" };
    // Only sites that the consented list showed: the web app cannot widen the import.
    const sites = Array.isArray(request.sites) ? request.sites.filter((s): s is string => typeof s === "string" && granted.sites.has(s)) : [];
    try {
      const target = sessionOf(granted.profile);
      const result = await importCookies({ source, sites, password: () => keychainPassword(source.browser), setCookie: (details) => target.cookies.set(details) });
      // Counts only: a cookie value never reaches the log.
      options.log(`agent browser: imported ${result.imported} cookies for ${result.sites.length} sites from ${source.browser.name}, ${result.failedSites.length} sites partly failed`);
      if (result.sites.length) {
        addRecords(recordsFile, result.sites, Date.now(), granted.profile);
        updatePrompt(promptFile, "done", Date.now(), source.id);
        const imported = new Set(result.sites);
        for (const tab of views) {
          const url = tab.url();
          if (tab.profile === granted.profile && /^https?:/.test(url) && imported.has(siteOf(new URL(url).hostname))) tab.reload();
        }
      }
      return { ...result, browserName: source.browser.name };
    } catch (err) {
      options.log(`agent browser: cookie import failed: ${(err as Error).message}`);
      return { error: err instanceof ImportError ? err.code : "failed", browserName: source.browser.name };
    }
  });
  ipcMain.handle("browser:import-remove", async (event, raw: unknown) => {
    if (!options.isAppSender(event)) return [];
    // A list alone is for the default profile; `{ sites, profile }` names one; null is every import.
    const given = raw && !Array.isArray(raw) ? (raw as { sites?: unknown; profile?: unknown }) : { sites: raw, profile: DEFAULT_PROFILE };
    const profile = profileId(given.profile);
    const sites = Array.isArray(given.sites) ? given.sites.filter((s): s is string => typeof s === "string") : [];
    const records = readRecords(recordsFile).map((r) => ({ site: r.site, profile: r.profile ?? DEFAULT_PROFILE }));
    const drop = raw === null ? records : profile ? sites.map((site) => ({ site, profile })) : [];
    for (const id of new Set(drop.map((r) => r.profile))) {
      const { cookies } = sessionOf(id);
      const names = drop.filter((r) => r.profile === id).map((r) => r.site);
      for (const cookie of await cookies.get({})) {
        const host = (cookie.domain ?? "").replace(/^\./, "");
        // An old record can name a shared suffix such as github.io, so match by name and not by siteOf.
        if (!names.some((site) => host === site || host.endsWith(`.${site}`))) continue;
        await cookies.remove(`${cookie.secure ? "https" : "http"}://${host}${cookie.path ?? "/"}`, cookie.name).catch(() => undefined);
      }
    }
    return raw === null ? removeRecords(recordsFile, null) : profile ? removeRecords(recordsFile, sites, profile) : readRecords(recordsFile);
  });
  ipcMain.handle("browser:import-prompt", (event, raw: unknown) => {
    if (!options.isAppSender(event) || (raw !== "snooze" && raw !== "dismiss")) return;
    updatePrompt(promptFile, raw);
  });
  ipcMain.handle("browser:clear-data", async (event) => {
    if (!options.isAppSender(event)) return;
    await ses.clearStorageData();
    await ses.clearCache();
    await forgetCertificates(ses);
    removeRecords(recordsFile, null, DEFAULT_PROFILE);
    // An open page still shows the signed-in content until it loads again.
    for (const tab of views) if (/^https?:/.test(tab.url())) tab.reload();
  });
  ipcMain.handle("browser:open-privacy-settings", (event) => {
    if (options.isAppSender(event) && mac) void shell.openExternal(FILES_AND_FOLDERS);
  });

  const server = await startControlServer(browser, (write) => {
    const end = preview.connect(write);
    return { line: (line) => preview.receive(line), end };
  });
  control = server.url;
  writeControlFile(options.localStateDir, server);
  options.log(`agent browser control on ${server.url}`);

  return async () => {
    removeControlFile(options.localStateDir);
    browser.closeAll();
    await server.close();
  };
}

/** Say why a load failed, for the log. The message of a load error holds the full URL, so only its code is safe. */
const failure = (err: Error) => (err as { code?: string }).code ?? "not allowed";
const hostOf = (url: string) => (URL.canParse(url) ? new URL(url).host : "a bad address");

/** System Settings > Privacy & Security > Files & Folders. */
const FILES_AND_FOLDERS = "x-apple.systempreferences:com.apple.preference.security?Privacy_FilesAndFolders";

/** The consent texts in the user's language: the web app owns the translations. */
interface ConsentTexts {
  message: string;
  detail: string;
  ok: string;
  cancel: string;
  /** Touch ID shows it as "<app> is trying to <reason>". */
  reason: string;
}

/** The question before a page with unsaved changes goes away. */
type LeaveTexts = Record<"message" | "detail" | "leave" | "stay", string>;

/** Read the texts that the web app sends, or null when one is missing or too long. */
function textsOf<K extends string>(raw: unknown, keys: readonly K[]): Record<K, string> | null {
  const t = (raw ?? {}) as Record<string, unknown>;
  return keys.every((k) => typeof t[k] === "string" && t[k] && (t[k] as string).length <= 500) ? (t as Record<K, string>) : null;
}

/**
 * Ask the user, before the site list, to let Skynet read a browser's sign-ins.
 * Touch ID answers when the Mac has it; otherwise a native dialog with Cancel as the default.
 *
 * Args:
 *   texts: The question in the user's language.
 *   win: The app window, for a sheet; null shows a free dialog.
 *
 * Returns:
 *   True when the user agreed.
 */
async function consent(texts: ConsentTexts, win: BrowserWindow | null): Promise<boolean> {
  if (systemPreferences.canPromptTouchID()) {
    try {
      await systemPreferences.promptTouchID(texts.reason);
      return true;
    } catch {
      return false;
    }
  }
  const box = {
    type: "question" as const,
    message: texts.message,
    detail: texts.detail,
    buttons: [texts.ok, texts.cancel],
    defaultId: 1,
    cancelId: 1,
  };
  const { response } = win ? await dialog.showMessageBox(win, box) : await dialog.showMessageBox(box);
  return response === 0;
}

/**
 * Read a browser's cookie password from the login keychain. macOS asks the user to allow it.
 *
 * Raises:
 *   ImportError: "timeout" when the user does not answer in 2 minutes, else "keychain".
 */
function keychainPassword(browser: BrowserKind): Promise<string> {
  return new Promise((resolve, reject) => {
    execFile("/usr/bin/security", ["find-generic-password", "-w", "-s", browser.keychain.service, "-a", browser.keychain.account], { timeout: 120_000 }, (err, stdout) => {
      if (err) reject(new ImportError((err as { killed?: boolean }).killed ? "timeout" : "keychain"));
      else resolve(stdout.trim());
    });
  });
}

/** Read the pane rectangle that the web app sends, or null to hide the page. */
export function parseBounds(raw: unknown): Rect | null {
  if (raw === null || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const values = [r.x, r.y, r.width, r.height];
  if (!values.every((v) => typeof v === "number" && Number.isFinite(v))) return null;
  const [x, y, width, height] = (values as number[]).map((v) => Math.round(v));
  if (width < 1 || height < 1) return null;
  return { x: Math.max(0, x), y: Math.max(0, y), width, height };
}
