export interface SnapWindow {
  id: string;
  /** The app's name, such as "Terminal". */
  app: string;
  title: string;
  /** A small picture of the window; null when the system gives none. */
  preview: string | null;
}

/** The step that a Linux desktop needs for a picture of the window in front without its picker. */
export interface SnapSetup {
  kind: "gnome" | "kde" | "hyprland";
  status:
    | "ready"
    | "not-installed"
    | "update-required"
    | "restart-required"
    | "extensions-disabled"
    | "disabled"
    | "unsupported"
    | "missing"
    | "no-access"
    | "error";
  /** The desktop's own text of an error. */
  detail?: string;
}

export type SnapSetupAction = "install" | "remove" | "enable" | "disable";

/** The shortcut of a Linux desktop. The portal holds the keys, or the config file of niri or Hyprland does. */
export interface SnapKeys {
  desktop: "portal" | "niri" | "hyprland";
  status:
    | "off"
    | "waiting"
    | "connecting"
    | "reconnecting"
    | "ready"
    | "managed"
    | "denied"
    | "unassigned"
    | "closed"
    | "failed"
    | "niri-old";
  /** The keys as the desktop writes them. */
  label?: string;
  /** The desktop can open its permissions, or ask again. */
  canRetry: boolean;
  /** The config file, and the text to add there by hand. */
  path?: string;
  binding?: string;
}

/** Without `shortcut` the desktop app takes the keys of the config file. `choose` asks for another file first. */
export interface SnapConfigRequest {
  operation: "install" | "remove";
  shortcut?: string;
  choose?: boolean;
}

/** The change of the config file, which nobody wrote yet. */
export interface SnapConfigPreview {
  id: string;
  path: string;
  /** The file behind a link. */
  resolvedPath: string;
  before: string;
  after: string;
  /** Such as "Ctrl+Shift+2". */
  shortcut: string;
  operation: "install" | "remove";
}

export interface SnapConfigResult {
  /** Null when the file was already right. */
  backupPath: string | null;
  /** The file is saved, but Hyprland did not take it. */
  reloadFailed: boolean;
}

export interface SnapConfigError {
  error:
    | "unreadable"
    | "keys"
    | "binds"
    | "include"
    | "lua"
    | "submap"
    | "taken"
    | "open"
    | "not-yours"
    | "file-kind"
    | "too-many"
    | "dynamic"
    | "check"
    | "expired"
    | "changed"
    | "invalid"
    | "busy"
    | "failed";
  /** The keys that another command has. */
  keys?: string;
  /** The included file that holds them. */
  file?: string;
}

/** What can be captured, or why nothing can. */
export type SnapSource =
  | { status: "loading" }
  /** macOS does not allow screen recording for the app yet. */
  | { status: "no-permission" }
  /** The user allowed it, and macOS applies it after a restart of the app. */
  | { status: "needs-restart" }
  | { status: "ready"; windows: SnapWindow[] };

/** `area` lets the user draw a rectangle on the screen. */
export type SnapTarget = { kind: "window"; id: string } | { kind: "area" };

export type SnapSound = "off" | "whoosh" | "click";

export interface SnapSettings {
  enabled: boolean;
  /** Key codes joined with "+", such as "Alt+Shift+KeyS". */
  shortcut: string;
  sound: SnapSound;
  /** The next three are missing in an older desktop app. */
  flash?: boolean;
  /** The picture flies to its place in the draft. */
  fly?: boolean;
  /** The text of the window goes along with the picture. */
  text?: boolean;
}
