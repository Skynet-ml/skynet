/** Why the app does not change the config of the desktop. The web app has a text for each one. */
export type CaptureConfigProblem =
  /** The config is no KDL that this app can read. */
  | "unreadable"
  | "keys"
  | "binds"
  | "include"
  | "lua"
  /** The Hyprland config ends inside a submap. */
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
  | "busy";

export class CaptureConfigError extends Error {
  constructor(
    readonly problem: CaptureConfigProblem,
    /** The keys of "taken". */
    readonly keys?: string,
    /** The included file that holds them. */
    readonly file?: string,
  ) {
    super(problem);
  }
}
