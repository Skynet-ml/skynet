import { join } from "node:path";

import { type CdpRelayConnection, createCdpRelayConnection } from "./t3-cdp-relay";

// The app's browser as the engine's preview host. The engine opens a tab, this
// host makes a real page for it, and the engine's agent tools drive that page
// through a relay to the page's debugger. Without this host the engine starts a
// headless browser of its own, and the user sees nothing.
//
// The lines are the engine's own desktop channel. The lines whose type starts
// with "host." are only between this app and its adapter.

/** The one page of a tab, as the relay drives it. */
export interface PreviewPage {
  /** The tab's id in the app's own strip. */
  readonly id: string;
  /** Wait until the page can answer debugger commands. */
  ready(): Promise<void>;
  send(method: string, params: Record<string, unknown>, sessionId?: string): Promise<unknown>;
  /** Hear the debugger's events, and its end; returns the unsubscribe. */
  listen(onEvent: (method: string, params: unknown, sessionId: string | undefined) => void, onDetach: () => void): () => void;
  /** Start (with the engine's options) or stop the page's pictures. The app can use them too, so the page counts its users. */
  screencast(options: Record<string, unknown> | null): Promise<unknown>;
  /** Force the page to paint a frame: a hidden page answers no screenshot without one. */
  repaint(): Promise<unknown>;
  url(): string;
  title(): string;
  userAgent(): string;
}

/** What the engine asks for a tab. */
export interface PreviewView {
  viewport: { width: number; height: number } | null;
  zoom: number;
  colorScheme: "system" | "light" | "dark";
}

export interface PreviewOpen extends PreviewView {
  chat: string;
  profileId: string | null;
  /** True when the tab must come to the front. */
  reveal: boolean;
  /** True when the agent itself asked to show the tab. */
  asked: boolean;
}

/** The app's side: it makes, closes and shows the pages. */
export interface PreviewPages {
  open(request: PreviewOpen): PreviewPage;
  /** Give the agent of a chat a page that the user opened; null when the page is gone or the user took it back. */
  adopt(id: string, chat: string): PreviewPage | null;
  /** The engine lets a page go, and the page stays open. */
  release(id: string): void;
  close(id: string): void;
  view(id: string, view: PreviewView): void;
  reveal(id: string, asked: boolean): void;
  /** An agent sent input to the tab. */
  used(id: string): void;
  /** An agent's pointer moved or clicked, in viewport pixels. */
  pointer(id: string, phase: "move" | "click", x: number, y: number): void;
  /** Whether the user can see the tab now. */
  visible(id: string): boolean;
}

/** The part of Electron's download that the host uses. */
export interface PreviewDownload {
  setSavePath(path: string): void;
  getSavePath(): string;
  getFilename(): string;
  once(event: "done", listener: (event: unknown, state: string) => void): unknown;
}

interface Key {
  threadId: string;
  tabId: string;
}

interface Tab {
  key: Key;
  page: PreviewPage;
  relay: CdpRelayConnection | null;
  stopListening: (() => void) | null;
  /** The sessions that get screencast frames; the main connection is undefined. */
  viewers: Set<string | undefined>;
  attached: boolean;
  shown: boolean | null;
  recording: boolean;
  /** The view that the engine asked for last: the same one again must not undo the user's own zoom. */
  view: string;
  popups: number;
  shots: Promise<unknown>;
  /** Where the engine wants the page's downloads, and the name of the one that starts now. */
  downloadDirectory: string | null;
  downloadGuid: string | null;
  /** Downloads that the user also gets: the engine hears of the end only after the copy, because it can then delete the file. */
  copies: Map<string, (() => void) | null>;
  /** The sessions that showed the page's pictures to a person. What they send is not the agent's. */
  streamers: Set<string>;
  agentInputAt: number;
  /** The agent did something that can go on in the page, and no person used the page after it. */
  agentOwnsPage: boolean;
  /** Presses of the engine that run now. Electron reports them like the user's own. */
  relayedPresses: number;
}

const keyOf = (key: Key) => `${key.threadId}\u0000${key.tabId}`;

/** A command after which the user sees that the agent works in the tab. */
const AGENT_INPUT = /"method":"(?:Input\.|Page\.(?:navigate|reload)|DOM\.setFileInputFiles)/;
/** After one of these commands, a download is the agent's for a short time. */
const AGENT_STEP = /"method":"(?:Input\.|Page\.navigate"|Runtime\.(?:evaluate|callFunctionOn)")/;
const AGENT_STEP_MS = 5_000;
const COPY_MS = 30_000;
const RELAYED_PRESS = new Set<unknown>(["mousePressed", "keyDown", "rawKeyDown", "touchStart"]);
/** The pointer that a viewer moves over the picture starts nothing in the page. */
const POINTER_TRAVEL = new Set<unknown>(["mouseMoved", "mouseWheel"]);
/** Commands that can leave work running in the page. The engine's own reads use a world of their own or get a plain value. */
const claimsPage = (method: string, params: Record<string, unknown>) =>
  method.startsWith("Input.") ||
  method === "Page.navigate" ||
  (method === "Runtime.evaluate" && params.contextId === undefined && (params.awaitPromise !== undefined || params.returnByValue !== true));
/** How long a hidden page can hold back a frame before a forced paint. */
const STALL_MS = 250;
const MAX_STALL_MS = 2_000;
const FIRST_PAGE_MS = 5_000;
const MAX_URL = 2_048;
/** A script in a page must not fill the strip. */
const MAX_POPUPS = 5;

const text = (value: unknown, max = 256): string => (typeof value === "string" && value.length > 0 && value.length <= max ? value : "");
const inRange = (value: unknown, min: number, max: number): value is number => typeof value === "number" && Number.isFinite(value) && value >= min && value <= max;

function viewOf(raw: Record<string, unknown>): PreviewView {
  const size = raw.viewport as { width?: unknown; height?: unknown } | null | undefined;
  return {
    viewport: size && inRange(size.width, 240, 3840) && inRange(size.height, 240, 3840) ? { width: size.width, height: size.height } : null,
    zoom: inRange(raw.zoom, 0.25, 5) ? raw.zoom : 1,
    colorScheme: raw.colorScheme === "light" || raw.colorScheme === "dark" ? raw.colorScheme : "system",
  };
}

/** Serves the engine's tabs with the app's own pages. */
export class PreviewHost {
  private readonly tabs = new Map<string, Tab>();
  private write: ((line: string) => void) | null = null;
  /** The pages of the user that a chat's pane shows, by page id. The engine gets them again after each of its starts. */
  private readonly shared = new Map<string, string>();

  constructor(
    private readonly pages: PreviewPages,
    private readonly log: (line: string) => void,
  ) {}

  /**
   * Take a new connection from the engine's adapter. It replaces the old one,
   * and each open tab is announced again.
   *
   * Args:
   *   write: Sends one line to the adapter.
   *
   * Returns:
   *   A function that ends the connection.
   */
  connect(write: (line: string) => void): () => void {
    this.write = write;
    for (const tab of this.tabs.values()) {
      this.dropRelay(tab);
      if (tab.attached) this.announce(tab);
    }
    return () => {
      if (this.write !== write) return;
      this.write = null;
      for (const tab of this.tabs.values()) this.dropRelay(tab);
    };
  }

  /** Read one line from the adapter. A bad line changes nothing. */
  receive(line: string): void {
    let raw: Record<string, unknown>;
    try {
      raw = JSON.parse(line) as Record<string, unknown>;
    } catch {
      return;
    }
    if (typeof raw !== "object" || raw === null) return;
    if (raw.type === "host.hello") return this.restart();
    const key = { threadId: text(raw.threadId), tabId: text(raw.tabId) };
    if (!key.threadId || !key.tabId) return;
    if (raw.type === "host.open") return this.open(key, raw);
    const tab = this.tabs.get(keyOf(key));
    if (!tab) return;
    switch (raw.type) {
      case "host.close": {
        // The engine can end its use of a page of the user, but not the page.
        const users = this.shared.delete(tab.page.id);
        this.forget(tab);
        if (users) this.pages.release(tab.page.id);
        else this.pages.close(tab.page.id);
        return;
      }
      case "cdp":
        if (typeof raw.message !== "string") return;
        if (AGENT_INPUT.test(raw.message)) this.pages.used(tab.page.id);
        if (AGENT_STEP.test(raw.message)) tab.agentInputAt = performance.now();
        this.relayOf(tab).receive(raw.message);
        return;
      case "release":
        this.dropRelay(tab);
        return;
      case "pointer":
        if ((raw.phase === "move" || raw.phase === "click") && inRange(raw.x, -1e5, 1e5) && inRange(raw.y, -1e5, 1e5)) this.pages.pointer(tab.page.id, raw.phase, raw.x, raw.y);
        return;
    }
  }

  /** True when the engine drives this tab of the strip. */
  owns(id: string): boolean {
    return this.byId(id) !== undefined;
  }

  /** The page got a press. One that the engine sent is not the user's. */
  pressed(id: string): void {
    const tab = this.byId(id);
    if (tab?.relayedPresses === 0) tab.agentOwnsPage = false;
  }

  /** The user used the app's own controls, such as the address bar, on the page. */
  personTook(id: string): void {
    const tab = this.byId(id);
    if (tab) tab.agentOwnsPage = false;
  }

  /** True when the user, and not an agent, started the download that begins now in this tab. */
  humanStartedDownload(id: string): boolean {
    const tab = this.byId(id);
    return tab !== undefined && !tab.agentOwnsPage && performance.now() - tab.agentInputAt > AGENT_STEP_MS;
  }

  /**
   * Save a download where the engine asked for it.
   *
   * Args:
   *   id: The tab of the page.
   *   item: The download that begins.
   *   copy: Gives the user a copy of the finished file, when the user started it.
   *
   * Returns:
   *   False when the engine wants no downloads of this page. The browser then asks the user where to save it.
   */
  placeDownload(id: string, item: PreviewDownload, copy?: (path: string, name: string) => Promise<unknown>): boolean {
    const tab = this.byId(id);
    const guid = tab?.downloadGuid;
    if (!tab?.downloadDirectory || !guid) return false;
    item.setSavePath(join(tab.downloadDirectory, guid));
    tab.downloadGuid = null;
    if (!copy) return true;
    tab.copies.set(guid, null);
    const release = () => {
      const forward = tab.copies.get(guid);
      tab.copies.delete(guid);
      forward?.();
    };
    item.once("done", (_event, state) => {
      if (state !== "completed") return release();
      const late = setTimeout(() => {
        this.log("preview host: the copy of a download is slow");
        release();
      }, COPY_MS);
      copy(item.getSavePath(), item.getFilename())
        .catch((err: Error) => this.log(`preview host: the copy of a download failed: ${(err as NodeJS.ErrnoException).code ?? err.name}`))
        .finally(() => {
          clearTimeout(late);
          release();
        });
    });
    return true;
  }

  /** The tab left the strip, or its page is gone: the engine closes its side. */
  closed(id: string): void {
    this.shared.delete(id);
    const tab = this.byId(id);
    if (!tab) return;
    this.forget(tab);
    this.emit({ type: "host.closed", ...tab.key });
  }

  /** The pane of a chat shows a page that the user opened: the engine makes it a tab of that chat. */
  share(id: string, chat: string): void {
    if (this.shared.get(id) === chat) return;
    const tab = this.byId(id);
    if (tab) {
      // An agent opened it. Only a page of the user moves with the pane.
      if (!this.shared.has(id)) return;
      this.closed(id);
      this.pages.release(id);
    }
    this.shared.set(id, chat);
    this.emit({ type: "host.adopt", threadId: chat, page: id });
  }

  /** The user stopped the agent of a chat that uses a tab of the engine. */
  stopped(id: string): void {
    const tab = this.byId(id);
    if (tab) this.emit({ type: "host.stopped", ...tab.key });
  }

  /** A page of the engine opened a popup: the engine opens it as a tab of the same chat. */
  popup(id: string, url: string): void {
    const tab = this.byId(id);
    if (!tab || url.length > MAX_URL || tab.popups >= MAX_POPUPS) return;
    tab.popups += 1;
    this.emit({ type: "host.popup", ...tab.key, url });
  }

  /** The user records the tab, so the engine keeps it painted. */
  recording(id: string, on: boolean): void {
    const tab = this.byId(id);
    if (!tab || tab.recording === on) return;
    tab.recording = on;
    if (tab.attached) this.emit({ type: "recording", ...tab.key, recording: on });
  }

  loadFailed(id: string, url: string, code: number, description: string): void {
    const tab = this.byId(id);
    if (tab?.attached) this.emit({ type: "loadFailed", ...tab.key, url: url.slice(0, MAX_URL), code, description });
  }

  /** Tell the engine which tabs the user sees, after each layout. */
  layoutChanged(): void {
    for (const tab of this.tabs.values()) if (tab.attached) this.reportShown(tab);
  }

  /** The engine started again and knows none of the old tabs. The pages stay, and the user's pages are offered again. */
  private restart(): void {
    for (const tab of [...this.tabs.values()]) {
      this.forget(tab);
      this.pages.release(tab.page.id);
    }
    for (const [page, chat] of this.shared) this.emit({ type: "host.adopt", threadId: chat, page });
  }

  private byId(id: string): Tab | undefined {
    return [...this.tabs.values()].find((tab) => tab.page.id === id);
  }

  private open(key: Key, raw: Record<string, unknown>): void {
    const view = viewOf(raw);
    const known = this.tabs.get(keyOf(key));
    if (known) {
      if (JSON.stringify(view) !== known.view) {
        known.view = JSON.stringify(view);
        this.pages.view(known.page.id, view);
      }
      if (raw.reveal === true) this.pages.reveal(known.page.id, raw.asked === true);
      // A lost debugger ended the attachment; the engine asks again until it is back.
      if (!known.attached) void this.attach(known);
      return;
    }
    const chat = text(raw.chat);
    if (!chat) return;
    const userPage = text(raw.page);
    let page: PreviewPage;
    try {
      const adopted = userPage ? (this.shared.get(userPage) === chat && !this.owns(userPage) ? this.pages.adopt(userPage, chat) : null) : undefined;
      if (adopted === null) return this.emit({ type: "host.closed", ...key });
      page = adopted ?? this.pages.open({ ...view, chat, profileId: text(raw.profileId, 64) || null, reveal: raw.reveal === true, asked: raw.reveal === true && raw.asked === true });
    } catch (err) {
      // The strip is full: the engine then uses its own headless page.
      this.log(`preview host: no tab for the engine: ${(err as Error).message}`);
      return;
    }
    const tab: Tab = { key, page, relay: null, stopListening: null, viewers: new Set(), attached: false, shown: null, recording: false, view: JSON.stringify(view), popups: 0, shots: Promise.resolve(), downloadDirectory: null, downloadGuid: null, copies: new Map(), streamers: new Set(), agentInputAt: Number.NEGATIVE_INFINITY, agentOwnsPage: false, relayedPresses: 0 };
    this.tabs.set(keyOf(key), tab);
    // The user chose the zoom and the size of an own page.
    if (!userPage) this.pages.view(page.id, view);
    void this.attach(tab);
  }

  private async attach(tab: Tab): Promise<void> {
    if (tab.stopListening) return;
    tab.stopListening = tab.page.listen(
      (method, params, sessionId) => {
        if (!this.holdsBack(tab, method, params, sessionId)) tab.relay?.event(method, params, sessionId);
      },
      () => {
        this.detach(tab);
        if (this.tabs.get(keyOf(tab.key)) === tab) this.emit({ type: "detached", ...tab.key });
      },
    );
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([
        tab.page.ready(),
        new Promise((_, reject) => {
          timer = setTimeout(() => reject(new Error("the page did not get ready")), FIRST_PAGE_MS);
        }),
      ]);
    } catch (err) {
      this.detach(tab);
      this.log(`preview host: attach failed: ${(err as Error).message}`);
      return;
    } finally {
      clearTimeout(timer);
    }
    if (this.tabs.get(keyOf(tab.key)) !== tab || !tab.stopListening) return;
    tab.attached = true;
    this.announce(tab);
  }

  /** Follow the page's downloads. True for the end of one whose copy is not ready: the engine hears of it later. */
  private holdsBack(tab: Tab, method: string, params: unknown, sessionId: string | undefined): boolean {
    const { guid, state } = (params ?? {}) as { guid?: unknown; state?: unknown };
    if (method === "Page.downloadWillBegin") tab.downloadGuid = typeof guid === "string" ? guid : null;
    if (method !== "Page.downloadProgress" && method !== "Browser.downloadProgress") return false;
    const { relay } = tab;
    if (state !== "completed" || !relay || typeof guid !== "string" || !tab.copies.has(guid)) return false;
    tab.copies.set(guid, () => relay.event(method, params, sessionId));
    return true;
  }

  private announce(tab: Tab): void {
    this.emit({ type: "attached", ...tab.key });
    tab.shown = null;
    this.reportShown(tab);
    if (tab.recording) this.emit({ type: "recording", ...tab.key, recording: true });
  }

  private reportShown(tab: Tab): void {
    const shown = this.pages.visible(tab.page.id);
    if (tab.shown === shown) return;
    tab.shown = shown;
    this.emit({ type: "shown", ...tab.key, shown });
  }

  private detach(tab: Tab): void {
    this.dropRelay(tab);
    tab.stopListening?.();
    tab.stopListening = null;
    tab.attached = false;
    tab.shown = null;
    tab.downloadDirectory = null;
    tab.downloadGuid = null;
    tab.agentInputAt = Number.NEGATIVE_INFINITY;
    tab.agentOwnsPage = false;
  }

  private forget(tab: Tab): void {
    this.tabs.delete(keyOf(tab.key));
    const attached = tab.attached;
    this.detach(tab);
    if (attached) this.emit({ type: "detached", ...tab.key });
  }

  private dropRelay(tab: Tab): void {
    if (!tab.relay) return;
    tab.relay = null;
    tab.copies.clear();
    tab.streamers.clear();
    if (tab.viewers.size > 0) void tab.page.screencast(null).catch(() => undefined);
    tab.viewers.clear();
    // The next connection attaches to the page's frames again, and gets their events only after this.
    void tab.page.send("Target.setAutoAttach", { autoAttach: false, waitForDebuggerOnStart: false, flatten: true }).catch(() => undefined);
  }

  private relayOf(tab: Tab): CdpRelayConnection {
    if (tab.relay) return tab.relay;
    const { page, key } = tab;
    const relay = createCdpRelayConnection(
      {
        send: (method, params, sessionId, owner, received) => this.send(tab, method, params, sessionId, owner, received),
        sessionDetached: (owner) => void this.stopScreencast(tab, owner).catch(() => undefined),
        receivesScreencast: (owner) => tab.viewers.has(owner),
        ackScreencastFrame: (sessionId) => void page.send("Page.screencastFrameAck", { sessionId }).catch(() => undefined),
        targetId: async () => ((await page.send("Target.getTargetInfo", {})) as { targetInfo: { targetId: string } }).targetInfo.targetId,
        url: () => page.url(),
        title: () => page.title(),
        userAgent: () => page.userAgent(),
        setDownloadDirectory: (directory) => {
          if (tab.relay === relay) tab.downloadDirectory = directory;
        },
      },
      (message) => {
        if (tab.relay === relay) this.emit({ type: "cdp", ...key, message });
      },
      () => {
        if (tab.relay !== relay) return;
        // Messages were lost, so the engine must connect again.
        this.detach(tab);
        this.emit({ type: "detached", ...key });
      },
    );
    tab.relay = relay;
    return relay;
  }

  private async send(tab: Tab, method: string, params: Record<string, unknown>, sessionId: string | undefined, owner: string | undefined, received?: () => void): Promise<unknown> {
    const byAgent = owner === undefined || !tab.streamers.has(owner);
    if (byAgent && claimsPage(method, params)) tab.agentOwnsPage = true;
    else if (!byAgent && method.startsWith("Input.") && !POINTER_TRAVEL.has(params.type)) tab.agentOwnsPage = false;
    if (sessionId === undefined && method === "Page.startScreencast") {
      if (owner !== undefined) tab.streamers.add(owner);
      const first = tab.viewers.size === 0;
      tab.viewers.add(owner);
      return first ? tab.page.screencast(params) : {};
    }
    if (sessionId === undefined && method === "Page.stopScreencast") return this.stopScreencast(tab, owner);
    if (method === "Page.captureScreenshot") {
      // Chromium mixes up the sizes of two screenshots at one time.
      const shot = tab.shots.then(() => this.painted(tab, () => tab.page.send(method, params, sessionId)));
      tab.shots = shot.catch(() => undefined);
      return shot;
    }
    if (method.startsWith("Input.")) {
      const press = RELAYED_PRESS.has(params.type);
      if (press) tab.relayedPresses += 1;
      try {
        return await this.painted(tab, () => tab.page.send(method, params, sessionId));
      } finally {
        if (press) tab.relayedPresses -= 1;
      }
    }
    const result = await tab.page.send(method, params, sessionId);
    received?.();
    return result;
  }

  private async stopScreencast(tab: Tab, owner: string | undefined): Promise<unknown> {
    if (!tab.viewers.delete(owner) || tab.viewers.size > 0) return {};
    return tab.page.screencast(null);
  }

  /** Run a command that needs a frame, and force one each time the page holds it back. */
  private async painted(tab: Tab, run: () => Promise<unknown>): Promise<unknown> {
    let wait = STALL_MS;
    let timer: ReturnType<typeof setTimeout>;
    const again = () => {
      timer = setTimeout(() => {
        void tab.page.repaint().catch(() => undefined);
        wait = Math.min(wait * 2, MAX_STALL_MS);
        again();
      }, wait);
    };
    again();
    try {
      return await run();
    } finally {
      clearTimeout(timer!);
    }
  }

  private emit(event: Record<string, unknown>): void {
    this.write?.(JSON.stringify(event));
  }
}
