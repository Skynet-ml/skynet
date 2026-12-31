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
  kind: string;
  since: number | null;
  /** When it can show again, in milliseconds; null hides it until this problem ends. */
  until: number | null;
}

export type HideChoice = "clear" | "hour" | "tomorrow";

export const HIDE_CHOICES = [
  ["clear", "localUsage.host.hideClear"],
  ["hour", "localUsage.host.hideHour"],
  ["tomorrow", "localUsage.host.hideTomorrow"],
] as const;

const KEY = "skynet:hidden-host-warnings";
const HOUR_MS = 60 * 60 * 1000;

/** The warnings that the user did not hide. */
export function shownWarnings<W extends Pick<HiddenWarning, "kind" | "since">>(
  warnings: readonly W[],
  hidden: readonly HiddenWarning[],
  now: number,
): W[] {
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
  { kind, since }: Pick<HiddenWarning, "kind" | "since">,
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
export function readHidden(key = KEY): HiddenWarning[] {
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(key) ?? "[]");
    return Array.isArray(stored) ? (stored as HiddenWarning[]).filter((item) => item?.kind) : [];
  } catch {
    return [];
  }
}

/** Store the hidden warnings. Without storage, a hide lasts until the window closes. */
export function storeHidden(hidden: readonly HiddenWarning[], key = KEY): void {
  try {
    window.localStorage.setItem(key, JSON.stringify(hidden));
  } catch {
    // The notice still hides in this window.
  }
}
