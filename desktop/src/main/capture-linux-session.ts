/**
 * The picture of the window in front on Linux, without the window picker, as T3 Code takes it
 * (MIT, LinuxSnapShot.ts). Each desktop has its own way; a desktop with none opens the picker.
 */
import { randomUUID } from "node:crypto";
import { type Message, Message as BusMessage, MessageFlag, MessageType, NameFlag, RequestNameReply, Variant } from "dbus-next";
import { captureWithHelper, type HelperPaths } from "./capture-linux-helper";
import { captureNiriWindow, niriSocket } from "./capture-linux-niri";
import type { ScreenWindow } from "./capture-windows";
import { BusConnection, onDesktop, readPng } from "./linux-session";

const PORTAL = "org.freedesktop.portal.Desktop";
const PORTAL_PATH = "/org/freedesktop/portal/desktop";
const SCREENSHOT = "org.freedesktop.portal.Screenshot";
const REQUEST = "org.freedesktop.portal.Request";
const BUS = { destination: "org.freedesktop.DBus", path: "/org/freedesktop/DBus", interface: "org.freedesktop.DBus" };
const KWIN = ["org.kde.KWin.ScreenShot2", "/org/kde/KWin/ScreenShot2", "org.kde.KWin.ScreenShot2"] as const;
export const EXTENSION = "org.gnome.Shell.Extensions.SkynetSnapShot";
export const EXTENSION_PATH = "/org/gnome/Shell/Extensions/SkynetSnapShot";
/** The bit for "the window in front" in the targets of the portal. */
const ACTIVE_WINDOW = 8;
/** The desktop can ask the user for permission here. */
const ANSWER_MS = 120_000;
const FEEDBACK_MS = 15_000;

type Bounds = NonNullable<ScreenWindow["bounds"]>;

export interface LinuxWindow extends ScreenWindow {
  bounds: Bounds;
  /** The window without the frame that the desktop draws. */
  clientBounds?: Bounds;
  /** False when the desktop gives only the size of the window, not its place. */
  placeKnown: boolean;
}

/** The effects that the desktop draws: no app can draw over the windows of other apps there. */
export interface LinuxFeedback {
  /** The picture waits over its window. */
  animationStarted: boolean;
  /** Bring the window of this app with this title to the front. */
  activate(title: string): Promise<void>;
  /** Fly to a place in the window of this app, in parts of its width and height. */
  animateTo(frame: Bounds): Promise<void>;
  complete(): Promise<void>;
  close(): void;
}

export interface LinuxCapture {
  png: Buffer;
  window?: LinuxWindow;
  feedback?: LinuxFeedback;
}

export interface Effects {
  flash: boolean;
  animate: boolean;
}

export type LinuxBackend = "portal" | "gnome" | "kde" | "picker";

const isCount = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 0;

function isBounds(raw: unknown): raw is Bounds {
  const { x, y, width, height } = (raw ?? {}) as Bounds;
  return [x, y, width, height].every(Number.isInteger) && width > 0 && height > 0;
}

/** The window as a compositor describes it. Throws for any other value. */
export function linuxWindow(raw: unknown, placeKnown = true): LinuxWindow {
  const { title, appName, processId, bounds, clientBounds } = (raw ?? {}) as Record<string, unknown>;
  if (typeof title !== "string" || typeof appName !== "string" || !isCount(processId) || !isBounds(bounds)) throw new Error("the desktop described no window");
  return { id: 0, pid: processId, app: appName, title, bounds, placeKnown, ...(isBounds(clientBounds) && { clientBounds }) };
}

/** What the desktop can do. "picker" means that it has no way, not that it refused. */
export async function linuxBackend(connection: BusConnection, appId: string): Promise<{ backend: LinuxBackend; version: number }> {
  if (onDesktop("kde")) {
    const version = Number((await connection.properties(...KWIN))?.Version ?? 0);
    if (version >= 2) return { backend: "kde", version };
  }
  if (!process.env.FLATPAK_ID && !process.env.SNAP) {
    // The portal then knows which app asks. It needs the .desktop entry, which an AppImage does not install, so a refusal is no reason to stop.
    await connection
      .call({ destination: PORTAL, path: PORTAL_PATH, interface: "org.freedesktop.host.portal.Registry", member: "Register", signature: "sa{sv}", body: [appId, {}] })
      .catch(() => {});
  }
  const portal = await connection.properties(PORTAL, PORTAL_PATH, SCREENSHOT);
  if (portal && Number(portal.version) >= 3 && (Number(portal.AvailableTargets ?? 0) & ACTIVE_WINDOW) !== 0) return { backend: "portal", version: 0 };
  if (!onDesktop("gnome")) return { backend: "picker", version: 0 };
  const version = Number((await connection.properties(EXTENSION, EXTENSION_PATH, EXTENSION))?.Version ?? 0);
  return version === 1 || version === 2 ? { backend: "gnome", version } : { backend: "picker", version: 0 };
}

/** Ask the portal for the window in front. It does not say which window that is. */
async function capturePortal(connection: BusConnection): Promise<LinuxCapture> {
  const sender = String((await connection.call({ ...BUS, member: "GetNameOwner", signature: "s", body: [PORTAL] }))[0]);
  const token = `skynet_${randomUUID().replaceAll("-", "")}`;
  const requests = `${PORTAL_PATH}/request/${connection.name.slice(1).replaceAll(".", "_")}/`;
  let handle = requests + token;
  let answered = false;
  // The answer can come before the call returns.
  const early = new Map<string, unknown[]>();
  let deliver: ((body: unknown[]) => void) | undefined;
  const listener = (message: Message) => {
    if (message.type !== MessageType.SIGNAL || message.sender !== sender || message.interface !== REQUEST || message.member !== "Response" || !message.path.startsWith(requests)) return;
    if (deliver && message.path === handle) deliver(message.body);
    else if (early.size < 8) early.set(message.path, message.body);
  };
  connection.bus.on("message", listener);
  try {
    const rule = `type='signal',sender='${sender}',interface='${REQUEST}',member='Response',path_namespace='${requests.slice(0, -1)}'`;
    await connection.call({ ...BUS, member: "AddMatch", signature: "s", body: [rule] });
    const options = { handle_token: new Variant("s", token), interactive: new Variant("b", false), modal: new Variant("b", false), target: new Variant("u", ACTIVE_WINDOW) };
    handle = String((await connection.call({ destination: sender, path: PORTAL_PATH, interface: SCREENSHOT, member: "Screenshot", signature: "sa{sv}", body: ["", options] }))[0]);
    if (!handle.startsWith(requests)) throw new Error("the desktop answered another request");
    const [status, results] = await connection.wait(
      new Promise<unknown[]>((resolve) => {
        deliver = resolve;
        const body = early.get(handle);
        if (body) resolve(body);
      }),
      ANSWER_MS,
    );
    answered = true;
    if (status !== 0) throw new Error("the desktop did not allow the picture");
    return { png: await readPng(String((results as { uri?: { value: unknown } }).uri?.value)) };
  } finally {
    connection.bus.removeListener("message", listener);
    if (!answered && !connection.closed) {
      connection.bus.send(new BusMessage({ destination: sender, path: handle, interface: REQUEST, member: "Close", flags: MessageFlag.NO_REPLY_EXPECTED }));
    }
  }
}

/** Ask the extension of Skynet in GNOME. It answers only to the owner of the name of this app. */
async function captureExtension(connection: BusConnection, appId: string, version: number, effects: Effects): Promise<LinuxCapture> {
  const owner = await connection.wait(connection.bus.requestName(`${appId}.SnapShot`, NameFlag.DO_NOT_QUEUE));
  if (owner !== RequestNameReply.PRIMARY_OWNER) throw new Error("another Skynet takes a picture now");
  const ask = (member: string, signature = "", body: unknown[] = []) =>
    connection.call({ destination: EXTENSION, path: EXTENSION_PATH, interface: EXTENSION, member, ...(signature && { signature, body }) });
  const withEffects = version === 2;
  const [png, described, started] = withEffects ? await ask("CaptureWithFeedback", "bb", [effects.flash, effects.animate]) : await ask("Capture");
  if (!(png instanceof Uint8Array)) throw new Error("the extension gave no picture");
  const capture = { png: Buffer.from(png), window: linuxWindow(JSON.parse(String(described))) };
  if (!withEffects) return capture;
  // The extension ends the effects when this connection closes, so it stays open until the picture landed.
  const limit = setTimeout(() => connection.close(), FEEDBACK_MS);
  const close = () => {
    clearTimeout(limit);
    connection.close();
  };
  let flight: Promise<void> | undefined;
  const say = async (member: string, signature: string, body: unknown[]) => {
    if (!connection.closed) await ask(member, signature, body);
  };
  return {
    ...capture,
    feedback: {
      animationStarted: started === true,
      activate: (title) => say("Activate", "s", [title]),
      animateTo: ({ x, y, width, height }) => (flight ??= say("Animate", "dddd", [x, y, width, height])),
      complete: async () => {
        await flight?.catch(() => {});
        close();
      },
      close,
    },
  };
}

/**
 * Take the window in front without the picker. Null when this desktop has no
 * way to do it; only then can the picker open. A refusal or a failure throws.
 */
export async function captureLinuxWindow(appId: string, effects: Effects, helpers: HelperPaths): Promise<LinuxCapture | null> {
  if (onDesktop("hyprland")) return captureWithHelper("hyprland", helpers, effects);
  const niri = niriSocket();
  if (niri) return captureNiriWindow(niri);
  const connection = new BusConnection();
  let kept = false;
  try {
    const { backend, version } = await linuxBackend(connection, appId);
    if (backend === "picker") return null;
    if (backend === "kde") return await captureWithHelper("kde", helpers, effects);
    if (backend === "portal") return await capturePortal(connection);
    const capture = await captureExtension(connection, appId, version, effects);
    kept = Boolean(capture.feedback);
    return capture;
  } finally {
    if (!kept) connection.close();
  }
}
