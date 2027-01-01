import os from "node:os";
import { app, type BrowserWindow, desktopCapturer, dialog, globalShortcut, ipcMain, type IpcMainInvokeEvent, nativeImage, screen, shell, systemPreferences } from "electron";
import { captureLinuxWindow, type LinuxCapture, type LinuxWindow } from "./capture-linux-session";
import type { HelperPaths } from "./capture-linux-helper";
import { captureSetup } from "./capture-linux-setup";
import { CaptureConfigError } from "./capture-config-error";
import { LinuxShortcut } from "./capture-shortcut-linux";
import { CaptureTransition } from "./capture-transition";
import { allowedAfterRestart, captureArea, captureWindow, listScreenWindows, watchBothShifts } from "./capture-windows";
import * as linux from "./capture-windows-linux";
import * as windows from "./capture-windows-win32";
import { readLinuxWindowText } from "./linux-window-text";
import { isLinux, isWindows } from "./platform";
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
  /** The name of this app for the desktop of Linux, and the folders of its capture helpers. */
  linuxApp: HelperPaths & { id: string };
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

/** The picture of one window from Electron: on Windows it needs no permission and no other program. T3 Code takes the area of the window from the screen. */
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

/** Connect the screen capture to the system and to the web app in the app window. */
export function setupScreenCapture({ appWindow, fromAppPage, stateDir, log, restart, linuxApp }: ScreenCaptureOptions): void {
  const onWindows = isWindows();
  const picker = isLinux() ? new linux.PortalPicker() : null;
  // Only macOS has a permission for the app. On Wayland the user answers the desktop at each capture.
  const noPermission = onWindows || picker !== null;
  const granted = () => noPermission || systemPreferences.getMediaAccessStatus("screen") === "granted";
  // Only reads the permission: macOS asks from the settings row, not during a capture.
  const textAllowed = (ask = false) => noPermission || systemPreferences.isTrustedAccessibilityClient(ask);
  const transition = new CaptureTransition();
  const calm = () => systemPreferences.getAnimationSettings().prefersReducedMotion;
  /** The last picture of a Linux desktop, which draws the effects itself. */
  let taken: LinuxCapture | null = null;
  let activated: Promise<unknown> = Promise.resolve();
  const endEffects = () => {
    taken?.feedback?.close();
    taken = null;
  };
  const captureFront = async ({ flash, fly }: { flash: boolean; fly: boolean }) => {
    endEffects();
    taken = await captureLinuxWindow(linuxApp.id, { flash, animate: fly && !calm() }, linuxApp);
    if (taken) return taken;
    const png = await picker!.captureFront();
    return png && { png };
  };
  const deliver = (shot: CaptureShot) => {
    const win = appWindow();
    if (!win || win.isDestroyed()) return endEffects();
    // A lost shortcut is not an answer to a key press, so it does not take the user's screen.
    if (shot.status !== "shortcut-failed") {
      if (win.isMinimized()) win.restore();
      win.show();
      app.focus({ steal: true });
    }
    const feedback = taken?.feedback;
    if (feedback && shot.status === "taken") {
      // Wayland lets no app come to the front by itself, so the desktop does it.
      activated = feedback.activate(win.getTitle()).catch(() => {});
      if (!shot.flies) void activated.then(() => feedback.complete()).catch(() => {});
    } else endEffects();
    win.webContents.send("capture:shot", shot);
  };
  const shortcut = picker && new LinuxShortcut(linuxApp.id, os.homedir(), () => {
    const win = appWindow();
    if (win && !win.isDestroyed()) win.webContents.send("capture:shortcut-changed");
  }, log);
  /** The config file that the user chose last. The dialog opens there. */
  let lastConfigFile: string | undefined;
  const capture = new ScreenCapture({
    stateDir,
    granted,
    allowedAfterRestart,
    listWindows: picker ? linux.listScreenWindows : onWindows ? windows.listScreenWindows : listScreenWindows,
    previews: async () =>
      picker ? picker.previews() :
      (await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: 480, height: 300 } })).map(({ id, name, thumbnail }) => ({
        id,
        name,
        preview: thumbnail.isEmpty() ? null : thumbnail.toDataURL(),
      })),
    // The desktop gives each picture a number of its own, which can be the same as the number of this window.
    ownWindow: () => (picker ? null : (appWindow()?.getMediaSourceId() ?? null)),
    captureWindow: picker ? (id) => picker.captureWindow(id) : onWindows ? windowPicture : captureWindow,
    // The keys that T3 Code binds on the desktops that do not take two Shift keys.
    ...(picker && { captureFront, defaultShortcut: "Control+Shift+Digit2" }),
    ...(shortcut && { holdForDesktop: (keys: string, run: () => void) => shortcut.hold(keys, run) }),
    captureArea,
    readText: async (window, { width, height }) => {
      if (!textAllowed()) return null;
      const place = window.bounds && { bounds: window.bounds, imageSize: { width, height } };
      if (picker) return place ? readLinuxWindowText(window as LinuxWindow, place) : null;
      return onWindows ? windows.readWindowText(window, place) : readWindowText(window.pid, window.title, place);
    },
    show: async ({ bounds }, { bytes, type }, how) => {
      if (picker) return taken?.feedback?.animationStarted ?? false;
      const win = appWindow();
      if (!bounds || !win || win.isDestroyed() || calm()) return false;
      // Electron places its own windows in scaled pixels.
      return transition.show(onWindows ? screen.screenToDipRect(null, bounds) : bounds, `data:image/${type === "png" ? "png" : "jpeg"};base64,${bytes.toString("base64")}`, how, win.getBounds());
    },
    fit,
    register: (accelerator, run) => globalShortcut.register(accelerator, run),
    unregister: (accelerator) => globalShortcut.unregister(accelerator),
    watchBothShifts: picker ? linux.watchBothShifts : onWindows ? windows.watchBothShifts : watchBothShifts,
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
  handle("capture:state", async () => ({ settings: capture.current(), permission: await capture.permission(), textAllowed: textAllowed(), area: !noPermission }));
  handle("capture:setup", (raw) => (picker ? captureSetup(linuxApp.id, linuxApp, raw) : null));
  handle("capture:shortcut", () => shortcut?.view() ?? null);
  handle("capture:shortcut-retry", () => shortcut?.retry());
  /** The page has a text for each problem of the config. Any other error stays an error. */
  const configAnswer = async <T>(run: () => Promise<T>) => {
    try {
      return await run();
    } catch (error) {
      if (!(error instanceof CaptureConfigError)) {
        log(`the config of the desktop: ${(error as NodeJS.ErrnoException).code ?? "an error"}`);
        return { error: "failed" };
      }
      return { error: error.problem, keys: error.keys, file: error.file };
    }
  };
  handle("capture:shortcut-preview", (raw) => shortcut && configAnswer(async () => {
    const { operation, shortcut: keys, choose } = (typeof raw === "object" && raw !== null ? raw : {}) as Record<string, unknown>;
    if ((operation !== "install" && operation !== "remove") || !["undefined", "string"].includes(typeof keys)) throw new CaptureConfigError("invalid");
    // The page never names a file: only the user chooses one, in the dialog of the system.
    let configFile: string | undefined;
    if (choose === true) {
      const options: Electron.OpenDialogOptions = { properties: ["openFile", "showHiddenFiles"], defaultPath: lastConfigFile ?? (await shortcut.view()).path };
      const win = appWindow();
      const { filePaths } = await (win ? dialog.showOpenDialog(win, options) : dialog.showOpenDialog(options));
      if (!filePaths[0]) return null;
      configFile = lastConfigFile = filePaths[0];
    }
    return shortcut.preview({ operation, ...(typeof keys === "string" && { shortcut: keys }) }, configFile);
  }));
  handle("capture:shortcut-apply", (raw) => shortcut && configAnswer(() => shortcut.apply(raw)));
  handle("capture:windows", async () => {
    const status = await capture.permission();
    return status === "ready" ? { status, windows: await capture.windows() } : { status };
  });
  handle("capture:take", (raw) => {
    // Windows and Wayland have no program that lets the user draw an area for another app. T3 Code has no area either.
    if (noPermission && (raw as { kind?: unknown } | null)?.kind === "area") return { status: "failed" };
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
    const feedback = taken?.feedback;
    if (feedback) {
      await activated;
      if (rect && win && !win.isDestroyed()) {
        const { width, height } = win.getContentBounds();
        const zoom = win.webContents.getZoomFactor();
        await feedback.animateTo({ x: (rect.x * zoom) / width, y: (rect.y * zoom) / height, width: (rect.width * zoom) / width, height: (rect.height * zoom) / height }).catch(() => {});
      }
      return feedback.complete();
    }
    if (!rect || !win || win.isDestroyed()) return transition.land(null);
    const content = win.getContentBounds();
    const zoom = win.webContents.getZoomFactor();
    await transition.land({ x: content.x + rect.x * zoom, y: content.y + rect.y * zoom, width: rect.width * zoom, height: rect.height * zoom });
  });
  handle("capture:restart", restart);
  app.on("before-quit", () => {
    transition.end();
    endEffects();
    void capture.listen(false);
  });
}
