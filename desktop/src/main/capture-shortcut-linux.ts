/**
 * The capture shortcut on Wayland, as T3 Code does it (MIT, PortalCaptureShortcut.ts and
 * NiriCaptureShortcut.ts). No app can take keys there. Most desktops ask the user through the
 * portal. niri and Hyprland hold the keys in their own config, which calls this app.
 */
import { createHash, randomUUID } from "node:crypto";
import { Message, MessageFlag, MessageType, NameFlag, RequestNameReply, sessionBus, Variant } from "dbus-next";
import { HYPRLAND_ACTION, NIRI_INTERFACE, NIRI_PATH } from "./capture-config-edit";
import { CaptureConfigError } from "./capture-config-error";
import { niriSocket, niriSupported } from "./capture-linux-niri";
import { captureConfigPlace, CaptureShortcutConfig, type ConfigDesktop, type ConfigPreview, type ConfigRequest } from "./capture-shortcut-config";
import { BusConnection, notThere, onDesktop } from "./linux-session";

const PORTAL = "org.freedesktop.portal.Desktop";
const PORTAL_PATH = "/org/freedesktop/portal/desktop";
const SHORTCUTS = "org.freedesktop.portal.GlobalShortcuts";
const REQUEST = "org.freedesktop.portal.Request";
const SESSION = "org.freedesktop.portal.Session";
const BUS = "org.freedesktop.DBus";
const ON_BUS = { destination: BUS, path: "/org/freedesktop/DBus", interface: BUS };
const DESCRIPTION = "Capture a window";
const ANSWER_MS = 5_000;
/** The desktop asks the user here. */
const APPROVAL_MS = 120_000;

const TRIGGER_MODIFIERS: Record<string, string> = { Control: "CTRL", Alt: "ALT", Shift: "SHIFT", Meta: "LOGO" };
/** The names of XKB for the key codes of a shortcut. */
const KEYSYMS: Record<string, string> = {
  Minus: "minus", Equal: "equal", BracketLeft: "bracketleft", BracketRight: "bracketright", Backslash: "backslash", Semicolon: "semicolon", Quote: "apostrophe",
  Comma: "comma", Period: "period", Slash: "slash", Backquote: "grave", Space: "space", Enter: "Return", Backspace: "BackSpace",
  Delete: "Delete", Home: "Home", End: "End", PageUp: "Page_Up", PageDown: "Page_Down",
  ArrowUp: "Up", ArrowDown: "Down", ArrowLeft: "Left", ArrowRight: "Right",
};

export type ShortcutStatus =
  | "off"
  /** The desktop can ask the user now. */
  | "waiting"
  | "connecting"
  | "reconnecting"
  /** The desktop holds the keys for this app. */
  | "ready"
  /** The desktop can call this app. Only its config says with which keys. */
  | "managed"
  | "denied"
  | "unassigned"
  /** The desktop ended the shortcut. */
  | "closed"
  | "failed"
  | "niri-old";

export interface ShortcutState {
  status: ShortcutStatus;
  /** The keys as the desktop writes them: it can give other keys than the ones asked for. */
  label?: string;
  canRetry: boolean;
}

/** What the settings show about the shortcut. `path` and `binding` are for the desktops with a config file. */
export interface LinuxShortcutView extends ShortcutState {
  desktop: "portal" | ConfigDesktop;
  path?: string;
  binding?: string;
}

/** The shortcut in the form of the XDG specification, such as "CTRL+SHIFT+2". */
export function portalTrigger(shortcut: string): string {
  const keys = shortcut.split("+");
  const code = keys.pop()!;
  return [...keys.map((key) => TRIGGER_MODIFIERS[key]), KEYSYMS[code] ?? code.replace(/^(?:Key|Digit)/, "").toLowerCase().replace(/^f(?=\d)/, "F")].join("+");
}

type Shortcuts = Array<[string, { trigger_description?: Variant }]>;

function shortcutsOf(raw: unknown): Shortcuts {
  const ok = Array.isArray(raw) && raw.every((one) => Array.isArray(one) && typeof one[0] === "string" && typeof one[1] === "object" && one[1] !== null && ["undefined", "string"].includes(typeof one[1].trigger_description?.value));
  if (!ok) throw new Error("the desktop sent no list of shortcuts");
  return raw as Shortcuts;
}

/** One session with the shortcut portal. */
export class PortalShortcut {
  state: ShortcutState;
  /** Resolves after the first answer of the desktop, also when that is a refusal. */
  readonly ready: Promise<void>;
  private readonly connection: BusConnection;
  private round = 0;
  private owner = "";
  private requests = "";
  private session = "";
  private id = "";
  private version = 0;
  private pending: { path: string; resolve: (body: unknown[]) => void } | undefined;
  /** The answer can come before the call returns. */
  private readonly early = new Map<string, unknown[]>();
  private stopped!: Promise<never>;
  private stop!: (reason: Error) => void;

  constructor(
    private readonly appId: string,
    private readonly trigger: string,
    private readonly press: () => void,
    private readonly changed: () => void,
    private readonly log: (line: string) => void,
    private readonly hyprland = false,
  ) {
    this.state = { status: hyprland ? "connecting" : "waiting", canRetry: false };
    this.resetStop();
    this.connection = new BusConnection();
    this.connection.bus.on("error", this.failed);
    this.connection.bus.on("message", this.message);
    this.ready = this.connect(true);
  }

  close = (): void => {
    if (this.connection.closed) return;
    this.stop(new Error("the shortcut is closed"));
    if (this.pending) this.closeObject(this.pending.path, REQUEST);
    if (this.session) this.closeObject(this.session, SESSION);
    this.connection.bus.removeListener("message", this.message);
    this.connection.close();
  };

  get hasSession(): boolean {
    return !this.connection.closed && Boolean(this.session);
  }

  /** Open the shortcut permissions of the desktop. */
  async configure(): Promise<void> {
    await this.call({ destination: this.owner, path: PORTAL_PATH, interface: SHORTCUTS, member: "ConfigureShortcuts", signature: "osa{sv}", body: [this.session, "", {}] });
  }

  private resetStop(): void {
    this.stopped = new Promise((_, reject) => (this.stop = reject));
    void this.stopped.catch(() => {});
  }

  private connect(first = false): Promise<void> {
    const round = ++this.round;
    return this.start(first).catch((error: Error) => {
      if (round === this.round) this.failed(error);
    });
  }

  private update(status: ShortcutStatus, label?: string): void {
    if (this.connection.closed) return;
    // Version 1 of the portal has no permissions dialog to open.
    this.state = { status, ...(label && { label }), canRetry: !this.hyprland && (!this.hasSession || this.version >= 2) };
    this.changed();
  }

  private end(status: ShortcutStatus): void {
    this.state = { status, canRetry: !this.hyprland };
    this.close();
    this.changed();
  }

  private failed = (error: Error): void => {
    if (this.connection.closed) return;
    this.log(`the capture shortcut failed: ${error.message}`);
    this.end("failed");
  };

  private portalGone(): void {
    this.stop(new Error("the shortcut portal started again"));
    this.resetStop();
    this.owner = "";
    this.session = "";
    this.pending = undefined;
    this.early.clear();
    this.update("reconnecting");
    // Register goes to the well-known name, so the bus starts a portal that does not run.
    void this.connect();
  }

  private call(message: ConstructorParameters<typeof Message>[0]): Promise<unknown[]> {
    return Promise.race([this.connection.call(message), this.stopped]);
  }

  private closeObject(path: string, iface: string): void {
    this.connection.bus.send(new Message({ destination: this.owner, path, interface: iface, member: "Close", flags: MessageFlag.NO_REPLY_EXPECTED }));
  }

  private message = (message: Message): void => {
    if (this.connection.closed || message.type !== MessageType.SIGNAL) return;
    const { sender, interface: iface, member, path, body } = message;
    if (sender === BUS && iface === BUS && member === "NameOwnerChanged" && body[0] === PORTAL) {
      if (this.owner && body[1] === this.owner) this.portalGone();
      return;
    }
    // Another program can send the same signals.
    if (!this.owner || sender !== this.owner) return;
    if (iface === REQUEST && member === "Response" && path.startsWith(this.requests)) {
      if (path === this.pending?.path) this.pending.resolve(body);
      else if (this.early.size < 8) this.early.set(path, body);
      return;
    }
    if (this.session && path === this.session && iface === SESSION && member === "Closed") return this.end("closed");
    if (!this.session || path !== PORTAL_PATH || iface !== SHORTCUTS || body[0] !== this.session) return;
    if (member === "Activated" && message.signature === "osta{sv}" && body[1] === this.id && (this.state.status === "ready" || this.state.status === "managed")) this.press();
    if (member === "ShortcutsChanged") {
      try {
        this.bound(shortcutsOf(body[1]));
      } catch (error) {
        this.failed(error as Error);
      }
    }
  };

  /** Send a request, and wait for the answer of the user. Null when the user refuses the keys. */
  private async request(member: "CreateSession" | "BindShortcuts", signature: string, body: unknown[], options: Record<string, Variant> = {}): Promise<Record<string, Variant> | null> {
    const token = `skynet_${randomUUID().replaceAll("-", "")}`;
    let resolve!: (body: unknown[]) => void;
    const response = new Promise<unknown[]>((done) => (resolve = done));
    const pending = { path: this.requests + token, resolve };
    this.pending = pending;
    this.early.clear();
    let answered = false;
    try {
      const [handle] = await this.call({ destination: this.owner, path: PORTAL_PATH, interface: SHORTCUTS, member, signature: `${signature}a{sv}`, body: [...body, { ...options, handle_token: new Variant("s", token) }] });
      if (typeof handle !== "string" || !handle.startsWith(this.requests)) throw new Error("the desktop answered another request");
      pending.path = handle;
      const before = this.early.get(handle);
      if (before) resolve(before);
      const [status, results] = await Promise.race([this.connection.wait(response, member === "BindShortcuts" ? APPROVAL_MS : ANSWER_MS), this.stopped]);
      answered = true;
      if (status === 0) return results as Record<string, Variant>;
      if (member === "CreateSession") throw new Error("the desktop made no session for shortcuts");
      this.update("denied");
      return null;
    } finally {
      if (this.pending === pending) {
        if (!answered && !this.connection.closed) this.closeObject(pending.path, REQUEST);
        this.pending = undefined;
        this.early.clear();
      }
    }
  }

  private bound(shortcuts: Shortcuts): void {
    const own = shortcuts.find(([id]) => id === this.id);
    if (this.hyprland) return this.update(own ? "managed" : "failed");
    const label = own && String(own[1].trigger_description?.value ?? "").trim();
    this.update(label ? "ready" : "unassigned", label);
  }

  private async start(first: boolean): Promise<void> {
    if (!process.env.FLATPAK_ID && !process.env.SNAP) {
      await this.call({ destination: PORTAL, path: PORTAL_PATH, interface: "org.freedesktop.host.portal.Registry", member: "Register", signature: "sa{sv}", body: [this.appId, {}] }).catch((error: unknown) => {
        // Old portals have no registry. A refusal is an answer.
        if (!notThere(error)) throw error;
      });
    }
    const [owner] = await this.call({ ...ON_BUS, member: "GetNameOwner", signature: "s", body: [PORTAL] });
    this.owner = String(owner);
    this.requests = `${PORTAL_PATH}/request/${this.connection.name.slice(1).replaceAll(".", "_")}/`;
    const [version] = await this.call({ destination: this.owner, path: PORTAL_PATH, interface: `${BUS}.Properties`, member: "Get", signature: "ss", body: [SHORTCUTS, "version"] });
    this.version = Number((version as Variant).value);
    const rules = [`type='signal',sender='${this.owner}',path_namespace='${PORTAL_PATH}'`];
    if (first) rules.push(`type='signal',sender='${BUS}',interface='${BUS}',member='NameOwnerChanged',arg0='${PORTAL}'`);
    for (const rule of rules) await this.call({ ...ON_BUS, member: "AddMatch", signature: "s", body: [rule] });
    const created = await this.request("CreateSession", "", [], { session_handle_token: new Variant("s", `skynet_capture_${randomUUID().replaceAll("-", "")}`) });
    const session = created?.session_handle?.value;
    if (typeof session !== "string" || !session.startsWith(this.requests.replace("/request/", "/session/"))) throw new Error("the desktop gave the session of another app");
    this.session = session;
    // The desktop keeps its permission for this id, so new keys need a new one.
    this.id = this.hyprland ? HYPRLAND_ACTION : `skynet-snap-shot-${createHash("sha256").update(this.trigger).digest("hex").slice(0, 16)}`;
    // Each session must bind, also when the desktop remembers the permission.
    const about = { description: new Variant("s", DESCRIPTION), ...(!this.hyprland && { preferred_trigger: new Variant("s", this.trigger) }) };
    const bound = await this.request("BindShortcuts", "oa(sa{sv})s", [session, [[this.id, about]], ""]);
    if (bound) this.bound(shortcutsOf(bound.shortcuts?.value));
  }
}

/** Let the config of niri call this app over the session bus. Gives the function that stops it. */
export async function startNiriEndpoint(appId: string, press: () => void, onLost: () => void): Promise<() => void> {
  const connection = new BusConnection(sessionBus());
  const { bus } = connection;
  bus.on("error", () => {
    if (!connection.closed) onLost();
    connection.close();
  });
  bus.addMethodHandler((message: Message) => {
    if (message.path !== NIRI_PATH || message.interface !== NIRI_INTERFACE || message.member !== "Capture") return false;
    if (message.signature || message.body.length) {
      // newError of dbus-next has wrong types, and this keeps the number of the call.
      const reply = Message.newMethodReturn(message, "s", ["Capture takes no arguments."]);
      reply.type = MessageType.ERROR;
      reply.errorName = `${BUS}.Error.InvalidArgs`;
      bus.send(reply);
      return true;
    }
    if (!connection.closed) press();
    bus.send(Message.newMethodReturn(message));
    return true;
  });
  try {
    const owner = await connection.wait(bus.requestName(`${appId}.SnapShot`, NameFlag.DO_NOT_QUEUE));
    if (owner !== RequestNameReply.PRIMARY_OWNER) throw new Error("another Skynet has the capture shortcut");
    return () => connection.close();
  } catch (error) {
    connection.close();
    throw error;
  }
}

/** The capture shortcut of the desktop that runs now, with its state for the settings. */
export class LinuxShortcut {
  private readonly desktop: LinuxShortcutView["desktop"] = niriSocket() ? "niri" : onDesktop("hyprland") ? "hyprland" : "portal";
  private readonly config: CaptureShortcutConfig;
  private portal: PortalShortcut | null = null;
  /** The state where there is no session with the portal. */
  private own: ShortcutState = { status: "off", canRetry: false };
  /** The endpoint of an older call must not change the state of now. */
  private turn = 0;
  private wanted: { shortcut: string; press: () => void } | null = null;
  private stop: () => void = () => {};
  /** A press came, so the config of the desktop holds the keys. */
  private pressed = false;

  constructor(
    private readonly appId: string,
    private readonly home: string,
    private readonly changed: () => void,
    private readonly log: (line: string) => void,
  ) {
    this.config = new CaptureShortcutConfig(home);
  }

  /** Ask the desktop for the shortcut. The answer comes later, as a change of the state. */
  hold(shortcut: string, run: () => void): () => void {
    this.release();
    this.wanted = { shortcut, press: run };
    const press = () => {
      if (!this.pressed) {
        this.pressed = true;
        this.changed();
      }
      run();
    };
    if (this.desktop === "niri") void this.holdNiri(press);
    else {
      try {
        this.portal = new PortalShortcut(this.appId, portalTrigger(shortcut), press, this.changed, this.log, this.desktop === "hyprland");
        this.stop = this.portal.close;
      } catch {
        this.log("the capture shortcut failed: no session bus");
        this.own = { status: "failed", canRetry: this.desktop === "portal" };
      }
    }
    this.changed();
    return () => this.release();
  }

  async view(): Promise<LinuxShortcutView> {
    const state = this.portal?.state ?? this.own;
    if (this.desktop === "portal") return { desktop: "portal", ...state };
    const place = await captureConfigPlace(this.desktop, this.appId, this.home);
    const old = this.desktop === "niri" && !(await niriSupported(niriSocket()!).catch(() => true));
    return { desktop: this.desktop, ...state, ...(state.status === "managed" && this.pressed && { status: "ready" as const }), ...(old && { status: "niri-old" as const }), ...place };
  }

  /** Open the permissions of the desktop, or ask again when the session is gone. */
  async retry(): Promise<void> {
    if (!this.wanted || !(this.portal?.state ?? this.own).canRetry) return;
    if (this.portal?.hasSession) await this.portal.configure();
    else this.hold(this.wanted.shortcut, this.wanted.press);
  }

  /** Show the change of the config file. `file` is another file that the user chose. */
  async preview(request: ConfigRequest, file?: string): Promise<ConfigPreview> {
    const desktop = this.configDesktop();
    return this.config.preview({ desktop, appId: this.appId, path: file ?? (await captureConfigPlace(desktop, this.appId, this.home)).path }, request);
  }

  async apply(id: unknown): ReturnType<CaptureShortcutConfig["apply"]> {
    const result = await this.config.apply(id, this.configDesktop());
    if (result.backupPath) {
      this.pressed = false;
      this.changed();
    }
    return result;
  }

  private configDesktop(): ConfigDesktop {
    if (this.desktop === "portal") throw new CaptureConfigError("file-kind");
    return this.desktop;
  }

  private release(): void {
    this.turn++;
    this.stop();
    this.stop = () => {};
    this.portal = null;
    this.own = { status: "off", canRetry: false };
    this.wanted = null;
    this.changed();
  }

  private async holdNiri(press: () => void): Promise<void> {
    const turn = this.turn;
    const say = (status: ShortcutStatus) => {
      if (turn !== this.turn) return;
      this.own = { status, canRetry: false };
      this.changed();
    };
    say("connecting");
    try {
      const stop = await startNiriEndpoint(this.appId, press, () => say("closed"));
      if (turn !== this.turn) return stop();
      this.stop = stop;
      say("managed");
    } catch (error) {
      this.log(`the capture shortcut failed: ${(error as Error).message}`);
      say("failed");
    }
  }
}
