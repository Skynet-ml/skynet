import { app, type BrowserWindow, desktopCapturer, globalShortcut, ipcMain, type IpcMainInvokeEvent, nativeImage, screen, shell, systemPreferences } from "electron";
import { CaptureTransition } from "./capture-transition";
import { allowedAfterRestart, captureArea, captureWindow, listScreenWindows, watchBothShifts } from "./capture-windows";
import * as windows from "./capture-windows-win32";
import { isWindows } from "./platform";
import { type CaptureShot, type FittedPicture, ScreenCapture, windowNumber } from "./screen-capture";
import { readWindowText } from "./window-text";

const SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture";
const TEXT_SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility";
/** The largest picture, as in T3 Code. */
const MAX_WIDTH = 2_560;
const MAX_HEIGHT = 1_600;
/** The largest image that a chat message takes. */
const MAX_BYTES = 3 * 1024 * 1024;

export interface ScreenCaptureOptions {
  appWindow: () => BrowserWindow | null;
  fromAppPage: (event: IpcMainInvokeEvent) => boolean;
  stateDir: string;
  log: (line: string) => void;
  /** Start the app again. macOS gives the permission only to a new start. */
  restart: () => void;
}

/** Make a picture small enough to send. Null when the bytes are not a picture. */
function fit(png: Buffer): FittedPicture | null {
  let image = nativeImage.createFromBuffer(png);
  if (image.isEmpty()) return null;
  const { width, height } = image.getSize();
  const scale = Math.min(1, MAX_WIDTH / width, MAX_HEIGHT / height);
  if (scale < 1) image = image.resize({ width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)), quality: "best" });
  const small = scale < 1 ? image.toPNG() : png;
  if (small.length <= MAX_BYTES) return { bytes: small, type: "png", ...image.getSize() };
  // A photo or a video frame makes a large PNG, which the chat refuses.
  for (const quality of [90, 75, 50]) {
    const bytes = image.toJPEG(quality);
    if (bytes.length <= MAX_BYTES) return { bytes, type: "jpg", ...image.getSize() };
  }
  return null;
}

/** The picture of one window from Electron, as T3 Code takes it on Windows: there it needs no permission and no other program. */
async function windowPicture(id: number): Promise<Buffer> {
  const sources = await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: MAX_WIDTH, height: MAX_HEIGHT } });
  const source = sources.find((one) => windowNumber(one.id) === id);
  if (!source || source.thumbnail.isEmpty()) throw new Error("the window is gone");
  return source.thumbnail.toPNG();
}

/** A rectangle of the page, or null for any other value. */
function pageRect(raw: unknown): Electron.Rectangle | null {
  const { x, y, width, height } = (typeof raw === "object" && raw !== null ? raw : {}) as Record<string, unknown>;
  const numbers = [x, y, width, height].every((value) => typeof value === "number" && Number.isFinite(value) && Math.abs(value) < 100_000);
  return numbers && (width as number) > 0 && (height as number) > 0 ? ({ x, y, width, height } as Electron.Rectangle) : null;
}

/** Connect the screen capture to macOS or Windows and to the web app in the app window. */
export function setupScreenCapture({ appWindow, fromAppPage, stateDir, log, restart }: ScreenCaptureOptions): void {
  const onWindows = isWindows();
  const granted = () => onWindows || systemPreferences.getMediaAccessStatus("screen") === "granted";
  // Only reads the permission: macOS asks from the settings row, not during a capture.
  const textAllowed = (ask = false) => onWindows || systemPreferences.isTrustedAccessibilityClient(ask);
  const transition = new CaptureTransition();
  const deliver = (shot: CaptureShot) => {
    const win = appWindow();
    if (!win || win.isDestroyed()) return;
    // A lost shortcut is not an answer to a key press, so it does not take the user's screen.
    if (shot.status !== "shortcut-failed") {
      if (win.isMinimized()) win.restore();
      win.show();
      app.focus({ steal: true });
    }
    win.webContents.send("capture:shot", shot);
  };
  const capture = new ScreenCapture({
    stateDir,
    granted,
    allowedAfterRestart,
    listWindows: onWindows ? windows.listScreenWindows : listScreenWindows,
    previews: async () =>
      (await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: 480, height: 300 } })).map(({ id, name, thumbnail }) => ({
        id,
        name,
        preview: thumbnail.isEmpty() ? null : thumbnail.toDataURL(),
      })),
    ownWindow: () => appWindow()?.getMediaSourceId() ?? null,
    captureWindow: onWindows ? windowPicture : captureWindow,
    captureArea,
    readText: async (window, { width, height }) => {
      if (!textAllowed()) return null;
      const place = window.bounds && { bounds: window.bounds, imageSize: { width, height } };
      return onWindows ? windows.readWindowText(window, place) : readWindowText(window.pid, window.title, place);
    },
    show: async ({ bounds }, { bytes, type }, how) => {
      const win = appWindow();
      if (!bounds || !win || win.isDestroyed() || systemPreferences.getAnimationSettings().prefersReducedMotion) return false;
      // Electron places its own windows in scaled pixels.
      return transition.show(onWindows ? screen.screenToDipRect(null, bounds) : bounds, `data:image/${type === "png" ? "png" : "jpeg"};base64,${bytes.toString("base64")}`, how, win.getBounds());
    },
    fit,
    register: (accelerator, run) => globalShortcut.register(accelerator, run),
    unregister: (accelerator) => globalShortcut.unregister(accelerator),
    watchBothShifts: onWindows ? windows.watchBothShifts : watchBothShifts,
    deliver,
    log,
  });

  // Only the local web app in the app window gets an answer; any other page gets an error.
  const handle = (channel: string, run: (raw: unknown) => unknown) => {
    ipcMain.handle(channel, (event, raw: unknown) => {
      if (!fromAppPage(event)) throw new Error("not allowed");
      return run(raw);
    });
  };
  const watched = new WeakSet<Electron.WebContents>();
  let wanted = false;
  handle("capture:state", async () => ({ settings: capture.current(), permission: await capture.permission(), textAllowed: textAllowed(), area: !onWindows }));
  handle("capture:windows", async () => {
    const status = await capture.permission();
    return status === "ready" ? { status, windows: await capture.windows() } : { status };
  });
  handle("capture:take", (raw) => {
    // Windows has no program that lets the user draw an area for another app. T3 Code has no area either.
    if (onWindows && (raw as { kind?: unknown } | null)?.kind === "area") return { status: "failed" };
    return capture.take(raw);
  });
  handle("capture:save", (raw) => capture.save(raw));
  handle("capture:listen", (raw) => {
    wanted = raw === true;
    const win = appWindow();
    const page = win?.webContents;
    // A page that goes away does not say so. The next page asks again.
    if (page && !watched.has(page)) {
      watched.add(page);
      // A quit that keeps the chats at work ends the shortcuts, and the page does not ask again when the window comes back.
      win?.on("show", () => {
        if (wanted) void capture.listen(true);
      });
      page.on("did-start-navigation", (event) => {
        if (!event.isMainFrame || event.isSameDocument) return;
        wanted = false;
        void capture.listen(false);
      });
      page.on("render-process-gone", () => void capture.listen(false));
      page.on("destroyed", () => void capture.listen(false));
    }
    return capture.listen(raw === true);
  });
  handle("capture:open-permission", async () => {
    // macOS lists an app in this setting only after the app asked once.
    if (!granted()) await desktopCapturer.getSources({ types: ["screen"], thumbnailSize: { width: 1, height: 1 } }).catch(() => []);
    await shell.openExternal(SETTINGS_URL);
  });
  handle("capture:open-text-permission", async () => {
    // This call makes macOS list the app there.
    textAllowed(true);
    await shell.openExternal(TEXT_SETTINGS_URL);
  });
  handle("capture:land", async (raw) => {
    const win = appWindow();
    const rect = pageRect(raw);
    if (!rect || !win || win.isDestroyed()) return transition.land(null);
    const content = win.getContentBounds();
    const zoom = win.webContents.getZoomFactor();
    await transition.land({ x: content.x + rect.x * zoom, y: content.y + rect.y * zoom, width: rect.width * zoom, height: rect.height * zoom });
  });
  handle("capture:restart", restart);
  app.on("before-quit", () => {
    transition.end();
    void capture.listen(false);
  });
}
