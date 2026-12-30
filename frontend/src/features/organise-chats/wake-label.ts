import { getActiveIntlLocale } from "@/shared/lib/runtime-locale";

const DAY_MS = 86_400_000;

/** When a snoozed chat comes back: the time today, the weekday within a week, or the date. */
export function wakeLabel(iso: string): string {
  const at = new Date(iso);
  const time: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };
  const now = new Date();
  const format: Intl.DateTimeFormatOptions =
    at.toDateString() === now.toDateString()
      ? time
      : at.getTime() - now.getTime() < 7 * DAY_MS
        ? { weekday: "short", ...time }
        : { day: "numeric", month: "short" };
  return new Intl.DateTimeFormat(getActiveIntlLocale(), format).format(at);
}
