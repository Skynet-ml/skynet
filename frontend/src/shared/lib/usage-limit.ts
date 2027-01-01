import type { DevicePrefs } from "./device-prefs";

/** What a bar of a usage limit shows: the part that is used, or the part that is left. */
export function limitPercent(used: number, as: DevicePrefs["usageLimitsAs"]): number {
  return as === "left" ? Math.max(0, 100 - used) : used;
}
