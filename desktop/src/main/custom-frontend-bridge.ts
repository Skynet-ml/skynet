import type { IpcMain, IpcMainEvent, WebContents } from "electron";

/**
 * The way from the user's own interface to the chats and the engine.
 *
 * The page sends its requests to the main process, which passes them to the
 * app's hidden page. That page has the sign-in and calls the local engine. So
 * the custom page gets the answers, and never a token, a cookie or an address.
 */

/** `act` sends an input to an open session. `stop` ends a stream. */
const OPS = new Set(["call", "watch", "session", "turn", "fork", "act", "stop"]);
const STREAMS = new Set(["watch", "session"]);
const LOST = { code: "disconnected", message: "The app's page is not there.", reason: null };

interface Ask {
  /** The number that the custom page gave the request. */
  page: number;
  op: string;
  args: unknown[];
  sent: boolean;
}

export interface InterfaceBridgeOptions {
  ipcMain: Pick<IpcMain, "on">;
  fromAppPage: (event: IpcMainEvent) => boolean;
  /** Tells if the event comes from the trusted page, in its own window. */
  fromGuest: (event: IpcMainEvent) => boolean;
  appContents: () => WebContents | null;
  guestContents: () => WebContents | null;
  restore: () => void;
}

/**
 * Register the requests of the custom page and the answers of the app's page.
 *
 * Returns:
 *   A function that ends all requests. Call it when the custom page goes or loads again.
 */
export function setupInterfaceBridge(options: InterfaceBridgeOptions): () => void {
  const { ipcMain, fromAppPage, fromGuest, appContents, guestContents, restore } = options;
  const asks = new Map<number, Ask>();
  // One count for all pages, so a late answer for an earlier page finds nothing.
  let last = 0;
  let ready = false;

  const toApp = (id: number, op: string, args: unknown[]) => {
    const app = appContents();
    if (app && !app.isDestroyed()) app.send("interface:ask", { id, op, args });
  };
  const toGuest = (ask: Ask, type: string, value: unknown) => {
    const guest = guestContents();
    if (guest && !guest.isDestroyed()) guest.send("interface-page:answer", { id: ask.page, type, value });
  };
  const idOf = (page: unknown) => [...asks].find(([, ask]) => ask.page === page)?.[0];
  /** An `act` names its session by the number of the custom page; the app's page knows the count of this file. */
  const pass = (id: number, ask: Ask) => {
    ask.sent = true;
    if (ask.op !== "act") return toApp(id, ask.op, ask.args);
    const session = idOf(ask.args[0]);
    if (session !== undefined) return toApp(id, "act", [session, ...ask.args.slice(1)]);
    asks.delete(id);
    toGuest(ask, "error", { code: "not_found", message: "The session ended.", reason: null });
  };

  ipcMain.on("interface-page:ask", (event, raw: unknown) => {
    if (!fromGuest(event)) return;
    const { id: page, op, args } = (raw ?? {}) as Partial<{ id: unknown; op: unknown; args: unknown }>;
    if (!Number.isSafeInteger(page) || typeof op !== "string" || !OPS.has(op) || !Array.isArray(args)) return;
    if (op === "stop") {
      const id = idOf(args[0]);
      if (id === undefined) return;
      if (asks.get(id)!.sent) toApp(id, "stop", []);
      asks.delete(id);
      return;
    }
    if (idOf(page) !== undefined) return;
    const id = ++last;
    const ask: Ask = { page: page as number, op, args, sent: false };
    asks.set(id, ask);
    if (ready) pass(id, ask);
  });
  ipcMain.on("interface-page:restore", (event) => {
    if (fromGuest(event)) restore();
  });

  ipcMain.on("interface:relay", (event, on: unknown) => {
    if (!fromAppPage(event) || event.sender !== appContents()) return;
    ready = on === true;
    if (!ready) return;
    // The app's page loaded again. A watch opens again; it is not known if a sent call ran, so it is not sent twice.
    for (const [id, ask] of [...asks]) {
      if (!ask.sent || ask.op === "watch") pass(id, ask);
      else {
        asks.delete(id);
        toGuest(ask, ask.op === "session" ? "end" : "error", LOST);
      }
    }
  });
  ipcMain.on("interface:answer", (event, raw: unknown) => {
    if (!fromAppPage(event) || event.sender !== appContents()) return;
    const { id, type, value } = (raw ?? {}) as Partial<{ id: number; type: string; value: unknown }>;
    const ask = asks.get(id ?? 0);
    if (!ask || typeof type !== "string") return;
    if (!STREAMS.has(ask.op) || type === "end") asks.delete(id!);
    toGuest(ask, type, value);
  });

  return () => {
    for (const [id, ask] of asks) if (ask.sent) toApp(id, "stop", []);
    asks.clear();
  };
}
