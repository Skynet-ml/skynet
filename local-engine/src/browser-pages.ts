/** The pages of T3's own browser, which runs on this computer. A client without the desktop app sees them as pictures and acts through them. */
import type { Context } from "./context.ts";
import { openFromEngine } from "./engine-http.ts";
import { WS_METHODS, id, type RpcInput, type RpcStreamValue } from "./t3.ts";
import { LocalChatError, type BrowserApi, type BrowserPage, type BrowserPageEvent, type BrowserPageInput, type BrowserPageSize } from "./types.ts";

type Snapshot = Extract<RpcStreamValue<typeof WS_METHODS.subscribePreviewEvents>, { snapshot: unknown }>["snapshot"];
type Pages = Pick<BrowserApi, "watchPages" | "openPage" | "closePage" | "resizePage" | "adjustPage" | "openView" | "readDownload" | "sendFiles">;

const ROUTE = "/api/preview-stream";
const MAX_FAILURES = 5;
const RETRY_MS = 500;
const MAX_RETRY_MS = 10_000;
const TRANSFER_MS = 120_000;
/** A download travels inside one JSON answer. */
const MAX_DOWNLOAD = 100 * 1024 * 1024;
const GONE = 4404;
const NEEDS_SETUP = 4503;
const UNAVAILABLE = 4500;
/** What T3 says on the stream and the reader gets as it is. */
const PASSED = new Set(["viewport", "control", "clipboard", "download", "fileChooser", "fileChooserClosed", "selectMenu", "selectMenuClosed", "popup", "pointer", "probe"]);
/** What T3 takes from the person who looks at the page. */
const INPUTS = new Set([
  "takeControl", "releaseControl", "dialog", "mouse", "wheel", "key", "text", "resize", "navigate", "history", "reload", "stopLoading", "probe", "selectMenu",
]);

const STATES = { Idle: "empty", Loading: "loading", Success: "ready", LoadFailed: "failed" } as const;

function toPage({ tabId, navStatus, canGoBack, canGoForward, viewport, colorScheme, zoomFactor, openerTabId }: Snapshot): BrowserPage {
  return {
    id: tabId,
    url: navStatus._tag === "Idle" ? "" : navStatus.url,
    title: navStatus._tag === "Idle" ? "" : navStatus.title,
    state: STATES[navStatus._tag],
    ...(navStatus._tag === "LoadFailed" ? { problem: navStatus.description } : {}),
    canGoBack,
    canGoForward,
    size: viewport && viewport._tag !== "fill" ? { width: viewport.width, height: viewport.height } : null,
    colorScheme: colorScheme ?? "system",
    zoom: zoomFactor ?? 1,
    ...(openerTabId === undefined ? {} : { opener: openerTabId }),
  };
}

const toViewport = (size: BrowserPageSize | null) => (size ? { _tag: "freeform" as const, width: size.width, height: size.height } : { _tag: "fill" as const });
const where = (chatId: string, pageId: string) => ({ threadId: id<never>(chatId), tabId: id<never>(pageId) });
const query = (route: string, chatId: string, pageId: string, more: Readonly<Record<string, string>> = {}) =>
  `${ROUTE}/${route}?${new URLSearchParams({ threadId: chatId, tabId: pageId, ...more })}`;

export function createBrowserPages({ connection }: Pick<Context, "connection">): Pages {
  return {
    watchPages(chatId, onChange, onError) {
      let stopped = false;
      let reading = false;
      let stale = false;
      // One read at a time, and one more when something changed during it. So an old list never replaces a newer one.
      async function read(): Promise<void> {
        stale = true;
        if (reading) return;
        reading = true;
        while (stale && !stopped) {
          stale = false;
          try {
            const { sessions } = await connection.call(WS_METHODS.previewList, { threadId: id<never>(chatId) });
            if (!stopped && !stale) onChange(sessions.filter((session) => session.runtime === "server").map(toPage));
          } catch (error) {
            // A lost connection comes back, and its return reads the list again.
            if (!stopped && (error as LocalChatError).code !== "disconnected") onError(error as LocalChatError);
          }
        }
        reading = false;
      }
      const stops = [
        connection.onState((state) => {
          if (state === "connected") void read();
        }),
        connection.subscribe(WS_METHODS.subscribePreviewEvents, () => ({}), (event) => {
          if (event.threadId === chatId) void read();
        }, onError),
      ];
      void read();
      return () => {
        stopped = true;
        for (const stop of stops) stop();
      };
    },

    async openPage({ chatId, url, size, colorScheme, zoom }) {
      return toPage(
        await connection.call(WS_METHODS.previewOpen, {
          threadId: id<never>(chatId),
          runtime: "server",
          ...(url === undefined ? {} : { url }),
          ...(size ? { viewport: toViewport(size) } : {}),
          ...(colorScheme === undefined ? {} : { colorScheme }),
          ...(zoom === undefined ? {} : { zoomFactor: zoom }),
        } as RpcInput<typeof WS_METHODS.previewOpen>),
      );
    },

    async closePage(chatId, pageId) {
      await connection.call(WS_METHODS.previewClose, where(chatId, pageId));
    },

    async resizePage(chatId, pageId, size) {
      return toPage(await connection.call(WS_METHODS.previewResize, { ...where(chatId, pageId), viewport: toViewport(size) }));
    },

    async adjustPage(chatId, pageId, { colorScheme, zoom, hardReload, clear }) {
      const change = {
        ...where(chatId, pageId),
        ...(colorScheme === undefined ? {} : { colorScheme }),
        ...(zoom === undefined ? {} : { zoomFactor: zoom }),
        ...(hardReload ? { hardReload } : {}),
        ...(clear === undefined ? {} : { clear }),
      };
      return toPage(await connection.call(WS_METHODS.previewAdjust, change as RpcInput<typeof WS_METHODS.previewAdjust>));
    },

    async openView({ chatId, pageId, width, height }, onEvent) {
      const left = new AbortController();
      let cap = { width, height };
      let paused = false;
      let failures = 0;
      let frames = 0;
      /** The first picture of the open socket. An answer to an older picture must not count for a new socket. */
      let first = 0;
      let socket: WebSocket | undefined;
      let timer: NodeJS.Timeout | undefined;

      const emit = (event: BrowserPageEvent) => {
        if (!left.signal.aborted) onEvent(event);
      };
      const detach = () => {
        left.abort();
        clearTimeout(timer);
        socket?.close();
      };
      const last = (event: BrowserPageEvent) => {
        emit(event);
        detach();
      };
      const tell = (value: object) => {
        if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(value));
      };

      function connect(): void {
        const { baseUrl, authorization } = connection.http;
        const url = new URL(query("ws", chatId, pageId, { maxWidth: String(cap.width), maxHeight: String(cap.height), paused: String(paused) }), baseUrl);
        url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
        // Node's WebSocket takes headers. The browser type does not know them.
        const ws = new WebSocket(url, { headers: { authorization } } as never);
        ws.binaryType = "arraybuffer";
        socket = ws;
        first = frames + 1;
        let setup: { need: "sandbox" | "libraries"; command: string } | undefined;
        let reason: string | undefined;
        ws.onmessage = ({ data }) => {
          if (typeof data !== "string") {
            failures = 0;
            // An empty one only measures the link, and it also needs its answer.
            return emit({ type: "frame", id: ++frames, data: Buffer.from(data as ArrayBuffer).toString("base64") });
          }
          const message = JSON.parse(data) as { type: string } & Record<string, unknown>;
          if (message.type === "hostSetup") setup = { need: message["need"] as "sandbox" | "libraries", command: String(message["command"]) };
          else if (message.type === "unavailable") reason = String(message["message"]);
          else if (PASSED.has(message.type)) {
            failures = 0;
            emit(message as unknown as BrowserPageEvent);
          }
        };
        ws.onclose = ({ code, reason: closed }) => {
          if (left.signal.aborted || socket !== ws) return;
          if (code === GONE) return last({ type: "ended", reason: "closed" });
          if (code === NEEDS_SETUP) return last({ type: "ended", reason: "setup", ...(setup ?? { need: "sandbox", command: "sudo npx t3 browser setup" }) });
          if (code === UNAVAILABLE) return last({ type: "ended", reason: "unavailable", message: reason ?? closed });
          if (++failures >= MAX_FAILURES) return last({ type: "ended", reason: "disconnected" });
          emit({ type: "connecting" });
          timer = setTimeout(connect, Math.min(RETRY_MS * 2 ** (failures - 1), MAX_RETRY_MS));
        };
      }
      connect();

      return {
        async reply(input: BrowserPageInput) {
          if (input.type === "seen") {
            if (input.id >= first) tell({ type: "ack" });
          } else if (input.type === "pause" || input.type === "resume") {
            paused = input.type === "pause";
            tell({ type: input.type });
          } else if (input.type === "frameSize") {
            cap = { width: input.width, height: input.height };
            tell({ type: "frameCap", maxWidth: cap.width, maxHeight: cap.height });
          } else if (!INPUTS.has(input.type)) {
            throw new LocalChatError("invalid", "The input is not valid.");
          } else {
            if (socket?.readyState !== WebSocket.OPEN) throw new LocalChatError("disconnected", "The page takes no input now.");
            tell(input);
          }
        },
        detach,
      };
    },

    async readDownload(chatId, pageId, downloadId) {
      const response = await openFromEngine(connection, query("download", chatId, pageId, { id: downloadId }), { ms: TRANSFER_MS });
      if (Number(response.headers.get("content-length") ?? 0) > MAX_DOWNLOAD) {
        await response.body?.cancel();
        throw new LocalChatError("refused", "The file is too big.", { reason: "too_big" });
      }
      const bytes = Buffer.from(await response.arrayBuffer());
      return { mimeType: response.headers.get("content-type") ?? "application/octet-stream", base64: bytes.toString("base64") };
    },

    async sendFiles({ chatId, pageId, chooserId, attachments }) {
      const form = new FormData();
      for (const { name, mimeType, data } of attachments) form.append("file", new Blob([data as Uint8Array<ArrayBuffer>], { type: mimeType }), name);
      await openFromEngine(connection, query("upload", chatId, pageId, { chooser: chooserId }), { form, ms: TRANSFER_MS });
    },
  };
}
