import { app, type BrowserWindow, desktopCapturer, globalShortcut, ipcMain, type IpcMainInvokeEvent, nativeImage, shell, systemPreferences } from "electron";
import { allowedAfterRestart, captureArea, captureWindow, listScreenWindows, watchBothShifts } from "./capture-windows";
import { type CaptureShot, type FittedPicture, ScreenCapture } from "./screen-capture";

const SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture";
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
}

/** Make a picture small enough to send. Null when the bytes are not a picture. */
function fit(png: Buffer): FittedPicture | null {
  let image = nativeImage.createFromBuffer(png);
  if (image.isEmpty()) return null;
  const { width, height } = image.getSize();
  const scale = Math.min(1, MAX_WIDTH / width, MAX_HEIGHT / height);
  if (scale < 1) image = image.resize({ width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)), quality: "best" });
  const small = scale < 1 ? image.toPNG() : png;
  if (small.length <= MAX_BYTES) return { bytes: small, type: "png" };
  // A photo or a video frame makes a large PNG, which the chat refuses.
  for (const quality of [90, 75, 50]) {
    const bytes = image.toJPEG(quality);
    if (bytes.length <= MAX_BYTES) return { bytes, type: "jpg" };
  }
  return null;
}

/** Connect the screen capture to macOS and to the web app in the app window. */
export function setupScreenCapture({ appWindow, fromAppPage, stateDir, log }: ScreenCaptureOptions): void {
  const granted = () => systemPreferences.getMediaAccessStatus("screen") === "granted";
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
    listWindows: listScreenWindows,
    previews: async () =>
      (await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: 480, height: 300 } })).map(({ id, name, thumbnail }) => ({
        id,
        name,
        preview: thumbnail.isEmpty() ? null : thumbnail.toDataURL(),
      })),
    ownWindow: () => appWindow()?.getMediaSourceId() ?? null,
    captureWindow,
    captureArea,
    fit,
    register: (accelerator, run) => globalShortcut.register(accelerator, run),
    unregister: (accelerator) => globalShortcut.unregister(accelerator),
    watchBothShifts,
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
  handle("capture:state", async () => ({ settings: capture.current(), permission: await capture.permission() }));
  handle("capture:windows", async () => {
    const status = await capture.permission();
    return status === "ready" ? { status, windows: await capture.windows() } : { status };
  });
  handle("capture:take", (raw) => capture.take(raw));
  handle("capture:save", (raw) => capture.save(raw));
  handle("capture:listen", (raw) => {
    const page = appWindow()?.webContents;
    // A page that goes away does not say so. The next page asks again.
    if (page && !watched.has(page)) {
      watched.add(page);
      page.on("did-start-navigation", (event) => {
        if (event.isMainFrame && !event.isSameDocument) void capture.listen(false);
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
  handle("capture:restart", () => {
    app.relaunch();
    app.quit();
  });
  app.on("before-quit", () => void capture.listen(false));
}
