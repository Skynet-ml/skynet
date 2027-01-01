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
