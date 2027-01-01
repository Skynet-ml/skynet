/** The picture of the focused window from niri, through its own socket, as T3 Code takes it (MIT, NiriSnapShot.ts). Needs niri 25.11. */
import fs from "node:fs/promises";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import type { LinuxCapture } from "./capture-linux-session";
import { onDesktop, readPng } from "./linux-session";

const ANSWER_MS = 5_000;
const MAX_MESSAGE = 4 * 1024 * 1024;

interface NiriWindow {
  id: number;
  title: string | null;
  app_id: string | null;
  pid: number | null;
  layout: { window_size: [number, number] };
}
type NiriEvent = {
  WindowsChanged?: { windows: NiriWindow[] };
  WindowOpenedOrChanged?: { window: NiriWindow };
  WindowClosed?: { id: number };
  ScreenshotCaptured?: { path: string | null };
};

/** The socket of niri, when the session runs it. */
export function niriSocket(env: NodeJS.ProcessEnv = process.env): string | null {
  return onDesktop("niri", env) && env.NIRI_SOCKET && path.isAbsolute(env.NIRI_SOCKET) ? env.NIRI_SOCKET : null;
}

/** One connection: a line of JSON for each message. */
class NiriConnection {
  private readonly socket: net.Socket;
  private readonly readers = new Set<(message: unknown) => void>();
  private readonly enders = new Set<(error: Error) => void>();
  private ended: Error | null = null;

  constructor(socketPath: string) {
    this.socket = net.createConnection(socketPath);
    this.socket.setEncoding("utf8");
    let pending = "";
    this.socket.on("data", (chunk: string) => {
      pending += chunk;
      if (pending.length > MAX_MESSAGE) return this.close(new Error("niri sent too much"));
      const lines = pending.split("\n");
      pending = lines.pop()!;
      for (const line of lines) {
        let message: unknown;
        try {
          message = JSON.parse(line);
        } catch {
          return this.close(new Error("niri sent no JSON"));
        }
        for (const read of this.readers) read(message);
      }
    });
    this.socket.on("error", (error) => this.close(error));
    this.socket.on("close", () => this.close(new Error("niri closed the connection")));
  }

  /** The first message for which `pick` gives a value. */
  next<T>(pick: (message: unknown) => T | undefined): Promise<T> {
    if (this.ended) return Promise.reject(this.ended);
    return new Promise((resolve, reject) => {
      const done = () => {
        clearTimeout(timer);
        this.readers.delete(read);
        this.enders.delete(fail);
      };
      const fail = (error: Error) => {
        done();
        reject(error);
      };
      const read = (message: unknown) => {
        try {
          const value = pick(message);
          if (value === undefined) return;
          done();
          resolve(value);
        } catch (error) {
          fail(error as Error);
        }
      };
      const timer = setTimeout(() => fail(new Error("niri did not answer in time")), ANSWER_MS);
      this.readers.add(read);
      this.enders.add(fail);
    });
  }

  send(request: unknown): void {
    this.socket.write(`${JSON.stringify(request)}\n`);
  }

  close(error = new Error("the connection to niri is closed")): void {
    if (this.ended) return;
    this.ended = error;
    for (const fail of this.enders) fail(error);
    this.socket.destroy();
  }
}

async function ask(socketPath: string, request: unknown): Promise<Record<string, unknown>> {
  const connection = new NiriConnection(socketPath);
  try {
    const reply = connection.next((message) => message as { Ok?: Record<string, unknown>; Err?: string });
    connection.send(request);
    const { Ok, Err } = await reply;
    if (Err !== undefined || Ok === undefined) throw new Error("niri refused the request");
    return Ok;
  } finally {
    connection.close();
  }
}

/** Version 25.11 is the first that writes a picture to a chosen place and says when it is there. */
export async function niriSupported(socketPath: string): Promise<boolean> {
  const match = /^(?:niri )?(\d+)\.(\d+)/.exec(String((await ask(socketPath, "Version")).Version));
  if (!match) return false;
  const [year, month] = [Number(match[1]), Number(match[2])];
  return year > 25 || (year === 25 && month >= 11);
}

/** Bring the window of this app to the front. It can open only after the call, so this waits for it. */
async function activate(socketPath: string, title: string, signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  const connection = new NiriConnection(socketPath);
  const stop = () => connection.close();
  signal.addEventListener("abort", stop, { once: true });
  const windows = new Map<number, NiriWindow>();
  try {
    const target = connection.next((message) => {
      const event = message as NiriEvent;
      if (event.WindowsChanged) {
        windows.clear();
        for (const window of event.WindowsChanged.windows) windows.set(window.id, window);
      } else if (event.WindowOpenedOrChanged) windows.set(event.WindowOpenedOrChanged.window.id, event.WindowOpenedOrChanged.window);
      else if (event.WindowClosed) windows.delete(event.WindowClosed.id);
      else return undefined;
      // Another program can use the same title, and two windows of this app leave no clear choice.
      const own = [...windows.values()].filter((window) => window.pid === process.pid && window.title === title);
      if (own.length > 1) throw new Error("more than one window of this app has this title");
      return own[0];
    });
    connection.send("EventStream");
    const { id } = await target;
    signal.throwIfAborted();
    await ask(socketPath, { Action: { FocusWindow: { id } } });
  } finally {
    signal.removeEventListener("abort", stop);
    connection.close();
  }
}

const sameWindow = (a: NiriWindow, b: NiriWindow) =>
  a.pid === b.pid && a.title === b.title && a.app_id === b.app_id && a.layout.window_size.every((size, i) => size === b.layout.window_size[i]);

export async function captureNiriWindow(socketPath: string): Promise<LinuxCapture> {
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), "skynet-capture-"));
  const file = path.join(folder, "capture.png");
  const events = new NiriConnection(socketPath);
  try {
    // The first event proves that the events come; the reply to the request does not.
    const ready = events.next((message) => ((message as NiriEvent).WindowsChanged ? true : undefined));
    events.send("EventStream");
    await ready;
    const window = (await ask(socketPath, "FocusedWindow")).FocusedWindow as NiriWindow | null;
    if (!window) throw new Error("no window in front");
    const written = events.next((message) => ((message as NiriEvent).ScreenshotCaptured?.path === file ? true : undefined));
    // niri can refuse the request before this is awaited.
    void written.catch(() => {});
    await ask(socketPath, { Action: { ScreenshotWindow: { id: window.id, write_to_disk: true, show_pointer: false, path: file } } });
    await written;
    const png = await readPng(file);
    const after = ((await ask(socketPath, "Windows")).Windows as NiriWindow[]).find(({ id }) => id === window.id);
    const [width, height] = window.layout.window_size;
    const activation = new AbortController();
    return {
      png,
      // A window that changed keeps its picture, but the text could be of something else.
      ...(after && sameWindow(window, after) && {
        // niri gives the size of a window and not its place on the screen.
        window: { id: 0, pid: window.pid ?? 0, app: window.app_id ?? "Application", title: window.title ?? "", bounds: { x: 0, y: 0, width, height }, placeKnown: false },
      }),
      feedback: {
        animationStarted: false,
        activate: (title) => activate(socketPath, title, activation.signal),
        animateTo: async () => {},
        complete: async () => activation.abort(),
        close: () => activation.abort(),
      },
    };
  } finally {
    events.close();
    await fs.rm(folder, { recursive: true, force: true });
  }
}
