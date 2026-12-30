// The hide rules come from T3 Code (MIT License, Copyright (c) 2026 T3 Tools Inc.).

/** One problem of this Mac, as `GET /local/host-warnings` tells it. */
export interface HostWarning {
  kind: "memory" | "disk";
  /** When it began, in seconds. The same problem that comes back later has another time. */
  since: number;
  /** The free disk space, or the memory that the agents use. */
  bytes: number;
}

/** A warning that the user hid on this Mac. */
export interface HiddenWarning {
  kind: HostWarning["kind"];
  since: number;
  /** When it can show again, in milliseconds; null hides it until this problem ends. */
  until: number | null;
}

export type HideChoice = "clear" | "hour" | "tomorrow";

const KEY = "skynet:hidden-host-warnings";
const HOUR_MS = 60 * 60 * 1000;

/** The warnings that the user did not hide. */
export function shownWarnings(
  warnings: readonly HostWarning[],
  hidden: readonly HiddenWarning[],
  now: number,
): HostWarning[] {
  return warnings.filter(
    (warning) =>
      !hidden.some(
        (item) =>
          item.kind === warning.kind &&
          (item.until === null ? item.since === warning.since : now < item.until),
      ),
  );
}

/** Hide one warning, and drop the hides that ended. */
export function hideWarning(
  hidden: readonly HiddenWarning[],
  { kind, since }: HostWarning,
  choice: HideChoice,
  now: number,
): HiddenWarning[] {
  let until: number | null = null;
  if (choice === "hour") until = now + HOUR_MS;
  if (choice === "tomorrow") {
    const date = new Date(now);
    // The hour first: a late time can fall in the hour that a clock change skips.
    date.setHours(9, 0, 0, 0);
    date.setDate(date.getDate() + 1);
    until = date.getTime();
  }
  return [
    ...hidden.filter((item) => item.kind !== kind && (item.until === null || now < item.until)),
    { kind, since, until },
  ];
}

/** Read the hidden warnings of this Mac. */
export function readHidden(): HiddenWarning[] {
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(stored) ? (stored as HiddenWarning[]).filter((item) => item?.kind) : [];
  } catch {
    return [];
  }
}

/** Store the hidden warnings. Without storage, a hide lasts until the window closes. */
export function storeHidden(hidden: readonly HiddenWarning[]): void {
  try {
    window.localStorage.setItem(KEY, JSON.stringify(hidden));
  } catch {
    // The notice still hides in this window.
  }
}
