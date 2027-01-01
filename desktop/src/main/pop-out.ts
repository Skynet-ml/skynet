import type { BrowserWindow, IpcMain, IpcMainInvokeEvent, Rectangle, WebContents } from "electron";

/** The preload reads the chat of its own window from this process argument, so a reload keeps it. */
export const POP_OUT_ARG = "--skynet-pop-out=";

const SIZE = { width: 1080, height: 800 };
const CASCADE = 28;

export interface PopOutOptions {
  ipcMain: Pick<IpcMain, "handle">;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  /** The main app window, or null while it is closed. */
  appWindow: () => BrowserWindow | null;
  /** The address of the web app, or null before it runs. */
  frontendUrl: () => string | null;
  /** The part of the screen that a new window may use. */
  workArea: () => Rectangle;
  /** Make a hidden window with the app's preload and link rules. */
  createWindow: (bounds: Rectangle, arg: string) => BrowserWindow;
  log: (line: string) => void;
}

export interface PopOuts {
  /** The chat of a pop-out page, or null when the page is another window. */
  chatOf: (contents: WebContents) => string | null;
  windows: () => BrowserWindow[];
  closeAll: () => void;
}

/** A chat id goes into an address and a process argument, so only plain ids pass. */
function parseChat(value: unknown): string | null {
  return typeof value === "string" && /^[\w:.-]{1,200}$/.test(value) ? value : null;
}

/** A page of the web app, never an address of another site. */
function parsePath(value: unknown): string | null {
  return typeof value === "string" && value.length <= 2000 && /^\/(?![/\\])/.test(value) ? value : null;
}

/** Give each chat at most one small window of its own, as the pop-out of T3 Code. */
export function setupPopOuts(options: PopOutOptions): PopOuts {
  const { ipcMain, fromAppPage, appWindow, log } = options;
  // The page calls the app during its load, so its window is known here before the user sees it.
  const open = new Map<string, BrowserWindow>();
  const shown = new Set<string>();
  const loading = new Map<string, Promise<boolean>>();
  let opened = 0;

  const windows = () => [...open.values()].filter((w) => !w.isDestroyed());
  const chats = () => [...shown];
  const changed = () => {
    for (const w of [appWindow(), ...windows()]) if (w && !w.isDestroyed()) w.webContents.send("pop-out:changed", chats());
  };
  const front = (w: BrowserWindow) => {
    if (w.isMinimized()) w.restore();
    w.show();
    w.focus();
  };
  const bounds = (): Rectangle => {
    const area = options.workArea();
    const width = Math.min(SIZE.width, area.width);
    const height = Math.min(SIZE.height, area.height);
    const shift = open.size === 0 ? (opened = 0) : ++opened * CASCADE;
    const x = area.x + Math.round((area.width - width) / 2) + shift;
    const y = area.y + Math.round((area.height - height) / 2) + shift;
    return { x: Math.min(x, area.x + area.width - width), y: Math.min(y, area.y + area.height - height), width, height };
  };

  const openChat = async (chat: string): Promise<boolean> => {
    const base = options.frontendUrl();
    if (base === null) return false;
    let w: BrowserWindow | null = null;
    try {
      const made = options.createWindow(bounds(), POP_OUT_ARG + encodeURIComponent(chat));
      w = made;
      open.set(chat, made);
      made.on("closed", () => {
        if (open.get(chat) !== made) return;
        open.delete(chat);
        if (shown.delete(chat)) changed();
      });
      await made.loadURL(new URL(`/chat?chat=${encodeURIComponent(chat)}`, base).href);
      if (made.isDestroyed()) return false;
      shown.add(chat);
      front(made);
      changed();
      return true;
    } catch (err) {
      log(`pop-out did not open: ${err instanceof Error ? err.message : String(err)}`);
      if (w && !w.isDestroyed()) w.destroy();
      return false;
    }
  };

  const showInMain = (path: string): boolean => {
    const main = appWindow();
    if (!main || main.isDestroyed()) return false;
    front(main);
    main.webContents.send("pop-out:go", path);
    return true;
  };

  const on = (channel: string, run: (value: unknown) => unknown) =>
    ipcMain.handle(channel, (event, value: unknown) => (fromAppPage(event) ? run(value) : null));

  on("pop-out:state", chats);
  on("pop-out:open", (value) => {
    const chat = parseChat(value);
    if (chat === null) return false;
    const now = shown.has(chat) ? open.get(chat) : undefined;
    if (now) {
      front(now);
      return true;
    }
    // A second click during the load must not make a second window.
    const started = loading.get(chat) ?? openChat(chat).finally(() => loading.delete(chat));
    loading.set(chat, started);
    return started;
  });
  on("pop-out:close", (value) => open.get(parseChat(value) ?? "")?.close());
  on("pop-out:return", (value) => {
    const chat = parseChat(value);
    if (chat === null) return false;
    open.get(chat)?.close();
    return showInMain(`/chat?chat=${encodeURIComponent(chat)}`);
  });
  on("pop-out:go", (value) => {
    const path = parsePath(value);
    return path !== null && showInMain(path);
  });

  return {
    chatOf: (contents) => [...open].find(([, w]) => !w.isDestroyed() && w.webContents === contents)?.[0] ?? null,
    windows,
    closeAll: () => {
      for (const w of windows()) w.destroy();
    },
  };
}
