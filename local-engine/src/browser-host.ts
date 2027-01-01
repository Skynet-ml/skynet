/**
 * Joins T3's browser to the browser of the Skynet desktop app, so an agent uses tabs that the user sees.
 *
 * T3 speaks lines of JSON over two pipes, and the desktop app over one local socket. This file passes T3's own lines on
 * without a change. Lines whose type starts with `host.` are between this file and the app: which tab gets a page, and
 * what the user did to it. Without the app, T3 gives the agent a browser without a window.
 */
import { readFileSync } from "node:fs";
import { request } from "node:http";
import type { Duplex, Readable, Writable } from "node:stream";
import type { Context } from "./context.ts";
import { WS_METHODS, id, type RpcStreamValue } from "./t3.ts";
import type { TurnsApi } from "./types.ts";

type Snapshot = Extract<RpcStreamValue<typeof WS_METHODS.subscribePreviewEvents>, { snapshot: unknown }>["snapshot"];
type ThreadId = Snapshot["threadId"];

interface Pipes {
  /** T3 reads what happens in the pages. */
  readonly events: Writable;
  /** T3 writes what the pages must do. */
  readonly commands: Readable;
}

interface HostLine {
  readonly type: string;
  readonly threadId: string;
  readonly tabId: string;
  readonly url?: string;
  readonly page?: string;
}

const PROTOCOL = "skynet-preview-host";
/** The app writes its address to a file at each start, so a lost app is looked for again and again. */
const LOOK_AGAIN_MS = 1_500;

/** Calls `onLine` for each full line. A page's picture is one long line in many parts, so the parts wait in a list. */
function readLines(stream: Readable, onLine: (line: string) => void): void {
  let parts: string[] = [];
  stream.setEncoding("utf8");
  stream.on("data", (chunk: string) => {
    const lines = chunk.split("\n");
    parts.push(lines[0]!);
    for (const next of lines.slice(1)) {
      const line = parts.join("");
      parts = [next];
      if (line) onLine(line);
    }
  });
}

export class BrowserHost {
  readonly #controlFile: string;
  /** Tabs that T3 shows with a window, by tab id. */
  readonly #tabs = new Map<string, Snapshot>();
  /** The last wish to show a tab that the app got, by tab id. A second wish has a new number. */
  readonly #revealed = new Map<string, number | string>();
  /** The user's pages that became a tab of a chat, by tab id. */
  readonly #pages = new Map<string, string>();
  /** The chat of each page that the user's pane shows, also when its agents may not use it yet. */
  readonly #offers = new Map<string, string>();
  /** Offered pages of a chat that T3 does not have yet: it comes with the first message. */
  readonly #early = new Set<string>();
  readonly #adopting = new Map<string, Promise<void>>();
  #pipes: Pipes | undefined;
  #socket: Duplex | undefined;
  #context: Context | undefined;
  #turns: TurnsApi | undefined;
  #mayUse: (chatId: string) => Promise<boolean> = async () => true;
  /** A new T3 server knows no tab, so the app must forget the old ones. */
  #fresh = true;
  #timer: NodeJS.Timeout | undefined;
  #stops: (() => void)[] = [];
  #closed = false;

  constructor(controlFile: string) {
    this.#controlFile = controlFile;
  }

  /** The pipes of a T3 server that just started. */
  attach(pipes: Pipes): void {
    this.#pipes = pipes;
    this.#tabs.clear();
    this.#pages.clear();
    this.#revealed.clear();
    this.#offers.clear();
    this.#fresh = true;
    readLines(pipes.commands, (line) => this.#socket?.write(`${line}\n`));
  }

  /** Starts to look for the app. `mayUse` says whether the agent of a chat gets the browser at all. */
  open(context: Context, turns: TurnsApi, mayUse: (chatId: string) => Promise<boolean>): void {
    this.#context = context;
    this.#turns = turns;
    this.#mayUse = mayUse;
    this.#stops.push(
      context.shell.onChange(() => {
        for (const page of this.#early) {
          const chatId = this.#offers.get(page);
          if (chatId === undefined) this.#early.delete(page);
          else if (this.#hasChat(chatId)) this.#adopt(chatId, page);
        }
      }, () => {}),
      context.connection.onState((state) => {
        if (state === "connected") void this.#greet();
      }),
      context.connection.subscribe(WS_METHODS.subscribePreviewEvents, () => ({}), (event) => {
        if (event.type === "closed") this.#gone(event.threadId, event.tabId);
        else if ("snapshot" in event) void this.#shown(event.snapshot, event.type === "navigated");
      }, () => {}),
    );
    this.#look();
  }

  /** The user let more agents use the browser: the pages that waited for it become tabs now. */
  accessChanged(): void {
    for (const [page, chatId] of this.#offers) this.#adopt(chatId, page);
  }

  close(): void {
    this.#closed = true;
    clearTimeout(this.#timer);
    for (const stop of this.#stops) stop();
    this.#socket?.destroy();
  }

  #look(): void {
    if (this.#closed) return;
    const again = () => {
      if (this.#closed) return;
      this.#timer = setTimeout(() => this.#look(), LOOK_AGAIN_MS);
      this.#timer.unref();
    };
    let address: URL;
    let token: string;
    try {
      const control = JSON.parse(readFileSync(this.#controlFile, "utf8")) as { url: string; token: string };
      address = new URL("/preview-host", control.url);
      token = control.token;
      if (address.protocol !== "http:" || address.hostname !== "127.0.0.1" || typeof token !== "string") throw new Error("address");
    } catch {
      // The app does not run, or it writes the file at this moment.
      return again();
    }
    const call = request(address, { headers: { connection: "Upgrade", upgrade: PROTOCOL, authorization: `Bearer ${token}` } });
    call.once("error", again);
    call.once("response", (response) => {
      response.resume();
      again();
    });
    call.once("upgrade", (_response, socket: Duplex, first: Buffer) => {
      if (this.#closed) return void socket.destroy();
      if (first.length > 0) socket.unshift(first);
      this.#socket = socket;
      socket.on("error", () => {});
      socket.once("close", () => {
        this.#socket = undefined;
        // T3 must not wait for pages that are gone. It asks for them again when an agent needs them.
        for (const tab of this.#tabs.values()) this.#toT3({ type: "detached", threadId: tab.threadId, tabId: tab.tabId });
        again();
      });
      readLines(socket, (line) => this.#fromApp(line));
      void this.#greet();
    });
    call.end();
  }

  /** The app and T3 are both there. */
  #greet(): void {
    if (!this.#socket || this.#context?.connection.state !== "connected") return;
    if (this.#fresh) {
      this.#fresh = false;
      this.#toApp({ type: "host.hello" });
      return;
    }
    for (const tab of this.#tabs.values()) this.#give(tab);
    void this.#dropClosed();
  }

  /** T3 does not repeat the events that a lost connection missed. */
  async #dropClosed(): Promise<void> {
    for (const threadId of new Set([...this.#tabs.values()].map((tab) => tab.threadId))) {
      try {
        const { sessions } = await this.#context!.connection.call(WS_METHODS.previewList, { threadId: id<never>(threadId) });
        const live = new Set(sessions.map((session) => session.tabId));
        for (const tab of [...this.#tabs.values()]) if (tab.threadId === threadId && !live.has(tab.tabId)) this.#gone(threadId, tab.tabId);
      } catch {
        // The connection is lost again. Its return comes back here.
      }
    }
  }

  async #shown(tab: Snapshot, quiet: boolean): Promise<void> {
    if (tab.runtime !== "server") return;
    // T3 names the tab of an adopted page in its answer, and the event can be faster.
    await this.#adopting.get(tab.threadId);
    // T3 took a browser without a window, because the app did not take the tab in time.
    if (tab.headless) return this.#gone(tab.threadId, tab.tabId);
    this.#tabs.set(tab.tabId, tab);
    // A request to show the tab also comes as a "navigated" event.
    const { revealRequest } = tab;
    if (!quiet || (revealRequest && this.#revealed.get(tab.tabId) !== revealRequest.id)) this.#give(tab);
  }

  #give(tab: Snapshot): void {
    const { viewport } = tab;
    const page = this.#pages.get(tab.tabId);
    const wish = tab.revealRequest?.id ?? (tab.reveal ? "first" : undefined);
    const reveal = wish !== undefined && this.#revealed.get(tab.tabId) !== wish;
    if (reveal) this.#revealed.set(tab.tabId, wish);
    this.#toApp({
      type: "host.open",
      threadId: tab.threadId,
      tabId: tab.tabId,
      // A chat of Skynet and its thread of T3 have one id.
      chat: tab.threadId,
      ...(tab.profileId === undefined ? {} : { profileId: tab.profileId }),
      ...(page === undefined ? {} : { page }),
      reveal,
      // The agent itself asked for it, so the page shows also when the user turned the small window off.
      asked: reveal && tab.revealRequest?.force === true,
      viewport: viewport && viewport._tag !== "fill" ? { width: viewport.width, height: viewport.height } : null,
      zoom: tab.zoomFactor ?? 1,
      colorScheme: tab.colorScheme ?? "system",
    });
  }

  #gone(threadId: string, tabId: string): void {
    if (!this.#tabs.delete(tabId)) return;
    const page = this.#pages.get(tabId);
    if (page !== undefined) this.#offers.delete(page);
    this.#pages.delete(tabId);
    this.#revealed.delete(tabId);
    this.#toApp({ type: "host.close", threadId, tabId });
  }

  #fromApp(line: string): void {
    if (!line.startsWith('{"type":"host.')) return void this.#pipes?.events.write(`${line}\n`);
    let read: HostLine;
    try {
      read = JSON.parse(line) as HostLine;
    } catch {
      // One damaged line must not stop the engine.
      return;
    }
    const { type, threadId, tabId, url, page } = read;
    const { connection } = this.#context!;
    // Each of these can meet a chat or a tab that ended at the same moment. Then nothing is left to do.
    const ignore = () => {};
    if (type === "host.closed") {
      const own = this.#pages.get(tabId);
      if (own !== undefined) this.#offers.delete(own);
      this.#pages.delete(tabId);
      this.#tabs.delete(tabId);
      connection.call(WS_METHODS.previewClose, { threadId: id<ThreadId & never>(threadId), tabId: id<never>(tabId) }).catch(ignore);
    } else if (type === "host.stopped") {
      this.#turns!.stop(threadId).catch(ignore);
    } else if (type === "host.popup" && url) {
      connection.call(WS_METHODS.previewOpen, { threadId: id<never>(threadId), url, runtime: "server", reveal: true }).catch(ignore);
    } else if (type === "host.adopt" && page) {
      this.#offers.set(page, threadId);
      this.#adopt(threadId, page);
    }
  }

  /** Makes a page that the user opened a tab of the chat. No address goes to T3, because it would load the page again. */
  #adopt(chatId: string, page: string): void {
    const { connection, shell } = this.#context!;
    // One after the other, so that two offers of one page never make two tabs.
    const before = this.#adopting.get(chatId);
    const work = (async () => {
      await before;
      await shell.ready();
      if (!this.#hasChat(chatId)) return void this.#early.add(page);
      this.#early.delete(page);
      if (!(await this.#mayUse(chatId)) || this.#offers.get(page) !== chatId || [...this.#pages.values()].includes(page)) return;
      const tab = await connection.call(WS_METHODS.previewOpen, { threadId: id<never>(chatId), runtime: "server" });
      this.#pages.set(tab.tabId, page);
    })().catch(() => {
      // T3 is away. Its next start asks the app for the pages again.
    }).finally(() => {
      if (this.#adopting.get(chatId) === work) this.#adopting.delete(chatId);
    });
    this.#adopting.set(chatId, work);
  }

  #hasChat(chatId: string): boolean {
    for (const thread of this.#context!.shell.threads()) if (thread.id === chatId) return true;
    return false;
  }

  #toApp(line: Readonly<Record<string, unknown>>): void {
    this.#socket?.write(`${JSON.stringify(line)}\n`);
  }

  #toT3(line: Readonly<Record<string, unknown>>): void {
    this.#pipes?.events.write(`${JSON.stringify(line)}\n`);
  }
}
